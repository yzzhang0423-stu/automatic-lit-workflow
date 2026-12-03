"""Thin clients for the REST sources. Every call goes through litwf.common.fetch."""
from __future__ import annotations

import datetime as dt
import re
import xml.etree.ElementTree as ET

from ..common import fetch

# ---------------------------------------------------------------- OpenAlex


def openalex_work(ident: str, select: str = "id,display_name,publication_year,cited_by_count,doi,ids") -> dict:
    """ident: 'doi:10...', 'pmid:123', or an OpenAlex W-id."""
    return fetch.get_json("openalex", f"/works/{ident}", {"select": select})


def openalex_count(search: str | None = None, filter_: str | None = None) -> int:
    p = {"per_page": 1, "select": "id"}
    if search:
        p["search"] = search
    if filter_:
        p["filter"] = filter_
    return fetch.get_json("openalex", "/works", p)["meta"]["count"]


def openalex_counts_by_year(search: str, years: int, filter_: str | None = None,
                            field: str = "title_and_abstract") -> dict[int, int]:
    """Works per publication year for the last `years` full years plus the current year.

    field="title_and_abstract" (default) matches titles and abstracts only; field="fulltext" uses OpenAlex
    `search`, which also matches full texts and inflates counts for niche topics (2026-12-01 trial:
    a niche clinical-imaging query 1-3/year by title+abstract vs 166-275/year full text).
    """
    this = dt.date.today().year
    f = f"publication_year:{this - years + 1}-{this}"
    if filter_:
        f += "," + filter_
    p = {"group_by": "publication_year", "per_page": 200}  # group_by results are also capped by per_page
    if field == "fulltext":
        p["search"] = search
    else:
        f += f",title_and_abstract.search:{search.replace(',', ' ')}"
    p["filter"] = f
    data = fetch.get_json("openalex", "/works", p)
    out = {y: 0 for y in range(this - years + 1, this + 1)}
    for g in data.get("group_by", []):
        try:
            y = int(g["key"])
        except (TypeError, ValueError):
            continue
        if y in out:
            out[y] = g["count"]
    return out


def openalex_search(search: str, per_page: int = 25, filter_: str | None = None, sort: str | None = None,
                    select: str = "id,display_name,publication_year,cited_by_count,doi,ids,primary_location") -> list[dict]:
    p = {"search": search, "per_page": per_page, "select": select}
    if filter_:
        p["filter"] = filter_
    if sort:
        p["sort"] = sort
    return fetch.get_json("openalex", "/works", p).get("results", [])


def openalex_by_dois(dois: list[str], select: str = "id,doi,display_name,publication_year,publication_date,authorships,ids") -> dict[str, dict]:
    """Batch lookup by DOI (filter doi:a|b|..., 50 per call, about 0.0001 USD each). Keys are lower-case DOIs."""
    out: dict[str, dict] = {}
    for i in range(0, len(dois), 50):
        chunk = dois[i:i + 50]
        res = fetch.get_json("openalex", "/works", {"filter": "doi:" + "|".join(chunk), "per_page": 50,
                                                    "select": select}).get("results", [])
        for w in res:
            d = (w.get("doi") or "").lower().replace("https://doi.org/", "")
            if d:
                out[d] = w
    return out


# ---------------------------------------------------------------- Semantic Scholar (Asta key)


def s2_paper(paper_id: str, fields: str = "title,year,citationCount,externalIds") -> dict:
    return fetch.get_json("s2", f"/paper/{paper_id}", {"fields": fields})


def s2_batch(ids: list[str], fields: str = "title,year,citationCount,externalIds") -> list[dict | None]:
    out: list[dict | None] = []
    for i in range(0, len(ids), 500):
        out += fetch.post_json("s2", "/paper/batch", {"ids": ids[i:i + 500]}, {"fields": fields})
    return out


def s2_search(query: str, limit: int = 20, year: str | None = None,
              fields: str = "title,year,citationCount,externalIds,venue") -> list[dict]:
    p = {"query": query, "limit": limit, "fields": fields}
    if year:
        p["year"] = year
    return fetch.get_json("s2", "/paper/search", p).get("data", [])


# ---------------------------------------------------------------- PubMed


def pubmed_count(term: str, mindate: str | None = None, maxdate: str | None = None) -> int:
    p = {"db": "pubmed", "term": term, "retmode": "json", "retmax": 0}
    if mindate:
        p.update({"datetype": "pdat", "mindate": mindate, "maxdate": maxdate or "3000"})
    return int(fetch.get_json("pubmed", "/esearch.fcgi", p)["esearchresult"]["count"])


def pubmed_search(term: str, retmax: int = 20, sort: str = "relevance") -> list[str]:
    p = {"db": "pubmed", "term": term, "retmode": "json", "retmax": retmax, "sort": sort}
    return fetch.get_json("pubmed", "/esearch.fcgi", p)["esearchresult"]["idlist"]


def pubmed_summary(pmids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i in range(0, len(pmids), 200):
        chunk = pmids[i:i + 200]
        res = fetch.get_json("pubmed", "/esummary.fcgi", {"db": "pubmed", "id": ",".join(chunk), "retmode": "json"})
        r = res.get("result", {})
        for p in chunk:
            if p in r and not r[p].get("error"):
                out[p] = r[p]
    return out


# ---------------------------------------------------------------- arXiv

_NS = {"a": "http://www.w3.org/2005/Atom", "o": "http://a9.com/-/spec/opensearch/1.1/"}


_STOP = {"a", "an", "the", "of", "for", "and", "in", "on", "with", "to", "by", "from", "via", "using"}


def _arxiv_query(q: str) -> str:
    """AND of all content words (an exact-phrase search is far too narrow for counting)."""
    if re.search(r"\b(all|ti|abs|cat):", q):
        return q
    words = [w for w in re.findall(r"[A-Za-z0-9-]+", q) if w.lower() not in _STOP]
    return " AND ".join(f"all:{w}" for w in words) or f'all:"{q}"'


def arxiv_count(query: str, days: int = 365) -> int:
    end = dt.datetime.now(dt.timezone.utc)
    start = end - dt.timedelta(days=days)
    rng = f"submittedDate:[{start:%Y%m%d%H%M} TO {end:%Y%m%d%H%M}]"
    txt = fetch.request("arxiv", "/query", {"search_query": f"{_arxiv_query(query)} AND {rng}",
                                            "max_results": 1}, ttl=86400)  # max_results=0 returns HTTP 500
    root = ET.fromstring(txt)
    el = root.find("o:totalResults", _NS)
    return int(el.text) if el is not None and el.text else 0


OA_ARXIV_SOURCE = "S4306400194"  # OpenAlex source id of arXiv


def openalex_search_text(query: str) -> str:
    """An arXiv API query as text for an OpenAlex `title_and_abstract.search:` filter: field prefixes (all:, ti:,
    abs:, cat:...) removed, ANDNOT -> NOT, and the filter separators ',' and ':' replaced by spaces (review v0.7.1: a
    comma split the filter)."""
    q = re.sub(r"\b(?:all|ti|abs|au|cat|co|jr|rn|id):", " ", query or "")
    q = re.sub(r"\bANDNOT\b", "NOT", q)
    q = re.sub(r"[,:|]+", " ", q)
    return " ".join(q.split())


def arxiv_count_openalex(query: str, days: int = 365) -> int:
    """Fallback when the arXiv API refuses: OpenAlex works hosted on arXiv in the last `days`, matched on titles and
    abstracts (OpenAlex indexes arXiv with a lag of days to weeks, so this can be slightly lower)."""
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    return openalex_count(filter_=f"locations.source.id:{OA_ARXIV_SOURCE},from_publication_date:{since},"
                                  f"title_and_abstract.search:{openalex_search_text(query)}")


def arxiv_by_ids(ids: list[str]) -> dict[str, dict]:
    """Batch lookup by arXiv id via /query?id_list=... (up to 50 per call)."""
    out: dict[str, dict] = {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        txt = fetch.request("arxiv", "/query", {"id_list": ",".join(chunk), "max_results": len(chunk)}, ttl=30 * 86400)
        for e in ET.fromstring(txt).findall("a:entry", _NS):
            title = " ".join((e.find("a:title", _NS).text or "").split())
            if not title or title.lower() == "error":
                continue
            aid = re.sub(r"v\d+$", "", e.find("a:id", _NS).text.rsplit("/abs/", 1)[-1])
            authors = [" ".join((a.find("a:name", _NS).text or "").split()) for a in e.findall("a:author", _NS)]
            out[aid] = {"title": title, "authors": authors, "published": (e.find("a:published", _NS).text or "")[:10]}
    return out


def arxiv_search(query: str, max_results: int = 20, sort: str = "relevance") -> list[dict]:
    txt = fetch.request("arxiv", "/query", {"search_query": _arxiv_query(query), "max_results": max_results,
                                            "sortBy": sort}, ttl=86400)
    out = []
    for e in ET.fromstring(txt).findall("a:entry", _NS):
        aid = e.find("a:id", _NS).text.rsplit("/", 1)[-1]
        out.append({"arxiv": re.sub(r"v\d+$", "", aid),
                    "title": " ".join((e.find("a:title", _NS).text or "").split()),
                    "published": (e.find("a:published", _NS).text or "")[:10]})
    return out


# ---------------------------------------------------------------- others


def crossref_work(doi: str) -> dict:
    return fetch.get_json("crossref", f"/works/{doi}")["message"]


def icite(pmids: list[str]) -> list[dict]:
    out = []
    for i in range(0, len(pmids), 200):
        out += fetch.get_json("icite", "/pubs", {"pmids": ",".join(pmids[i:i + 200])}).get("data", [])
    return out


def opencitations_citations(doi: str) -> list[dict]:
    return fetch.get_json("opencitations", f"/citations/{doi}")


def hf_daily(date: str | None = None) -> list[dict]:
    return fetch.get_json("hf_daily", "/daily_papers", {"date": date} if date else {}, ttl=3600)


def github_repo(full_name: str) -> dict:
    return fetch.get_json("github", f"/repos/{full_name}", ttl=86400)


def openreview_search(term: str, limit: int = 10) -> list[dict]:
    return fetch.get_json("openreview", "/notes/search", {"term": term, "limit": limit}, ttl=86400).get("notes", [])
