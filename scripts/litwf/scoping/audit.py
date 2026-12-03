"""Audit a list of references with Scholar Sidekick plus a PMID cross-check.

SCOPE: this confirms IDENTITY only (the identifier exists, is not retracted, and is the paper named).
It does NOT check what a paper says. The content check is manual: the user verifies every anchor against its
original text (00_protocol/anchor_check.md) before step 2.

Input JSON (list) written by Claude, one object per reference:
  {"title": "...", "doi": "...", "pmid": "...", "arxiv": "...", "author": "Ma", "year": 2024, "source": "R3 notes"}
Only `title` and one identifier are required.

Checks per reference:
  1. Sidekick auditBibliography on the strongest identifier (doi > pmid > arxiv): verdict + retraction.
  2. Every PMID is resolved in PubMed and its title compared with the claimed title
     (Gemini tends to invent PMIDs next to correct DOIs).
Output JSON: {"summary": {...}, "rows": [...]} ; raw Sidekick responses in <out>_raw/.
Exit code 0 always; read `summary.failed`.

Claims mode (for references from a model such as Gemini, detected when entries have `claimed_title`):
  {"claimed_title": "...", "claimed_author": "Ma", "claimed_year": 2024, "doi": "...", "pmid": "...", "arxiv": "..."}
  Every identifier given is resolved separately and compared with the claim (fuzzy title, first-author surname,
  year +-1). Identifiers that point to a different paper are dropped; the entry passes if at least one identifier
  is consistent and that identifier then passes Sidekick (exists, not retracted). Entries without any identifier
  are reported as `no_identifier` and must be checked on the web before use.
Build claims from a Gemini answer with `litwf gemini-claims <answer.md> --out claims.json`.
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

from ..common import fetch, ids, ledger, state
from ..sources import scholarly, sidekick


def title_sim(a: str, b: str) -> float:
    na = " ".join(re.sub(r"[^a-z0-9]+", " ", (a or "").lower()).split())
    nb = " ".join(re.sub(r"[^a-z0-9]+", " ", (b or "").lower()).split())
    return round(difflib.SequenceMatcher(None, na, nb).ratio(), 2) if na and nb else 0.0


def build_claims(refs: list[dict]) -> list[dict]:
    claims = []
    for r in refs:
        c = {"title": r["title"]}
        for kind, fn in (("doi", ids.norm_doi), ("pmid", ids.norm_pmid), ("arxiv", ids.norm_arxiv)):
            if r.get(kind):
                c[kind] = fn(str(r[kind]))
                break
        for k in ("author", "year"):
            if r.get(k):
                c[k] = r[k]
        claims.append(c)
    return claims


def pmid_check(refs: list[dict]) -> dict[int, dict]:
    want = {i: ids.norm_pmid(str(r["pmid"])) for i, r in enumerate(refs) if r.get("pmid")}
    if not want:
        return {}
    summ = scholarly.pubmed_summary(sorted(set(want.values())))
    out = {}
    for i, p in want.items():
        rec = summ.get(p)
        if not rec:
            out[i] = {"pmid": p, "status": "not_found"}
            continue
        sim = title_sim(refs[i]["title"], rec.get("title", ""))
        doi = next((a["value"].lower() for a in rec.get("articleids", []) if a.get("idtype") == "doi"), None)
        claimed_doi = ids.norm_doi(refs[i]["doi"]) if refs[i].get("doi") else None
        ok = sim >= 0.6 and (not claimed_doi or not doi or doi == claimed_doi)
        out[i] = {"pmid": p, "status": "ok" if ok else "mismatch", "pubmed_title": rec.get("title"),
                  "title_sim": sim, "pubmed_doi": doi}
    return out


def run(refs: list[dict], raw_dir: Path | None) -> dict:
    claims = build_claims(refs)
    rows = sidekick.audit(claims, raw_dir) if claims else []
    pm = pmid_check(refs)
    failed = 0
    for i, row in enumerate(rows):
        row["input"] = refs[i]
        if i in pm:
            row["pmid_check"] = pm[i]
        row["pass"] = sidekick.passes(row) and pm.get(i, {}).get("status", "ok") == "ok"
        failed += not row["pass"]
    verdicts: dict[str, int] = {}
    for r in rows:
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    return {"summary": {"total": len(rows), "passed": len(rows) - failed, "failed": failed, "verdicts": verdicts,
                        "retracted": sum(r.get("retracted", False) for r in rows),
                        "pmid_mismatch": sum(v["status"] != "ok" for v in pm.values())},
            "rows": rows}


def _surname_match(claimed: str | None, record: str | None) -> bool | None:
    """Claimed author may be 'Ma', 'Jun Ma', 'Ma J', 'Ma et al.'; record is a surname."""
    if not claimed or not record:
        return None
    toks = {t for t in re.findall(r"[a-zà-ÿ]+", claimed.lower()) if len(t) > 1 and t not in ("et", "al")}
    b = re.sub(r"[^a-zà-ÿ]", "", record.lower())
    return bool(b) and b in toks


def consistency(claim: dict, rec: dict) -> dict:
    """Compare a model's claim with the record an identifier resolves to."""
    sim = title_sim(claim.get("claimed_title", ""), rec.get("title", ""))
    au = _surname_match(claim.get("claimed_author"), rec.get("author"))
    try:
        yr = abs(int(claim["claimed_year"]) - int(rec["year"])) <= 1 if claim.get("claimed_year") and rec.get("year") else None
    except (TypeError, ValueError):
        yr = None
    ok = sim >= 0.75 or (sim >= 0.45 and au is not False and yr is not False) or (sim >= 0.3 and au and yr)
    return {"consistent": bool(ok), "title_sim": sim, "author_match": au, "year_match": yr,
            "record_title": rec.get("title"), "record_author": rec.get("author"), "record_year": rec.get("year")}


def run_claims(claims: list[dict], raw_dir: Path | None) -> dict:
    from .resolve import resolve  # local import: resolve imports this module's helpers indirectly

    norm = {"doi": ids.norm_doi, "pmid": ids.norm_pmid, "arxiv": ids.norm_arxiv}
    pairs = [(k, norm[k](str(c[k]))) for c in claims for k in ("doi", "pmid", "arxiv") if c.get(k)]
    recs = resolve(pairs)
    rows, to_audit = [], []
    for c in claims:
        checks, good = {}, []
        for k in ("doi", "pmid", "arxiv"):
            if not c.get(k):
                continue
            v = norm[k](str(c[k]))
            rec = recs.get(ids.key(k, v))
            if not rec:
                checks[k] = {"value": v, "status": "unresolved"}
                continue
            cons = consistency(c, rec)
            checks[k] = {"value": v, "status": "consistent" if cons["consistent"] else "points_elsewhere", **cons}
            if cons["consistent"]:
                good.append((k, v, rec))
        row = {"input": c, "id_checks": checks}
        if not checks:
            row.update(verdict="no_identifier", **{"pass": False})
        elif not good:
            st = {x["status"] for x in checks.values()}
            row.update(verdict="unresolved" if st == {"unresolved"} else "points_elsewhere", **{"pass": False})
        else:
            k, v, rec = good[0]
            row["use_identifier"] = {k: v}
            row["record"] = {"title": rec.get("title"), "author": rec.get("author"), "year": rec.get("year")}
            row["dropped_identifiers"] = [f"{kk}:{x['value']}" for kk, x in checks.items() if x["status"] != "consistent"]
            to_audit.append((len(rows), {"title": rec["title"], k: v}))
        rows.append(row)
    if to_audit:
        res = sidekick.audit([c for _, c in to_audit], raw_dir)
        for (i, _), r in zip(to_audit, res):
            rows[i]["verdict"] = r["verdict"]
            rows[i]["retracted"] = r.get("retracted", False)
            rows[i]["pass"] = sidekick.passes(r)
    failed = sum(not r["pass"] for r in rows)
    verdicts: dict[str, int] = {}
    for r in rows:
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    wrong_ids = [d for r in rows for d in r.get("dropped_identifiers", [])]
    return {"summary": {"mode": "claims", "total": len(rows), "passed": len(rows) - failed, "failed": failed,
                        "verdicts": verdicts, "retracted": sum(r.get("retracted", False) for r in rows),
                        "identifiers_pointing_elsewhere": sum(1 for r in rows for x in r["id_checks"].values()
                                                              if x["status"] == "points_elsewhere"),
                        "no_identifier": verdicts.get("no_identifier", 0), "dropped": wrong_ids},
            "rows": rows}


def main(args) -> int:
    root = state.project_dir(args.project)
    src = Path(args.input) if Path(args.input).is_absolute() else root / args.input
    out = Path(args.out) if Path(args.out).is_absolute() else root / args.out
    refs = json.loads(src.read_text(encoding="utf-8"))
    claims_mode = any("claimed_title" in r for r in refs)
    rep = run_claims(refs, out.with_name(out.stem + "_raw")) if claims_mode else run(refs, out.with_name(out.stem + "_raw"))
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), "utf-8")
    s = rep["summary"]
    ledger.log(root, f"audit {src.name}", [json.dumps({k: v for k, v in s.items() if k != "dropped"}, ensure_ascii=False)])
    ledger.record_spend(root, f"audit {src.name}", fetch.spend())
    print(json.dumps({k: v for k, v in s.items() if k != "dropped"}, ensure_ascii=False))
    print("NOTE: identity check only (exists, not retracted, is the paper named). What a paper says is NOT checked: "
          "the user verifies each anchor against its original text in anchor_check.md before step 2.")
    if claims_mode:
        for r in rep["rows"]:
            t = (r["input"].get("claimed_title") or "")[:70]
            if r["pass"]:
                if r.get("dropped_identifiers"):
                    print(f"PASS (use {r['use_identifier']}; dropped wrong {r['dropped_identifiers']}) {t}")
            elif r["verdict"] == "no_identifier":
                print(f"WEB-CHECK [no identifier] {t}")
            else:
                print(f"FAIL [{r['verdict']}{' +retracted' if r.get('retracted') else ''}] {t}")
        return 0
    for r in rep["rows"]:
        if not r["pass"]:
            why = r["verdict"] + (" +retracted" if r.get("retracted") else "")
            if r.get("pmid_check", {}).get("status") not in (None, "ok"):
                why += f" +pmid_{r['pmid_check']['status']}"
            cand = f" | candidate: {r['candidates'][0]['id']}" if r.get("candidates") else ""
            print(f"FAIL [{why}] {r['input'].get('title', '')[:80]}{cand}")
    return 0


def gemini_claims(args) -> int:
    """Parse the reference table of a model answer into claims JSON.

    Expects a Markdown table whose header contains Title, (First) author, Year and any of DOI / PMID / arXiv.
    """
    text = Path(args.answer).read_text(encoding="utf-8")
    claims, header = [], None
    for ln in text.splitlines():
        if not ln.strip().startswith("|"):
            header = None if not ln.strip() else header
            continue
        cells = [c.strip().strip("`*") for c in ln.strip().strip("|").split("|")]
        low = [c.lower() for c in cells]
        if any("title" in c for c in low) and any(x in " ".join(low) for x in ("doi", "pmid", "arxiv")):
            header = low
            continue
        if header is None or set(ln.replace("|", "").strip()) <= set("-: "):
            continue
        row = dict(zip(header, cells))
        get = lambda *keys: next((row[k] for k in row for key in keys if key in k and row[k]), "")  # noqa: E731
        c = {"claimed_title": get("title"), "claimed_author": get("author"), "claimed_year": get("year")[:4],
             "source": args.source}
        for kind, rx in (("doi", ids.DOI_RE), ("pmid", re.compile(r"(\d{6,9})")), ("arxiv", re.compile(r"(\d{4}\.\d{4,5})"))):
            m = rx.search(get(kind))
            if m:
                c[kind] = m.group(1)
        if c["claimed_title"]:
            claims.append(c)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(claims, ensure_ascii=False, indent=1), encoding="utf-8")
    n_ids = sum(any(c.get(k) for k in ("doi", "pmid", "arxiv")) for c in claims)
    print(f"{len(claims)} claims ({n_ids} with identifiers, {len(claims) - n_ids} without) -> {out}")
    if not claims:
        print("No reference table found: ask the model again for the table described in the prompt template.")
    return 0


def extract_ids(args) -> int:
    """Print identifiers found in Markdown files with their line context (to help build the refs JSON)."""
    for f in args.files:
        for n, ln in enumerate(Path(f).read_text(encoding="utf-8").splitlines(), 1):
            for kind, val in ids.extract(ln):
                print(json.dumps({"file": Path(f).name, "line": n, "kind": kind, "value": val,
                                  "context": ln.strip()[:300]}, ensure_ascii=False))
    return 0
