"""Field-level reference check (nature-ref-verifier rules as a deterministic script).

Adapted from tests/ref-verify/nrv_emulate.py. Fetch the authoritative record (Crossref by DOI; arXiv API for
eprints; Crossref title search when there is no identifier), compare field by field and grade:
  red    (critical): title mismatch (similarity < 0.85), first author differs, authors missing, author order,
                     pages off by >= 5, DOI / arXiv id does not resolve
  yellow (check)   : year, volume, small page differences; "authors missing" for preprints, conference papers and
                     records with more than 10 authors (v0.3 relaxation)
  info             : title case / punctuation only
Grade: "fix" (any red) / "check" (any yellow) / "ok" / "unverifiable" (no identifier and no title-search match).

    litwf field-check <file.bib> [--out result.json]
"""
from __future__ import annotations

import difflib
import html
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

from ..common import fetch

PREPRINT_RE = re.compile(r"arxiv|biorxiv|medrxiv|preprint|ssrn|research square", re.I)


def parse_bib(text: str) -> list[dict]:
    out = []
    for m in re.finditer(r"@(\w+)\{([^,]+),(.*?)\}\s*(?=@|\Z)", text, re.S):
        typ, key, body = m.group(1).lower(), m.group(2), m.group(3)
        f = {k.lower(): v.strip() for k, v in re.findall(r"(\w+)\s*=\s*\{(.*?)\}(?=,\s*\w+\s*=|\s*$)", body, re.S)}
        f["key"], f["entrytype"] = key, typ
        out.append(f)
    return out


UMLAUT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})


def fold(s: str | None, umlaut: bool = False) -> str:
    """Lower-case ASCII: accents folded, HTML/MathML tags and entities removed (umlaut=True: ö -> oe)."""
    s = html.unescape(re.sub(r"<[^>]+>", "", s or ""))
    if umlaut:
        s = s.translate(UMLAUT)
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def norm(s: str | None) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", fold(s)).split())


def name_match(entry_name: str, record_family: str) -> bool:
    """Entry author (any form) vs a record's family name: accents folded, particles and compound names allowed
    ("van der Walt" ~ "Walt", "Velez Gonzalez" ~ "González", "Milletari" ~ "Milletarì")."""
    for um in (False, True):
        e = re.sub(r"[^a-z]", "", fold(entry_name, um))
        r = re.sub(r"[^a-z]", "", fold(record_family, um))
        if not e or not r:
            return True
        if r in e or e in r or (re.sub(r"[^a-z]", "", fold(entry_name.split(",")[0], um)) in r):
            return True
    return False


def sim(a: str | None, b: str | None) -> float:
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


def families(author_field: str | None) -> list[str]:
    if not author_field:
        return []
    out = []
    for a in author_field.split(" and "):
        a = a.strip()
        out.append(a.split(",")[0].strip() if "," in a else (a.split()[-1] if a.split() else a))
    return out


# ---------------------------------------------------------------- record fetchers (network)


def crossref_doi(doi: str) -> dict | None:
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi.strip(), flags=re.I)
    try:
        return fetch.get_json("crossref", f"/works/{doi}")["message"]
    except fetch.SourceUnavailable as ex:
        if "HTTP 404" in str(ex):
            return None
        raise


def crossref_search(title: str, first_author: str = "") -> dict | None:
    d = fetch.get_json("crossref", "/works", {"query.bibliographic": f"{title} {first_author}".strip(), "rows": 3})
    items = d.get("message", {}).get("items", [])
    best = max(items, key=lambda it: sim((it.get("title") or [""])[0], title), default=None)
    return best if best and sim((best.get("title") or [""])[0], title) > 0.9 else None


def arxiv_record(aid: str) -> dict | None:
    """arXiv API; if arXiv refuses (403/5xx), the S2 record of ARXIV:<id> (title, authors, year)."""
    try:
        txt = fetch.request("arxiv", "/query", {"id_list": aid, "max_results": 1}, ttl=30 * 86400)
    except fetch.SourceUnavailable:
        try:
            p = fetch.get_json("s2", f"/paper/ARXIV:{aid}", {"fields": "title,year,authors"})
        except fetch.SourceUnavailable:
            return None
        return {"title": [p.get("title") or ""], "author": [{"family": (a.get("name") or "").split()[-1]}
                                                             for a in p.get("authors") or [] if a.get("name")],
                "issued": {"date-parts": [[p.get("year")]]}, "type": "posted-content", "container-title": ["arXiv"]}
    ns = {"a": "http://www.w3.org/2005/Atom"}
    ent = ET.fromstring(txt).find("a:entry", ns)
    if ent is None or ent.find("a:title", ns) is None or (ent.find("a:title", ns).text or "").strip().lower() == "error":
        return None
    return {"title": [" ".join(ent.find("a:title", ns).text.split())],
            "author": [{"family": " ".join(a.find("a:name", ns).text.split()).split()[-1]} for a in ent.findall("a:author", ns)],
            "issued": {"date-parts": [[int(ent.find("a:published", ns).text[:4])]]}, "type": "posted-content",
            "container-title": ["arXiv"]}


# ---------------------------------------------------------------- comparison


def compare(e: dict, rec: dict) -> tuple[list[str], list[str], list[str], bool]:
    crit, warn, info = [], [], []
    rt = (rec.get("title") or [""])[0]
    s = sim(e.get("title"), rt)
    if s < 0.85:
        crit.append(f"title mismatch (sim={s:.2f}) -> {rt[:80]}")
    elif norm(e.get("title")) != norm(rt) or e.get("title") != rt:
        info.append("title case/punctuation")
    ra = [a.get("family", "") or a.get("name", "") for a in rec.get("author", []) or []]
    ea_full = [a.strip() for a in (e.get("author") or "").split(" and ") if a.strip()]
    ea = families(e.get("author"))
    venue = " ".join([e.get("journal", ""), e.get("booktitle", ""), " ".join(rec.get("container-title") or [])])
    relaxed = (e.get("entrytype") in ("inproceedings", "conference") or bool(e.get("eprint")) or
               bool(PREPRINT_RE.search(venue)) or rec.get("type") in ("posted-content", "proceedings-article") or len(ra) > 10)
    if ea and ra:
        if not name_match(ea_full[0], ra[0]):
            crit.append(f"first author mismatch {ea[0]} != {ra[0]}")
        elif len(ea) < len(ra) and len(ra) <= 20 and not (len(ea) == 1 and "others" in (e.get("author") or "")):
            (warn if relaxed else crit).append(f"missing authors {len(ea)}/{len(ra)}")
        elif not all(name_match(x, y) for x, y in zip(ea_full, ra)):
            bad = next(i for i, (x, y) in enumerate(zip(ea_full, ra)) if not name_match(x, y))
            crit.append(f"author order mismatch (position {bad + 1}: {ea[bad]} != {ra[bad]})")
    ry = (rec.get("issued", {}).get("date-parts") or [[None]])[0][0]
    if e.get("year") and ry and str(e["year"]).isdigit() and int(e["year"]) != ry:
        warn.append(f"year {e['year']} != {ry}")
    if e.get("volume") and rec.get("volume") and str(e["volume"]) != str(rec["volume"]):
        warn.append(f"volume {e['volume']} != {rec['volume']}")
    ep, rp = (e.get("pages") or "").replace("--", "-"), rec.get("page") or ""
    if ep and rp and ep != rp:
        try:
            d = max(abs(int(a) - int(b)) for a, b in zip(re.findall(r"\d+", ep), re.findall(r"\d+", rp)))
        except ValueError:
            d = 99
        (crit if d >= 5 else warn).append(f"pages {ep} != {rp}")
    retracted = rt.upper().startswith("RETRACTED") or any(
        u.get("type") == "retraction" for u in rec.get("updated-by", []) or [])
    return crit, warn, info, retracted


Fetchers = dict[str, Callable]
LIVE: Fetchers = {"doi": crossref_doi, "arxiv": arxiv_record, "search": crossref_search}


def check(e: dict, fetchers: Fetchers | None = None) -> dict:
    fx = fetchers or LIVE
    if e.get("doi"):
        rec, via = fx["doi"](e["doi"]), "crossref-doi"
        if rec is None:
            return {"grade": "fix", "issues": ["DOI does not resolve (404)"], "via": via, "record": None}
    elif e.get("eprint"):
        rec, via = fx["arxiv"](e["eprint"]), "arxiv"
        if rec is None:
            return {"grade": "fix", "issues": ["arXiv id does not resolve"], "via": via, "record": None}
    else:
        rec, via = fx["search"](e.get("title", ""), (families(e.get("author")) or [""])[0]), "crossref-search"
        if rec is None:
            return {"grade": "unverifiable", "issues": ["no title-search match"], "via": via, "record": None}
    crit, warn, info, retr = compare(e, rec)
    grade = "fix" if crit else "check" if warn else "ok"
    return {"grade": grade, "red": crit, "yellow": warn, "issues": crit + warn + info, "retracted_hint": retr,
            "via": via, "record": slim(rec)}


def slim(rec: dict) -> dict:
    """Authoritative values kept for corrections."""
    return {"title": (rec.get("title") or [""])[0], "authors": [
        {"family": a.get("family", ""), "given": a.get("given", "")} for a in rec.get("author", []) or []],
            "year": (rec.get("issued", {}).get("date-parts") or [[None]])[0][0], "volume": rec.get("volume"),
            "issue": rec.get("issue"), "pages": rec.get("page"), "container": (rec.get("container-title") or [""])[0],
            "type": rec.get("type"), "doi": (rec.get("DOI") or "").lower() or None}


SYMBOL = {"ok": "✅ Verified", "check": "⚠️ Check suggested", "fix": "❌ Needs fix", "unverifiable": "❓ Unverifiable"}


def main(args) -> int:
    ents = parse_bib(Path(args.bib).read_text(encoding="utf-8"))
    res = {e["key"]: check(e) for e in ents}
    for k, v in res.items():
        print(f"{k:20} {SYMBOL[v['grade']]:20} retr={v.get('retracted_hint')} {'; '.join(v['issues'])}")
    if args.out:
        Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0
