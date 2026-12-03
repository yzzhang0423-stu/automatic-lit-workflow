"""Scholarly identifier parsing and normalisation (DOI, arXiv, PMID, PMCID)."""
from __future__ import annotations

import datetime as _dt
import re

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>`|,;\]\}]+)", re.I)
PMID_RE = re.compile(r"\bPMID[:\s]*?(\d{6,9})\b", re.I)
PMCID_RE = re.compile(r"\b(PMC\d{5,9})\b", re.I)
ARXIV_RE = re.compile(r"\barXiv[:\s/]*?(?:abs/)?(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
ARXIV_URL_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", re.I)
DOI_URL_PREFIX = re.compile(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", re.I)


def norm_doi(s: str) -> str:
    s = DOI_URL_PREFIX.sub("", s.strip())
    s = s.rstrip(".)]:")  # a DOI never ends in ':' ("DOI 10.5281/zenodo.15088516: data")
    # keep balanced parentheses inside DOIs such as 10.1016/S0140-6736(97)11096-0
    while s.count(")") > s.count("(") and s.endswith(")"):
        s = s[:-1]
    return s.lower()


def norm_arxiv(s: str) -> str:
    s = re.sub(r"^(arxiv:|https?://arxiv\.org/(abs|pdf)/)", "", s.strip(), flags=re.I)
    return re.sub(r"v\d+$", "", s.replace(".pdf", ""))


def norm_pmid(s: str) -> str:
    return re.sub(r"\D", "", s)


def extract(text: str) -> list[tuple[str, str]]:
    """Return (kind, value) pairs in order of first appearance, de-duplicated."""
    found: list[tuple[int, str, str]] = []
    for rx, kind, fn in ((DOI_RE, "doi", norm_doi), (PMID_RE, "pmid", norm_pmid),
                         (PMCID_RE, "pmcid", str.upper), (ARXIV_RE, "arxiv", norm_arxiv),
                         (ARXIV_URL_RE, "arxiv", norm_arxiv)):
        for m in rx.finditer(text):
            found.append((m.start(), kind, fn(m.group(1))))
    seen, out = set(), []
    for _, kind, val in sorted(found):
        if kind == "doi" and val.startswith("10.48550/arxiv."):
            kind, val = "arxiv", val.split("arxiv.", 1)[1]
        if (kind, val) not in seen:
            seen.add((kind, val))
            out.append((kind, val))
    return out


def key(kind: str, value: str) -> str:
    return f"{kind}:{value}"


def plausible_year(year, date: str | None = None, this_year: int | None = None) -> tuple[int | None, bool]:
    """(year, still_future). OpenAlex sometimes gives the next year (issue year) for papers already out; a
    future year is replaced by the year of `date` (e.g. publication_date) when that is not in the future.
    still_future is True when the year stays later than this year, so callers can flag it."""
    this_year = this_year or _dt.date.today().year
    try:
        y = int(year) if year not in (None, "") else None
    except (TypeError, ValueError):
        return None, False
    if y is None or y <= this_year:
        return y, False
    m = re.match(r"(\d{4})", str(date or ""))
    if m and int(m.group(1)) <= this_year:
        return int(m.group(1)), False
    return y, True
