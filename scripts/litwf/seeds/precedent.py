"""Step 2 S7: prior-work check (avoid being scooped), four routes run by script, merged and de-duplicated.

    litwf shortlist <project> --set A:<node> B:<node> C:<node> ...   (S6: the ~8 papers left; roles A/B/C)
    litwf precedent <project> [--months 18]

Inputs: 02_seeds/shortlist.json and 02_seeds/terms.json (written in S4):
  {"tasks": [...], "modalities": [...], "mechanisms": [...], "datasets": [...], "queries": ["arXiv query", ...]}
Routes:
  1 graph    : citers of the shortlist in the last N months (OpenAlex), ranked by coupling with the shortlist
  2 arXiv    : direct search of `queries` (or task x modality x mechanism) in the last N months
  3 datasets : exact dataset names in titles/abstracts (OpenAlex, arXiv, PubMed) and in full text (Asta snippet_search)
  4 venues   : OpenReview search (token) or, without a token, OpenAlex limited to priority conferences of the last
               2 years; plus GitHub repositories created in the last 12 months
Output: 02_seeds/precedent_hits.json/.csv and a precedent_check.md skeleton (closest 5 + conclusion by the coordinator).
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
from pathlib import Path

from ..common import config, fetch, ledger, state, venues
from ..sources import accounts, scholarly
from ..sources.mcp_http import MCPSession, MCPError
from . import providers as pv
from .graphdb import Graph, norm_title
from .tracks import coupling

CONCLUSIONS = ("no precedent seen", "partial overlap", "already done")


def shortlist(args) -> int:
    root = state.project_dir(args.project)
    g = Graph(root / "02_seeds" / "cache" / "graph.db")
    rows = []
    for item in args.set:
        role, _, nid = item.partition(":")
        r = g.node(nid)
        if r is None:
            raise SystemExit(f"litwf: {nid} is not a node of graph.db (copy ids from ranks_*.csv / hard_checks.md)")
        rows.append({"id": nid, "role": role.upper(), "identifier": g.ident(r), "title": r["title"]})
    g.close()
    (root / "02_seeds" / "shortlist.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    ledger.log(root, "S6 shortlist", [f"{r['role']} {r['identifier']} {r['title'][:80]}" for r in rows])
    print(f"{len(rows)} papers in 02_seeds/shortlist.json")
    return 0


def _hit(title, year=None, doi=None, arxiv=None, pmid=None, route="", query="", venue=None, extra=None) -> dict:
    h = {"title": " ".join((title or "").split()), "year": year, "doi": (doi or "").lower().replace("https://doi.org/", "") or None,
         "arxiv": arxiv, "pmid": pmid, "routes": [route], "queries": [query] if query else [], "venue": venue}
    h.update(extra or {})
    return h


def merge_hits(hits: list[dict]) -> list[dict]:
    out: list[dict] = []
    index: dict[str, dict] = {}
    for h in hits:
        keys = [f"{k}:{h[k]}" for k in ("doi", "arxiv", "pmid") if h.get(k)]
        nt = norm_title(h["title"])
        if len(nt) > 15:
            keys.append("t:" + nt)
        cur = next((index[k] for k in keys if k in index), None)
        if cur is None:
            cur = dict(h, routes=[], queries=[])
            out.append(cur)
        for k in ("doi", "arxiv", "pmid", "year", "venue"):
            cur[k] = cur.get(k) or h.get(k)
        cur["routes"] = sorted(set(cur["routes"]) | set(h["routes"]))
        cur["queries"] = sorted(set(cur["queries"]) | set(h["queries"]))
        for k in ("coupling", "repo", "snippet"):
            if h.get(k) and not cur.get(k):
                cur[k] = h[k]
        for k in keys:
            index[k] = cur
    return out


def default_queries(terms: dict) -> list[str]:
    qs = list(terms.get("queries") or [])
    if not qs:
        for t in (terms.get("tasks") or [])[:3]:
            for m in (terms.get("modalities") or [""])[:2]:
                qs.append(f"{t} {m}".strip())
    return qs[:8]


def route_graph(root: Path, sl: list[dict], since: str, notes: list[str]) -> list[dict]:
    g = Graph(root / "02_seeds" / "cache" / "graph.db")
    refs = g.refs()
    cites = {r["id"]: r["cited_by"] for r in g.works("1=1")}
    sl_refs = [refs.get(s["id"], set()) for s in sl]
    hits = []
    if not pv.available("openalex"):
        notes.append("route 1: OpenAlex unavailable, graph route uses citers already in graph.db")
    for s in sl:
        r = g.node(s["id"])
        recs = []
        if pv.available("openalex") and r["openalex"]:
            try:
                recs = pv.oa_filter(f"cites:{r['openalex']},from_publication_date:{since}", per_page=200,
                                    sort="publication_date:desc")
            except (fetch.SourceUnavailable, fetch.BudgetPause) as ex:
                notes.append(f"route 1: {s['id']} failed ({str(ex)[:60]})")
        for w in recs:
            rc = set()
            for wid in w.get("refs") or []:
                nid = g.resolve("openalex", wid)
                if nid:
                    rc.add(nid)
            cp = max((coupling(sr, rc, cites) for sr in sl_refs if sr), default=0.0)
            hits.append(_hit(w["title"], w["year"], w["ids"].get("doi"), w["ids"].get("arxiv"), w["ids"].get("pmid"),
                             "graph", f"cites {s['identifier']}", w.get("venue"), {"coupling": round(cp, 4)}))
    g.close()
    hits.sort(key=lambda h: -h.get("coupling", 0))
    return hits[:60]


def route_arxiv(queries: list[str], start: dt.date, notes: list[str]) -> list[dict]:
    hits = []
    rng = f"submittedDate:[{start:%Y%m%d}0000 TO {dt.date.today():%Y%m%d}2359]"
    for q in queries:
        try:
            for r in scholarly.arxiv_search(f"({scholarly._arxiv_query(q)}) AND {rng}", max_results=25, sort="submittedDate"):
                hits.append(_hit(r["title"], int(r["published"][:4]) if r.get("published") else None, None, r["arxiv"],
                                 None, "arxiv", q))
        except (fetch.SourceUnavailable, ValueError) as ex:
            notes.append(f"route 2: arXiv refused '{q}' ({str(ex)[:40]}); OpenAlex preprint search used instead")
            hits += _oa_preprints(q, start, "arxiv(openalex fallback)", notes)
    return hits


def _oa_preprints(q: str, start: dt.date, route: str, notes: list[str], exact: bool = False) -> list[dict]:
    """Fallback when the arXiv API refuses: OpenAlex preprints (arXiv, bioRxiv, medRxiv...) since `start`."""
    if not pv.available("openalex"):
        return []
    try:
        f = f"type:preprint,from_publication_date:{start.isoformat()}"
        recs = pv.oa_filter(f + f',title_and_abstract.search:"{q}"', per_page=25) if exact else \
            pv.oa_search(q, f, per_page=25)
    except (fetch.SourceUnavailable, fetch.BudgetPause) as ex:
        notes.append(f"{route} '{q}': {str(ex)[:60]}")
        return []
    return [_hit(w["title"], w["year"], w["ids"].get("doi"), w["ids"].get("arxiv"), w["ids"].get("pmid"), route, q,
                 w.get("venue")) for w in recs]


def route_datasets(datasets: list[str], since: str, start: dt.date, notes: list[str]) -> list[dict]:
    hits = []
    rng = f"submittedDate:[{start:%Y%m%d}0000 TO {dt.date.today():%Y%m%d}2359]"
    asta = None
    if pv.available("asta"):
        try:
            asta = MCPSession("asta")
        except (fetch.SourceUnavailable, MCPError, Exception) as ex:  # noqa: BLE001 - any MCP failure falls back
            notes.append(f"route 3: Asta unavailable ({str(ex)[:60]}); full-text snippet search skipped")
    else:
        notes.append("route 3: no Asta key; full-text snippet search skipped (titles/abstracts only)")
    for name in datasets:
        q = name.replace('"', "")
        if pv.available("openalex"):
            try:
                for w in pv.oa_filter(f'title_and_abstract.search:"{q}",from_publication_date:{since}', per_page=50):
                    hits.append(_hit(w["title"], w["year"], w["ids"].get("doi"), w["ids"].get("arxiv"),
                                     w["ids"].get("pmid"), "dataset:openalex", name, w.get("venue")))
            except (fetch.SourceUnavailable, fetch.BudgetPause) as ex:
                notes.append(f"route 3 openalex '{name}': {str(ex)[:60]}")
        try:
            for r in scholarly.arxiv_search(f'abs:"{q}" AND {rng}', max_results=25, sort="submittedDate"):
                hits.append(_hit(r["title"], int(r["published"][:4]), None, r["arxiv"], None, "dataset:arxiv", name))
        except (fetch.SourceUnavailable, ValueError) as ex:
            notes.append(f"route 3 arxiv '{name}': refused ({str(ex)[:40]}); OpenAlex preprints used instead")
            hits += _oa_preprints(q, start, "dataset:preprints(openalex fallback)", notes, exact=True)
        try:
            pm = scholarly.pubmed_search(f'"{q}"[tiab] AND ("{since[:4]}"[dp] : "3000"[dp])', retmax=40, sort="pub_date")
            for p, r in scholarly.pubmed_summary(pm).items():
                hits.append(_hit(r.get("title"), int((r.get("pubdate") or "0")[:4] or 0) or None,
                                 next((a["value"] for a in r.get("articleids", []) if a.get("idtype") == "doi"), None),
                                 None, p, "dataset:pubmed", name, r.get("fulljournalname")))
        except (fetch.SourceUnavailable, KeyError) as ex:
            notes.append(f"route 3 pubmed '{name}': {str(ex)[:60]}")
        if asta:
            try:
                res = asta.call("snippet_search", {"query": q, "limit": 20})
                data = (res[0] or {}).get("data", []) if res and isinstance(res[0], dict) else []
                for d in data:
                    p = d.get("paper") or {}
                    hits.append(_hit(p.get("title"), None, None, None, None, "dataset:fulltext(asta)", name, None,
                                     {"s2_corpus": p.get("corpusId"),
                                      "snippet": " ".join(((d.get("snippet") or {}).get("text") or "").split())[:300]}))
            except (MCPError, fetch.SourceUnavailable, Exception) as ex:  # noqa: BLE001
                notes.append(f"route 3 asta '{name}': {str(ex)[:60]}")
    if asta:
        asta.close()
    return hits


def route_venues(terms: dict, notes: list[str], degraded: list[str]) -> list[dict]:
    hits = []
    words = (terms.get("tasks") or [])[:3] + (terms.get("datasets") or [])[:3]
    if accounts.openreview_valid():
        for t in words:
            try:
                for n in scholarly.openreview_search(t, limit=25):
                    c = n.get("content") or {}
                    val = lambda k: (c.get(k) or {}).get("value") if isinstance(c.get(k), dict) else c.get(k)  # noqa: E731
                    yr = dt.datetime.fromtimestamp((n.get("cdate") or 0) / 1000).year if n.get("cdate") else None
                    hits.append(_hit(val("title"), yr, None, None, None, "venues:openreview", t, val("venue"),
                                     {"openreview": n.get("forum") or n.get("id")}))
            except fetch.SourceUnavailable as ex:
                notes.append(f"route 4 openreview '{t}': {str(ex)[:60]}")
    else:
        degraded.append("openreview")
        notes.append("route 4: OpenReview token missing or expired -> OpenAlex priority-conference search + arXiv "
                     "(renew with `litwf openreview-login` in your own terminal)")
        y0 = dt.date.today().year - 1
        if pv.available("openalex"):
            for t in words:
                try:
                    for w in pv.oa_search(t, f"publication_year:>{y0 - 1}", per_page=50):
                        if venues.tier(w.get("venue")) == 4:
                            hits.append(_hit(w["title"], w["year"], w["ids"].get("doi"), w["ids"].get("arxiv"),
                                             w["ids"].get("pmid"), "venues:openalex", t, w.get("venue")))
                except (fetch.SourceUnavailable, fetch.BudgetPause) as ex:
                    notes.append(f"route 4 openalex '{t}': {str(ex)[:60]}")
    since = (dt.date.today() - dt.timedelta(days=365)).isoformat()
    for t in words:
        try:
            d = fetch.get_json("github_search", "/search/repositories",
                               {"q": f"{t} created:>{since}", "sort": "stars", "per_page": 10}, ttl=86400)
            for x in d.get("items", []):
                hits.append(_hit(f"[repo] {x['full_name']}: {(x.get('description') or '')[:120]}",
                                 int(x["created_at"][:4]), None, None, None, "venues:github", t, None,
                                 {"repo": x["html_url"]}))
        except fetch.SourceUnavailable as ex:
            notes.append(f"route 4 github '{t}': {str(ex)[:60]}")
    return hits


def skeleton(stats: dict, notes: list[str]) -> str:
    return "\n".join([
        "# Prior-work check (step 2 S7)", "",
        "## Routes run (by `litwf precedent`)", "",
        *[f"- {k}: {v} hits" for k, v in stats.items()], *[f"- note: {n}" for n in notes], "",
        "## Closest 5", "",
        "Pick from 02_seeds/precedent_hits.csv (and the Gemini G2 answer). Every paper here goes through "
        "`litwf refs` + `litwf audit` (02_seeds/audit_precedent.json).", "",
        "| # | Paper (identifier) | Route | Same as our gap | Different from our gap |",
        "|---|---|---|---|---|",
        "| 1 | | | | |", "",
        "## Conclusion", "",
        "Conclusion: <no precedent seen | partial overlap | already done>", "",
        "Reason: ", ""])


def main(args) -> int:
    root = state.project_dir(args.project)
    d = root / "02_seeds"
    sl_p, terms_p = d / "shortlist.json", d / "terms.json"
    if not sl_p.exists() or not terms_p.exists():
        raise SystemExit("litwf: need 02_seeds/shortlist.json (litwf shortlist) and 02_seeds/terms.json (S4)")
    sl = json.loads(sl_p.read_text(encoding="utf-8"))
    terms = json.loads(terms_p.read_text(encoding="utf-8"))
    months = args.months or config.limits()["seeds"]["precedent_months"]
    start = dt.date.today() - dt.timedelta(days=int(months * 30.5))
    since = start.isoformat()
    notes, degraded = [], []
    r1 = route_graph(root, sl, since, notes)
    r2 = route_arxiv(default_queries(terms), start, notes)
    r3 = route_datasets(terms.get("datasets") or [], since, start, notes)
    r4 = route_venues(terms, notes, degraded)
    if any("arXiv refused" in n or "refused" in n for n in notes):
        degraded.append("arxiv")
    for src in degraded:
        state.add_degraded(root, src, {"openreview": "token missing/expired: venue route used OpenAlex conference filter",
                                       "arxiv": "arXiv API refused (HTTP 403): OpenAlex preprint search used"}[src])
    hits = merge_hits(r1 + r2 + r3 + r4)
    hits.sort(key=lambda h: (-len(h["routes"]), -(h.get("coupling") or 0), -(h.get("year") or 0)))
    (d / "precedent_hits.json").write_text(json.dumps(hits, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(d / "precedent_hits.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["n", "title", "year", "identifier", "routes", "queries", "venue", "coupling", "snippet_or_repo"])
        for i, h in enumerate(hits, 1):
            ident = (f"DOI: {h['doi']}" if h.get("doi") else f"arXiv: {h['arxiv']}" if h.get("arxiv") else
                     f"PMID: {h['pmid']}" if h.get("pmid") else h.get("repo") or (f"S2 CorpusId:{h['s2_corpus']}"
                                                                                    if h.get("s2_corpus") else ""))
            w.writerow([i, h["title"], h.get("year"), ident, "|".join(h["routes"]), "|".join(h["queries"])[:120],
                        h.get("venue"), h.get("coupling", ""), (h.get("snippet") or h.get("repo") or "")[:300]])
    stats = {"1 graph": len(r1), "2 arxiv": len(r2), "3 datasets": len(r3), "4 venues+github": len(r4),
             "merged": len(hits)}
    if not (d / "precedent_check.md").exists():
        (d / "precedent_check.md").write_text(skeleton(stats, notes), encoding="utf-8")
    ledger.log(root, "S7 prior-work check", [json.dumps(stats)] + notes)
    ledger.record_spend(root, "S7 prior-work check", fetch.spend())
    print(json.dumps(stats))
    for n in notes:
        print("NOTE", n)
    print("-> 02_seeds/precedent_hits.csv; write the closest 5 and the conclusion in 02_seeds/precedent_check.md")
    return 0


def conclusion(path: Path) -> str | None:
    if not path.exists():
        return None
    m = re.search(r"^Conclusion:\s*(.+)$", path.read_text(encoding="utf-8"), re.M)
    if not m:
        return None
    v = m.group(1).strip().strip("*` ").lower()
    return next((c for c in CONCLUSIONS if v.startswith(c)), None)
