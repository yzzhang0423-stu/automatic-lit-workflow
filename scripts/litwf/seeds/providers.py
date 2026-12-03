"""Normalised graph data from OpenAlex, Semantic Scholar (Asta key), NIH iCite and OpenCitations.

Every function returns records in the graph format (see graphdb.Graph.upsert) and goes through fetch.
Measured 2026-12-01: S2 /paper/batch with nested `references.*` fields returns 429 for the Asta key, so S2
references and citations are fetched per paper (/references, /citations, 1000 per call).
"""
from __future__ import annotations

import datetime as dt

from ..common import config, fetch
from ..common.ids import plausible_year

OA_SELECT = ("id,doi,ids,display_name,publication_year,type,cited_by_count,authorships,primary_location,"
             "referenced_works,best_oa_location,publication_date,topics")
BIO_DOMAINS = ("Health Sciences", "Life Sciences")
S2_FIELDS = "paperId,externalIds,title,year,venue,citationCount,publicationTypes,authors"
Unavailable = (fetch.SourceUnavailable,)


def available(source: str) -> bool:
    auth = config.sources()[source].get("auth")
    return not auth or auth.get("optional") or bool(config.credential(source))


# ---------------------------------------------------------------- OpenAlex


def _arxiv_from_oa(w: dict) -> str | None:
    doi = (w.get("doi") or "").lower()
    if "10.48550/arxiv." in doi:
        return doi.split("arxiv.", 1)[1]
    for loc in [w.get("primary_location") or {}, w.get("best_oa_location") or {}]:
        url = (loc.get("landing_page_url") or "") + " " + (loc.get("pdf_url") or "")
        if "arxiv.org/abs/" in url:
            return url.split("arxiv.org/abs/", 1)[1].split()[0].split("v")[0].rstrip("/")
    return None


def bio_share(topics: list[dict] | None) -> float | None:
    """Share of OpenAlex topic scores in the Health / Life Sciences domains (None when the work has no topics)."""
    tot = bio = 0.0
    for t in topics or []:
        sc = float(t.get("score") or 0)
        tot += sc
        if ((t.get("domain") or {}).get("display_name")) in BIO_DOMAINS:
            bio += sc
    return round(bio / tot, 3) if tot else None


def from_openalex(w: dict) -> dict:
    ids = w.get("ids") or {}
    au = w.get("authorships") or []
    names = [((a.get("author") or {}).get("display_name") or "") for a in au]
    src = ((w.get("primary_location") or {}).get("source") or {})
    oa = w.get("best_oa_location") or {}
    return {"ids": {"openalex": w.get("id"), "doi": w.get("doi"), "pmid": ids.get("pmid"), "pmcid": ids.get("pmcid"),
                    "arxiv": _arxiv_from_oa(w)},
            "title": w.get("display_name"), "year": plausible_year(w.get("publication_year"), w.get("publication_date"))[0],
            "type": w.get("type"), "bio_share": bio_share(w.get("topics")) if "topics" in w else None,
            "venue": src.get("display_name"), "cited_by": w.get("cited_by_count"),
            "first_author": names[0] if names else None, "authors": names,
            "oa_url": oa.get("pdf_url") or oa.get("landing_page_url"),
            "refs": [r.rsplit("/", 1)[-1] for r in w.get("referenced_works") or []]}


def oa_resolve(kind: str, value: str) -> dict | None:
    path = {"doi": f"doi:{value}", "pmid": f"pmid:{value}", "arxiv": f"doi:10.48550/arXiv.{value}",
            "openalex": value}.get(kind)
    if not path:
        return None
    try:
        return from_openalex(fetch.get_json("openalex", f"/works/{path}", {"select": OA_SELECT}))
    except fetch.SourceUnavailable as ex:
        if "HTTP 404" in str(ex):
            return None
        raise


def oa_batch(wids: list[str]) -> list[dict]:
    """Metadata + referenced_works for OpenAlex W ids, 100 per call (about 0.0001 USD each)."""
    out = []
    wids = sorted(set(wids))
    for i in range(0, len(wids), 100):
        chunk = wids[i:i + 100]
        res = fetch.get_json("openalex", "/works", {"filter": "openalex_id:" + "|".join(chunk), "per_page": 100,
                                                    "select": OA_SELECT}).get("results", [])
        out += [from_openalex(w) for w in res]
    return out


def oa_citers(wid: str, cited_by: int | None, lim: dict, since: str | None = None) -> list[dict]:
    """Citers of a work. Above `citers_threshold`: top-cited N + most recent N (last `citers_recent_years`)."""
    base = f"cites:{wid}" + (f",from_publication_date:{since}" if since else "")
    thr, top_n, rec_n = lim["citers_threshold"], lim["citers_cap_top_cited"], lim["citers_cap_recent"]
    if cited_by is not None and cited_by <= thr:
        out, cursor = [], "*"
        while cursor and len(out) < thr + 200:
            d = fetch.get_json("openalex", "/works", {"filter": base, "per_page": 200, "cursor": cursor,
                                                      "select": OA_SELECT})
            out += [from_openalex(w) for w in d.get("results", [])]
            cursor = d.get("meta", {}).get("next_cursor")
            if not d.get("results"):
                break
        return out
    top = fetch.get_json("openalex", "/works", {"filter": base, "per_page": min(top_n, 200),
                                                "sort": "cited_by_count:desc", "select": OA_SELECT}).get("results", [])
    y0 = dt.date.today().year - lim["citers_recent_years"]
    since2 = max(since or "", f"{y0}-01-01")
    rec = fetch.get_json("openalex", "/works", {"filter": f"cites:{wid},from_publication_date:{since2}",
                                                "per_page": min(rec_n, 200), "sort": "publication_date:desc",
                                                "select": OA_SELECT}).get("results", [])
    seen, out = set(), []
    for w in top[:top_n] + rec[:rec_n]:
        if w["id"] not in seen:
            seen.add(w["id"])
            out.append(from_openalex(w))
    return out


def oa_search(query: str, filter_: str | None = None, per_page: int = 25, sort: str | None = None) -> list[dict]:
    p = {"search": query, "per_page": per_page, "select": OA_SELECT}
    if filter_:
        p["filter"] = filter_
    if sort:
        p["sort"] = sort
    return [from_openalex(w) for w in fetch.get_json("openalex", "/works", p).get("results", [])]


def oa_filter(filter_: str, per_page: int = 50, sort: str | None = None) -> list[dict]:
    p = {"filter": filter_, "per_page": per_page, "select": OA_SELECT}
    if sort:
        p["sort"] = sort
    return [from_openalex(w) for w in fetch.get_json("openalex", "/works", p).get("results", [])]


def oa_abstracts(wids: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    wids = sorted(set(wids))
    for i in range(0, len(wids), 50):
        res = fetch.get_json("openalex", "/works", {"filter": "openalex_id:" + "|".join(wids[i:i + 50]),
                                                    "per_page": 50, "select": "id,abstract_inverted_index"})
        for w in res.get("results", []):
            inv = w.get("abstract_inverted_index") or {}
            pos = sorted((p, word) for word, ps in inv.items() for p in ps)
            if pos:
                out[w["id"].rsplit("/", 1)[-1]] = " ".join(word for _, word in pos)
    return out


# ---------------------------------------------------------------- Semantic Scholar


def from_s2(p: dict) -> dict:
    ext = p.get("externalIds") or {}
    pmc = ext.get("PubMedCentral")
    au = [a.get("name") or "" for a in p.get("authors") or []]
    types = [t.lower() for t in p.get("publicationTypes") or []]
    return {"ids": {"s2": p.get("paperId"), "doi": ext.get("DOI"), "pmid": ext.get("PubMed"),
                    "pmcid": f"PMC{pmc}" if pmc and not str(pmc).startswith("PMC") else pmc, "arxiv": ext.get("ArXiv")},
            "title": p.get("title"), "year": p.get("year"), "venue": p.get("venue") or None,
            "type": "review" if "review" in types else ("article" if types else None),
            "cited_by": p.get("citationCount"), "first_author": au[0] if au else None, "authors": au,
            "abstract": p.get("abstract")}


def s2_key(ids: dict) -> str | None:
    for k, p in (("s2", ""), ("doi", "DOI:"), ("arxiv", "ARXIV:"), ("pmid", "PMID:")):
        if ids.get(k):
            return p + ids[k]
    return None


def s2_paper(key: str) -> dict | None:
    try:
        return from_s2(fetch.get_json("s2", f"/paper/{key}", {"fields": S2_FIELDS}))
    except fetch.SourceUnavailable as ex:
        if "HTTP 404" in str(ex):
            return None
        raise


def s2_links(key: str, kind: str, limit: int = 1000) -> list[dict]:
    """kind = 'references' or 'citations'; returns normalised records of the other end."""
    other = "citedPaper" if kind == "references" else "citingPaper"
    try:
        d = fetch.get_json("s2", f"/paper/{key}/{kind}", {"fields": S2_FIELDS, "limit": limit})
    except fetch.SourceUnavailable as ex:
        if "HTTP 404" in str(ex):
            return []
        raise
    return [from_s2(x[other]) for x in d.get("data") or [] if (x.get(other) or {}).get("paperId")]


def s2_batch(keys: list[str], fields: str = S2_FIELDS + ",abstract") -> list[dict]:
    out = []
    for i in range(0, len(keys), 500):
        res = fetch.post_json("s2", "/paper/batch", {"ids": keys[i:i + 500]}, {"fields": fields})
        out += [from_s2(p) for p in res if p]
    return out


# ---------------------------------------------------------------- iCite


def from_icite(x: dict) -> dict:
    au = x.get("authors")
    first = au.split(",")[0].strip() if isinstance(au, str) and au else None
    return {"ids": {"pmid": x.get("pmid"), "doi": x.get("doi")}, "title": (x.get("title") or "").rstrip(".") or None,
            "year": x.get("year"), "venue": x.get("journal"), "cited_by": x.get("citation_count"),
            "first_author": first, "rcr": x.get("relative_citation_ratio"),
            "type": None if x.get("is_research_article", True) else "review",
            "refs": [str(r) for r in x.get("references") or []],
            "citers": [str(r) for r in x.get("cited_by") or []]}


def icite(pmids: list[str]) -> list[dict]:
    out = []
    pmids = sorted({str(p) for p in pmids if p})
    for i in range(0, len(pmids), 200):
        out += [from_icite(x) for x in fetch.get_json("icite", "/pubs", {"pmids": ",".join(pmids[i:i + 200])}
                                                      ).get("data", [])]
    return out


# ---------------------------------------------------------------- OpenCitations (last-resort edges)


def oc_links(doi: str, kind: str) -> list[str]:
    """kind = 'references' or 'citations'; returns DOIs of the other end."""
    try:
        rows = fetch.get_json("opencitations", f"/{kind}/{doi}")
    except fetch.SourceUnavailable:
        return []
    col = "cited" if kind == "references" else "citing"
    return [str(r.get(col, "")).replace("coci => ", "").lower() for r in rows if r.get(col)]
