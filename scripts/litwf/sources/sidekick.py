"""Scholar Sidekick citation audit, called from scripts (results are large: save raw, return a summary).

Verdicts: matched / mismatch (likely fabricated: real identifier, wrong title) /
ambiguous (identifier points to another real paper; candidates given) / not_found / not_checked / errored.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..common import config
from .mcp_http import MCPSession

BATCH = config.sources()["sidekick"].get("batch_max", 25)


def claim(title: str, ident_kind: str, ident: str, author: str | None = None, year: int | None = None) -> dict:
    c = {"title": title[:2000], ident_kind: ident}
    if author:
        c["author"] = author
    if year:
        c["year"] = year
    return c


def summarize_entry(e: dict) -> dict:
    """Reduce one auditBibliography entry to the fields the pipeline uses."""
    m = e.get("matched") or {}
    r = e.get("retraction") or {}
    cands = []
    for c in e.get("candidates") or []:
        it = c.get("item", c)
        cands.append({"id": it.get("id"), "title": it.get("title")})
    return {"verdict": e.get("verdict") or e.get("status"), "confidence": e.get("confidence"),
            "resolved_id": m.get("id"), "resolved_title": m.get("title"),
            "resolved_year": (m.get("issued") or {}).get("year"),
            "retracted": bool(r.get("isRetracted")), "corrected": bool(r.get("hasCorrections")),
            "concern": bool(r.get("hasConcern")),
            "mismatches": [{k: x.get(k) for k in ("field", "claimed", "resolved", "similarity")}
                           for x in e.get("mismatches") or []],
            "candidates": cands[:3]}


def audit(claims: list[dict], raw_dir: Path | None = None) -> list[dict]:
    """Audit claims (each needs a title plus one identifier) in batches of 25 over one session.

    Returns one summary per claim, in input order, with the input claim attached.
    """
    s = MCPSession("sidekick")
    out: list[dict] = []
    try:
        for i in range(0, len(claims), BATCH):
            chunk = claims[i:i + BATCH]
            res = s.call("auditBibliography", {"claims": chunk})
            data = res[0] if res and isinstance(res[0], dict) else {}
            if raw_dir:
                raw_dir.mkdir(parents=True, exist_ok=True)
                (raw_dir / f"audit_{i // BATCH:03d}.json").write_text(json.dumps(data, ensure_ascii=False), "utf-8")
            entries = {e.get("index"): e for e in data.get("entries", [])}
            for j, c in enumerate(chunk, start=1):
                e = entries.get(j)
                row = summarize_entry(e) if e else {"verdict": "errored", "candidates": []}
                row["claim"] = c
                out.append(row)
        # transient upstream errors (Crossref/OpenAlex behind Sidekick): retry those entries once
        retry = [i for i, r in enumerate(out) if r.get("verdict") in ("error", "errored")]
        for i0 in range(0, len(retry), BATCH):
            idx = retry[i0:i0 + BATCH]
            res = s.call("auditBibliography", {"claims": [out[i]["claim"] for i in idx]})
            data = res[0] if res and isinstance(res[0], dict) else {}
            entries = {e.get("index"): e for e in data.get("entries", [])}
            for j, i in enumerate(idx, start=1):
                if entries.get(j):
                    row = summarize_entry(entries[j])
                    row["claim"] = out[i]["claim"]
                    row["retried"] = True
                    out[i] = row
    finally:
        s.close()
    return out


def passes(row: dict) -> bool:
    return row.get("verdict") == "matched" and not row.get("retracted")
