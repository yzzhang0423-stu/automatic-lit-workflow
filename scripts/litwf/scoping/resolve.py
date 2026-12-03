"""Resolve identifiers to bibliographic records (title, first author, year, all identifiers).

    litwf refs <project> --ids "10.1038/x PMID:123 arXiv:2304.12306" --out 01_scoping/refs_scoping.json
    litwf refs <project> --from-md 01_scoping/research_notes/*.md --out ...
    litwf refs <project> --ids-file ids.txt --source "R2 notes" --out ...

Output is ready for `litwf audit`: titles, authors and years always come from the record, never from a model.
Sources: OpenAlex (DOI batch, 50 per call) with Crossref fallback; PubMed esummary (PMID); arXiv id_list.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..common import fetch, ids, ledger, state
from ..sources import scholarly


def _surname(name: str) -> str:
    name = (name or "").strip()
    if "," in name:
        return name.split(",", 1)[0].strip()
    parts = name.split()
    return parts[-1] if parts else ""


def _from_openalex(w: dict) -> dict:
    au = (w.get("authorships") or [{}])[0].get("author", {}).get("display_name", "")
    wids = w.get("ids") or {}
    year = ids.plausible_year(w.get("publication_year"), w.get("publication_date"))[0]
    rec = {"title": w.get("display_name"), "author": _surname(au), "year": year,
           "doi": (w.get("doi") or "").lower().replace("https://doi.org/", "") or None, "resolved_from": "openalex"}
    if wids.get("pmid"):
        rec["pmid"] = wids["pmid"].rsplit("/", 1)[-1]
    return rec


def _from_crossref(m: dict) -> dict:
    au = (m.get("author") or [{}])[0]
    year = None
    for k in ("published-print", "published-online", "issued", "created"):
        dp = (m.get(k) or {}).get("date-parts")
        if dp and dp[0] and dp[0][0]:
            year = dp[0][0]
            break
    return {"title": (m.get("title") or [None])[0], "author": au.get("family") or _surname(au.get("name", "")),
            "year": year, "doi": (m.get("DOI") or "").lower() or None, "resolved_from": "crossref"}


def _from_pubmed(p: str, r: dict) -> dict:
    au = (r.get("authors") or [{}])[0].get("name", "")
    doi = next((a["value"].lower() for a in r.get("articleids", []) if a.get("idtype") == "doi"), None)
    m = re.match(r"(\d{4})", r.get("pubdate", "") or r.get("sortpubdate", ""))
    return {"title": (r.get("title") or "").rstrip("."), "author": au.split()[0] if au else "",
            "year": int(m.group(1)) if m else None, "pmid": p, "doi": doi, "resolved_from": "pubmed"}


def _from_arxiv(a: str, r: dict) -> dict:
    return {"title": r["title"], "author": _surname((r.get("authors") or [""])[0]),
            "year": int(r["published"][:4]) if r.get("published") else None, "arxiv": a, "resolved_from": "arxiv"}


def resolve(pairs: list[tuple[str, str]]) -> dict[str, dict]:
    """pairs: (kind, value) with kind in doi/pmid/arxiv. Returns {"kind:value": record}; missing = unresolved."""
    out: dict[str, dict] = {}
    dois = sorted({v for k, v in pairs if k == "doi"})
    pmids = sorted({v for k, v in pairs if k == "pmid"})
    arx = sorted({v for k, v in pairs if k == "arxiv"})
    if dois:
        try:
            found = scholarly.openalex_by_dois(dois)
        except (fetch.SourceUnavailable, fetch.BudgetPause):
            found = {}
        for d in dois:
            if d in found:
                out[ids.key("doi", d)] = _from_openalex(found[d])
            else:
                try:
                    out[ids.key("doi", d)] = _from_crossref(scholarly.crossref_work(d))
                except fetch.SourceUnavailable:
                    pass
    if pmids:
        for p, r in scholarly.pubmed_summary(pmids).items():
            out[ids.key("pmid", p)] = _from_pubmed(p, r)
    if arx:
        try:
            for a, r in scholarly.arxiv_by_ids(arx).items():
                out[ids.key("arxiv", a)] = _from_arxiv(a, r)
        except fetch.SourceUnavailable:
            pass  # arXiv API refused (seen 2026-12-01: HTTP 403 after heavy use); fall back below
        missing = [a for a in arx if ids.key("arxiv", a) not in out]
        if missing:
            try:
                found = scholarly.openalex_by_dois([f"10.48550/arxiv.{a}" for a in missing])
            except (fetch.SourceUnavailable, fetch.BudgetPause):
                found = {}
            for a in missing:
                w = found.get(f"10.48550/arxiv.{a}")
                if w:
                    rec = _from_openalex(w)
                    rec.update(arxiv=a, doi=None, resolved_from="openalex(arxiv doi)")
                    out[ids.key("arxiv", a)] = rec
        missing = [a for a in arx if ids.key("arxiv", a) not in out]
        if missing:
            try:
                res = scholarly.s2_batch([f"ARXIV:{a}" for a in missing], fields="title,year,authors,externalIds")
            except fetch.SourceUnavailable:
                res = []
            for a, p in zip(missing, res):
                if p and p.get("title"):
                    au = (p.get("authors") or [{}])[0].get("name", "")
                    out[ids.key("arxiv", a)] = {"title": p["title"], "author": _surname(au), "year": p.get("year"),
                                                "arxiv": a, "resolved_from": "s2"}
    return out


CONTEXT: dict[tuple[str, str], str] = {}
_STOPW = set("a an the of for and in on with to by from via using based deep learning study analysis".split())


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 2 and w not in _STOPW}


def context_overlap(title: str, context: str) -> float:
    """Share of the record title's content words that appear in the line that cited it."""
    tw = _words(title)
    return round(len(tw & _words(context)) / len(tw), 2) if tw else 0.0


def collect(args) -> list[tuple[str, str]]:
    text = " ".join(args.ids or [])
    if args.ids_file:
        text += "\n" + Path(args.ids_file).read_text(encoding="utf-8")
    for f in args.from_md or []:
        for ln in Path(f).read_text(encoding="utf-8").splitlines():
            for k, v in ids.extract(ln):
                CONTEXT.setdefault((k, v), ln.strip()[:400])
            text += "\n" + ln
    pairs = [(k, v) for k, v in ids.extract(text) if k in ("doi", "pmid", "arxiv")]
    # bare tokens: plain DOIs / numeric PMIDs / arXiv ids given without prefixes
    for tok in re.split(r"[\s,;]+", " ".join(args.ids or [])):
        if re.fullmatch(r"\d{6,9}", tok):
            pairs.append(("pmid", tok))
        elif re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", tok):
            pairs.append(("arxiv", ids.norm_arxiv(tok)))
    seen, out = set(), []
    for p in pairs:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def main(args) -> int:
    root = state.project_dir(args.project)
    pairs = collect(args)
    recs = resolve(pairs)
    refs, missing = [], []
    for k, v in pairs:
        r = recs.get(ids.key(k, v))
        if not r or not r.get("title"):
            missing.append(ids.key(k, v))
            continue
        row = {"title": r["title"], k: v, "author": r.get("author"), "year": r.get("year"), "source": args.source}
        ctx = CONTEXT.get((k, v))
        if ctx:
            row["context"] = ctx
            row["context_overlap"] = context_overlap(r["title"], ctx)
        for extra in ("doi", "pmid", "arxiv"):
            if extra != k and r.get(extra):
                row[f"record_{extra}"] = r[extra]  # kept for information; the audit checks only `k`
        refs.append(row)
    out = Path(args.out) if Path(args.out).is_absolute() else root / args.out
    if args.append and out.exists():
        old = json.loads(out.read_text(encoding="utf-8"))
        have = {(r.get("doi"), r.get("pmid"), r.get("arxiv")) for r in old}
        refs = old + [r for r in refs if (r.get("doi"), r.get("pmid"), r.get("arxiv")) not in have]
    out.write_text(json.dumps(refs, ensure_ascii=False, indent=1), encoding="utf-8")
    ledger.log(root, f"refs -> {out.name}", [f"{len(pairs)} identifiers, {len(recs)} resolved, unresolved: {missing}"])
    ledger.record_spend(root, f"refs -> {out.name}", fetch.spend())
    print(f"{len(refs)} refs written to {out} ({len(missing)} unresolved)")
    for m in missing:
        print(f"UNRESOLVED {m}")
    for r in refs:
        if r.get("context_overlap") is not None and r["context_overlap"] < 0.25:
            print(f"CHECK identifier vs claim (overlap {r['context_overlap']}): record says \"{r['title'][:70]}\" | "
                  f"cited as: {r['context'][:120]}")
    return 0


def ref_line(r: dict) -> str:
    """'Author Year, "Title", DOI x' from a refs record (for prompts and tables; never type titles by hand)."""
    ident = next((f"{lab} {r[k]}" for k, lab in (("doi", "DOI"), ("pmid", "PMID"), ("arxiv", "arXiv")) if r.get(k)), "")
    return f'{r.get("author") or "?"} {r.get("year") or "?"}, "{r.get("title")}", {ident}'.rstrip(", ")


def list_main(args) -> int:
    """litwf refs-list <project> --refs <refs.json> [--ids ...]: print one line per record (in --ids order)."""
    root = state.project_dir(args.project)
    src = Path(args.refs) if Path(args.refs).is_absolute() else root / args.refs
    refs = json.loads(src.read_text(encoding="utf-8"))
    if not args.ids:
        for r in refs:
            print("- " + ref_line(r))
        return 0
    bad = 0
    for raw in args.ids:
        kv = ids.extract(raw)
        val = (kv[0][1] if kv else raw.split(":", 1)[-1]).strip().lower()
        hit = next((r for r in refs if val in {str(r.get(k) or "").lower() for k in ("doi", "pmid", "arxiv")}), None)
        if hit:
            print("- " + ref_line(hit))
        else:
            bad += 1
            print(f"NOT IN REFS {raw} (add it with litwf refs --append first)")
    return 1 if bad else 0
