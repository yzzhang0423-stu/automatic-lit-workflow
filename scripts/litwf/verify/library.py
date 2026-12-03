"""Step 4: build the master table from seeds + extracted papers + rank tables + cluster representatives.

    litwf library <project>   -> 04_library/records.json, papers.csv, master.bib

Selection (limits.toml [library], decided 2026-12-01): the step-1 anchors, seeds and backups, shortlist, extracted papers (S5),
prior-work closest papers, valid Gemini papers (in_graph / added), the top `track_top_n` of ranks_A/B/C, and per
cluster the coordinator's representatives (cluster_names.json) and, except for background clusters, the
`per_cluster_top_cited` most cited + `per_cluster_newest` newest among papers that contain a terms.json phrase
(title or abstract); rank tables from 03_network when step 3 refreshed them; capped at `max_papers` in that
priority order. Duplicates are merged by DOI / arXiv / PMID and by title + first author + year (graph merge).

Bibliographic fields: OpenAlex/S2 metadata from the graph, completed with Crossref (DOI), PubMed (PMID) or arXiv.
Preprint -> published: for arXiv-only papers, the S2 record's DOI or a Crossref title search (similarity >= 0.93
and same first author) gives the published version; the arXiv id is kept as an alias.
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path

from ..common import config, fetch, ids, ledger, state, venues
from ..seeds.graphdb import Graph, norm_title, surname
from ..seeds.reading import _read_jsonl, extract_set
from ..seeds import tracks
from . import field_check as fc

COLS = ["key", "title", "first_author", "year", "venue", "tier", "type", "doi", "arxiv", "pmid", "pmcid", "cluster",
        "roles", "sources", "published_from_preprint", "oa_url", "status", "retracted", "notes", "zotero_key"]


def _graph(root: Path) -> Graph:
    p = root / "03_network" / "graph_expanded.db"
    return Graph(p if p.exists() else root / "02_seeds" / "cache" / "graph.db")


def selection(root: Path) -> list[tuple[str, str, str]]:
    """(node id, role/label, source) in priority order."""
    lim = config.limits()["library"]
    d2, d3 = root / "02_seeds", root / "03_network"
    sel: list[tuple[str, str, str]] = []
    if (d2 / "anchors.json").exists():  # the verified anchors always belong in the library (smoke test 2026-12-01)
        sel += [(a["node"], f"anchor:{a['role']}", "anchors") for a in json.loads((d2 / "anchors.json").read_text())]
    if (d2 / "seeds.json").exists():
        for s in json.loads((d2 / "seeds.json").read_text(encoding="utf-8")):
            sel.append((s["node"], f"seed:{s['role']}" + (" (backup)" if s.get("backup") else ""), "seeds"))
    if (d2 / "shortlist.json").exists():
        sel += [(s["id"], f"shortlist:{s['role']}", "shortlist") for s in json.loads((d2 / "shortlist.json").read_text())]
    if (d2 / "extract.jsonl").exists():
        sel += [(r["id"], "extracted", "S5") for r in _read_jsonl(d2 / "extract.jsonl")]
    for cp in ("G1", "G2"):
        p = d2 / "gemini" / f"dispositions_{cp}.csv"
        if p.exists():
            with open(p, encoding="utf-8") as f:
                sel += [(r["node"], f"gemini:{cp}", "gemini") for r in csv.DictReader(f)
                        if r["disposition"] in ("in_graph", "added") and r["node"]]
    rank_dir = d3 if (d3 / "ranks_A.csv").exists() else d2  # step 3 refreshes the ranks on the expanded graph
    for t in "ABC":
        sel += [(r["id"], f"track:{t}", "ranks") for r in tracks.read_ranks(rank_dir, t)[:lim["track_top_n"]]]
    if (d3 / "clusters.csv").exists():
        with open(d3 / "clusters.csv", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r["cluster"] != "0"]
        names = json.loads((d3 / "cluster_names.json").read_text(encoding="utf-8")) \
            if (d3 / "cluster_names.json").exists() else {}
        terms = protocol_terms(d2)
        abstracts = _abstracts(root, [r["id"] for r in rows]) if terms else {}
        by: dict[str, list[dict]] = {}
        for r in rows:
            by.setdefault(r["cluster"], []).append(r)
        for c, rs in sorted(by.items(), key=lambda kv: int(kv[0])):
            info = names.get(c, {})
            sel += [(n, f"cluster:{c}", "network") for n in info.get("representatives", [])]
            if info.get("role") == "background":
                continue  # the coordinator's representatives are enough for background clusters
            # trial 2026-12-02: raw most-cited picks were generic hubs (ResNet, Adam, PRISMA); keep on-topic papers
            pool = [r for r in rs if topical(r["title"] + " " + abstracts.get(r["id"], ""), terms)] if terms else rs
            top = sorted(pool, key=lambda r: -int(r["cited_by"] or 0))[:lim["per_cluster_top_cited"]]
            new = sorted(pool, key=lambda r: -int(r["year"] or 0))[:lim["per_cluster_newest"]]
            sel += [(r["id"], f"cluster:{c}", "network") for r in top + new]
    return sel


def protocol_terms(d2: Path) -> list[str]:
    """Phrases from 02_seeds/terms.json (S4) except the search queries, lower case."""
    p = d2 / "terms.json"
    if not p.exists():
        return []
    t = json.loads(p.read_text(encoding="utf-8"))
    return sorted({_flat(x) for k, v in t.items() if k != "queries" for x in v if len(x) >= 3})


def _flat(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() + " "


def topical(text: str, terms: list[str]) -> bool:
    """True when a protocol phrase occurs as whole words (hyphens and case ignored; a trailing 's' allowed)."""
    t = _flat(text)
    return any(x in t or x[:-1] + "s " in t for x in terms)


def _abstracts(root: Path, nids: list[str]) -> dict[str, str]:
    g = _graph(root)
    try:
        out = {}
        for n in nids:
            r = g.node(n)
            if r is not None and r["abstract"]:
                out[n] = r["abstract"]
        return out
    finally:
        g.close()


def cluster_of(root: Path) -> dict[str, str]:
    p = root / "03_network" / "clusters.csv"
    if not p.exists():
        return {}
    with open(p, encoding="utf-8") as f:
        return {r["id"]: r["cluster"] for r in csv.DictReader(f)}


def gather(root: Path) -> list[dict]:
    lim = config.limits()["library"]
    g = _graph(root)
    g2 = Graph(root / "02_seeds" / "cache" / "graph.db") if (root / "02_seeds" / "cache" / "graph.db").exists() else g
    cl = cluster_of(root)
    recs: dict[str, dict] = {}
    order: list[str] = []
    for nid, role, src in selection(root):
        row = g.node(nid)
        if row is None and g2 is not g:  # node id from step 2 that was merged differently in the expanded graph
            r2 = g2.node(nid)
            if r2 is not None:
                for k in ("doi", "arxiv", "pmid", "openalex"):
                    if r2[k] and g.resolve(k, r2[k]):
                        row = g.node(g.resolve(k, r2[k]))
                        break
                row = row or r2
        if row is None or not row["title"]:
            continue
        key = row["id"]
        if key not in recs:
            if len(order) >= lim["max_papers"]:
                continue
            order.append(key)
            recs[key] = {"node": key, "title": row["title"], "first_author": row["first_author"], "year": row["year"],
                         "venue": row["venue"], "type": row["type"], "doi": row["doi"], "arxiv": row["arxiv"],
                         "pmid": row["pmid"], "pmcid": row["pmcid"], "oa_url": row["oa_url"],
                         "authors": json.loads(row["authors"]) if row["authors"] else [],
                         "cluster": cl.get(key, ""), "roles": [], "sources": []}
        r = recs[key]
        if role not in r["roles"]:
            r["roles"].append(role)
        if src not in r["sources"]:
            r["sources"].append(src)
    if g2 is not g:
        g2.close()
    g.close()
    # final dedupe (identifier or title key) across records that the graph kept apart
    return dedupe([recs[k] for k in order])


def dedupe(recs: list[dict]) -> list[dict]:
    """Merge records sharing a DOI / arXiv / PMID, or the same normalised title (>= 12 chars) + first-author
    surname + year +-1. The first record (higher priority) keeps its place; roles, sources and ids are united."""
    seen: dict[str, dict] = {}
    titles: dict[str, list[dict]] = {}
    out = []
    for r in recs:
        keys = [f"{x}:{str(r[x]).lower()}" for x in ("doi", "arxiv", "pmid") if r.get(x)]
        d = next((seen[x] for x in keys if x in seen), None)
        nt = norm_title(r["title"])
        tk = nt + "|" + surname(r.get("first_author"))
        if d is None and len(nt) >= 12:
            d = next((o for o in titles.get(tk, []) if o.get("year") is None or r.get("year") is None
                      or abs(int(o["year"]) - int(r["year"])) <= 1), None)
        if d is not None:
            d["roles"] = d.get("roles", []) + [x for x in r.get("roles", []) if x not in d.get("roles", [])]
            d["sources"] = d.get("sources", []) + [x for x in r.get("sources", []) if x not in d.get("sources", [])]
            for x in ("doi", "arxiv", "pmid", "pmcid", "published_from_preprint"):
                d[x] = d.get(x) or r.get(x)
            target = d
        else:
            out.append(r)
            target = r
        for x in [f"{y}:{str(target[y]).lower()}" for y in ("doi", "arxiv", "pmid") if target.get(y)]:
            seen[x] = target
        if len(nt) >= 12:
            titles.setdefault(tk, []).append(target)
    return out


def published_version(r: dict) -> dict | None:
    """For an arXiv-only record, find the published version (S2 externalIds, then Crossref title search)."""
    cand = None
    try:
        p = fetch.get_json("s2", f"/paper/ARXIV:{r['arxiv']}", {"fields": "externalIds,venue,journal"})
        d = ((p.get("externalIds") or {}).get("DOI") or "").lower()
        if d and not d.startswith("10.48550/"):
            cand = d
    except fetch.SourceUnavailable:
        pass
    rec = None
    if cand:
        try:
            rec = fc.crossref_doi(cand)
        except fetch.SourceUnavailable:
            rec = None
    if rec is None:
        try:
            rec = fc.crossref_search(r["title"], surname(r["first_author"]))
        except fetch.SourceUnavailable:
            rec = None
        if rec and rec.get("type") not in ("journal-article", "proceedings-article", "book-chapter"):
            rec = None
    if not rec:
        return None
    s = fc.slim(rec)
    fam = (s["authors"] or [{}])[0].get("family", "")
    if fc.sim(s["title"], r["title"]) >= 0.93 and (not fam or surname(fam) == surname(r["first_author"])) and s["doi"]:
        return s
    return None


def complete(r: dict) -> None:
    """Fill bibliographic fields from Crossref (DOI) or PubMed; keep the record fields from the graph for the check."""
    if r.get("doi"):
        try:
            rec = fc.crossref_doi(r["doi"])
        except fetch.SourceUnavailable:
            rec = None
        if rec:
            r["crossref"] = fc.slim(rec)
            r["venue"] = r.get("venue") or r["crossref"]["container"]
    elif r.get("pmid"):
        from ..sources import scholarly
        try:
            s = scholarly.pubmed_summary([r["pmid"]]).get(r["pmid"])
        except fetch.SourceUnavailable:
            s = None
        if s:
            r["pubmed"] = {"journal": s.get("fulljournalname"), "volume": s.get("volume"), "issue": s.get("issue"),
                           "pages": s.get("pages"), "authors": [a.get("name") for a in s.get("authors", [])]}


def bib_key(r: dict, used: set[str]) -> str:
    base = (re.sub(r"[^a-z]", "", surname(r.get("first_author")).lower()) or "anon") + str(r.get("year") or "")
    word = next((w for w in norm_title(r["title"]).split() if len(w) > 3), "x")
    k = base + word
    i = 1
    while k in used:
        i += 1
        k = f"{base}{word}{i}"
    used.add(k)
    return k


def bib_entry(r: dict) -> dict:
    """Entry as built from the graph metadata (what field_check compares with the authoritative record)."""
    cr = r.get("crossref") or {}
    pm = r.get("pubmed") or {}
    authors = r.get("authors") or []
    e = {"key": r["key"], "title": r["title"], "author": " and ".join(_bib_name(a) for a in authors) if authors else
         (r.get("first_author") or ""), "year": str(r.get("year") or "")}
    venue = r.get("venue") or cr.get("container") or pm.get("journal") or ""
    typ = (cr.get("type") or r.get("type") or "").lower()
    if r.get("arxiv") and not r.get("doi"):
        e.update(entrytype="article", journal="arXiv preprint", eprint=r["arxiv"], archiveprefix="arXiv")
    elif "proceedings" in typ or "conference" in typ:
        e.update(entrytype="inproceedings", booktitle=venue)
    else:
        e.update(entrytype="article", journal=venue)
    for k_out, v in (("volume", cr.get("volume") or pm.get("volume")), ("number", cr.get("issue") or pm.get("issue")),
                     ("pages", (cr.get("pages") or pm.get("pages") or "").replace("-", "--"))):
        if v:
            e[k_out] = str(v)
    for k in ("doi", "pmid"):
        if r.get(k):
            e[k] = r[k]
    return e


def _bib_name(a: str) -> str:
    a = " ".join((a or "").split())
    if "," in a or not a:
        return a
    parts = a.split()
    return f"{parts[-1]}, {' '.join(parts[:-1])}" if len(parts) > 1 else a


def bib_text(entries: list[dict]) -> str:
    out = []
    for e in entries:
        fields = [f"  {k} = {{{v}}}" for k, v in e.items() if k not in ("key", "entrytype") and v]
        out.append(f"@{e['entrytype']}{{{e['key']},\n" + ",\n".join(fields) + "\n}")
    return "\n\n".join(out) + "\n"


def write_papers(root: Path, recs: list[dict]) -> None:
    # Zotero keys are written into papers.csv by step 6, not into records.json: keep them when step 4 rewrites it
    zkeys = {r["key"]: r.get("zotero_key") for r in read_papers(root) if r.get("zotero_key")}
    with open(root / "04_library" / "papers.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        for r in recs:
            w.writerow({**r, "roles": "|".join(r.get("roles", [])), "sources": "|".join(r.get("sources", [])),
                        "tier": venues.label(r.get("venue"), (r.get("crossref") or {}).get("container")),
                        "zotero_key": r.get("zotero_key") or zkeys.get(r["key"], "")})


def read_papers(root: Path) -> list[dict]:
    p = root / "04_library" / "papers.csv"
    if not p.exists():
        return []
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main(args) -> int:
    root = state.project_dir(args.project)
    (root / "04_library").mkdir(exist_ok=True)
    recs = gather(root)
    used: set[str] = set()
    n_pub = 0
    for r in recs:
        if r.get("arxiv") and not r.get("doi"):
            pv = published_version(r)
            if pv:
                r["published_from_preprint"] = f"arXiv:{r['arxiv']} -> DOI:{pv['doi']}"
                r["doi"] = pv["doi"]
                r["venue"] = pv["container"] or r.get("venue")
                n_pub += 1
    recs = dedupe(recs)  # a preprint mapped to its journal DOI may now duplicate the journal record
    for r in recs:
        complete(r)
        r["key"] = bib_key(r, used)
    (root / "04_library" / "records.json").write_text(json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    write_papers(root, recs)
    (root / "04_library" / "master.bib").write_text(bib_text([bib_entry(r) for r in recs]), encoding="utf-8")
    by_src: dict[str, int] = {}
    for r in recs:
        for s in r["sources"]:
            by_src[s] = by_src.get(s, 0) + 1
    msg = f"{len(recs)} papers (by source {json.dumps(by_src)}), preprint->published {n_pub}"
    ledger.log(root, "S4.1 library", [msg])
    ledger.record_spend(root, "S4.1 library", fetch.spend())
    print(msg + " -> 04_library/papers.csv, master.bib")
    return 0
