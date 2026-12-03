"""Step 4: recognise translated titles, so a non-English paper indexed under its English title is not a title mismatch.

Trial 2026-12-02: auffret2013surface carried PubMed's English title "["Surface" capillaroscopy and trophic disorders
of the lower limbs]." while its DOI is registered under the French original "Capillaroscopie en « pleine peau » et
troubles trophiques des membres inférieurs"; Sidekick reported a mismatch and the coordinator had to rule.

Original-language and translated titles come from the sources that carry them:
  PubMed efetch   ArticleTitle (English, in [brackets] when translated), VernacularTitle (original), Language
  Crossref        original-title, translated-title, language
  OpenAlex        title, language
The two titles are versions of one paper only when ONE record states the link itself (review v0.7.1: matching the
library title to the PMID's PubMed title and the registered title to the DOI's Crossref title let an unrelated DOI
pass):
  PubMed     the library title matches ArticleTitle and the registered title matches VernacularTitle of the same record
  Crossref   the library title matches translated-title, or the registered title matches original-title, and the
             other title matches another title of the same Crossref record
Similarity >= 0.85 after removing PubMed's bracket convention. Identity only: first author and year are still checked
by the field check.
"""
from __future__ import annotations

import html
import re
from typing import Callable

from ..common import fetch
from . import field_check as fc

SIM = 0.85


def unbracket(title: str | None) -> str:
    """PubMed puts translated titles in square brackets and a final period: '[Title in English].'"""
    t = (title or "").strip()
    m = re.fullmatch(r"\[(.+)\]\.?", t, re.S)
    return m.group(1).strip() if m else t


def pubmed_titles(pmid: str) -> dict:
    txt = fetch.request("pubmed", "/efetch.fcgi", {"db": "pubmed", "id": pmid, "retmode": "xml"})
    get = lambda tag: [html.unescape(re.sub(r"<[^>]+>", "", x)).strip()  # noqa: E731
                       for x in re.findall(rf"<{tag}[^>]*>(.*?)</{tag}>", txt or "", re.S)]
    return {"article_title": (get("ArticleTitle") or [""])[0], "vernacular_title": (get("VernacularTitle") or [""])[0],
            "language": [x.lower() for x in get("Language")]}


def crossref_titles(doi: str) -> dict:
    rec = fc.crossref_doi(doi) or {}
    return {"title": (rec.get("title") or [""])[0], "original_title": (rec.get("original-title") or [""])[0],
            "translated_title": (rec.get("translated-title") or [""])[0], "language": (rec.get("language") or "").lower()}


def openalex_titles(doi: str) -> dict:
    try:
        w = fetch.get_json("openalex", f"/works/doi:{doi}", {"select": "title,language"})
    except fetch.SourceUnavailable:
        return {}
    return {"title": w.get("title") or "", "language": (w.get("language") or "").lower()}


Fetchers = dict[str, Callable[[str], dict]]
DEFAULT: Fetchers = {"pubmed": pubmed_titles, "crossref": crossref_titles, "openalex": openalex_titles}


def gather(rec: dict, fetchers: Fetchers | None = None) -> dict:
    """Title variants and languages of one library record from PubMed (PMID), Crossref and OpenAlex (DOI)."""
    fx = fetchers or DEFAULT
    out: dict = {"titles": [], "original": [], "languages": set(), "sources": [], "records": {}}
    for src, key in (("pubmed", "pmid"), ("crossref", "doi"), ("openalex", "doi")):
        if not rec.get(key):
            continue
        try:
            d = fx[src](rec[key]) or {}
        except fetch.SourceUnavailable:
            continue
        if not d:
            continue
        out["sources"].append(src)
        out["records"][src] = d
        langs = d.get("language") or []
        out["languages"] |= set([langs] if isinstance(langs, str) else langs) - {""}
        for k in ("article_title", "title", "translated_title"):
            if d.get(k):
                out["titles"].append((src, k, d[k]))
        for k in ("vernacular_title", "original_title"):
            if d.get(k):
                out["original"].append((src, k, d[k]))
    out["languages"] = sorted(out["languages"])
    return out


def _m(a: str | None, b: str) -> bool:
    return bool(a) and fc.sim(unbracket(a), b) >= SIM


def is_translation(local_title: str, registered_title: str, info: dict) -> tuple[bool, str]:
    """(True, why) when one record (one identifier) states that the library title and the registered title are two
    language versions of the same paper."""
    recs = info.get("records") or {}
    if not recs:
        return False, "no title variants found"
    lt, rt = unbracket(local_title), unbracket(registered_title)
    lang = f" (language: {', '.join(info['languages'])})" if info.get("languages") else ""
    pm = recs.get("pubmed") or {}
    if _m(pm.get("article_title"), lt) and _m(pm.get("vernacular_title"), rt):
        return True, "translated title: the library title matches pubmed article_title and the registered title " \
                     "matches pubmed vernacular_title of the same record" + lang
    cr = recs.get("crossref") or {}
    if _m(cr.get("translated_title"), lt) and (_m(cr.get("title"), rt) or _m(cr.get("original_title"), rt)):
        return True, "translated title: the library title matches crossref translated-title and the registered " \
                     "title matches the same crossref record" + lang
    if _m(cr.get("original_title"), rt) and (_m(cr.get("title"), lt) or _m(cr.get("translated_title"), lt)):
        return True, "translated title: the registered title matches crossref original-title and the library " \
                     "title matches the same crossref record" + lang
    return False, "no record states that the two titles are versions of one paper"
