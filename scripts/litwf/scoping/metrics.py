"""S1.3 size and growth of each candidate direction.

Input JSON (list), written by Claude after the broad scan, e.g. 01_scoping/directions.json:
  [{"id": "D1", "name": "...", "openalex_search": "nasopharyngeal carcinoma MRI segmentation",
    "arxiv_query": "nasopharyngeal carcinoma segmentation", "pubmed_term": "...optional..."}]

Output: 01_scoping/direction_metrics.csv and .json
  per-year OpenAlex counts matching titles+abstracts (last N years incl. the current partial year), CAGR over
  the last 4 full years, the full-text match total for context (inflated for niche topics), arXiv submissions
  in the last 12 months, PubMed count over the last 5 years (if a term is given).
Warnings: a zero count usually means the query is too narrow (PubMed: MeSH indexing lags 1-2 years, so
  combine [Mesh] with [tiab] synonyms).
Cost: two OpenAlex group_by calls (about 0.002 USD) per direction.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
from pathlib import Path

from ..common import config, fetch, ledger, state
from ..sources import scholarly


def cagr(counts: dict[int, int]) -> float | None:
    this = dt.date.today().year
    full = [y for y in sorted(counts) if y < this][-4:]
    if len(full) < 2 or counts[full[0]] <= 0:
        return None
    n = len(full) - 1
    return round((counts[full[-1]] / counts[full[0]]) ** (1 / n) - 1, 3)


def compute(directions: list[dict]) -> list[dict]:
    lim = config.limits()["scoping"]
    out = []
    for d in directions:
        row: dict = {"id": d["id"], "name": d["name"], "errors": [], "warnings": []}
        try:
            by_year = scholarly.openalex_counts_by_year(d["openalex_search"], lim["metrics_years"])
            row["openalex_by_year"] = by_year
            row["openalex_cagr_4y"] = cagr(by_year)
            ft = scholarly.openalex_counts_by_year(d["openalex_search"], lim["metrics_years"], field="fulltext")
            row["openalex_fulltext_total"] = sum(ft.values())
            if sum(by_year.values()) == 0:
                row["warnings"].append("OpenAlex title+abstract count is 0: query too narrow or wrong terms")
        except fetch.BudgetPause:
            raise
        except fetch.SourceUnavailable as ex:
            row["errors"].append(f"openalex: {config.redact(ex)}")
        try:
            row["arxiv_12m"] = scholarly.arxiv_count(d.get("arxiv_query") or d["openalex_search"],
                                                     lim["arxiv_window_days"])
            row["arxiv_12m_source"] = "arxiv"
        except fetch.SourceUnavailable as ex:
            try:  # arXiv refused (403 / circuit open): count arXiv-hosted works in OpenAlex instead
                row["arxiv_12m"] = scholarly.arxiv_count_openalex(d.get("arxiv_query") or d["openalex_search"],
                                                                  lim["arxiv_window_days"])
                row["arxiv_12m_source"] = "openalex"
                row["warnings"].append(f"arXiv unavailable ({str(ex)[:60]}); arxiv_12m counted in OpenAlex (arXiv source)")
            except fetch.BudgetPause:
                raise
            except fetch.SourceUnavailable as ex2:
                row["errors"].append(f"arxiv: {ex}; openalex fallback: {config.redact(ex2)}")
        if d.get("pubmed_term"):
            try:
                y = dt.date.today().year
                row["pubmed_5y"] = scholarly.pubmed_count(d["pubmed_term"], f"{y - 4}/01/01", f"{y}/12/31")
                if row["pubmed_5y"] == 0:
                    row["warnings"].append("PubMed count is 0: add [tiab] synonyms ([Mesh] alone misses recent papers)")
            except fetch.SourceUnavailable as ex:
                row["errors"].append(f"pubmed: {ex}")
        out.append(row)
    return out


def write(rows: list[dict], out_dir: Path) -> None:
    (out_dir / "direction_metrics.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")
    years = sorted({y for r in rows for y in r.get("openalex_by_year", {})})
    with open(out_dir / "direction_metrics.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "name", *[f"openalex_ta_{y}" for y in years], "openalex_cagr_4y", "openalex_fulltext_total",
                    "arxiv_12m", "arxiv_12m_source", "pubmed_5y", "warnings", "errors"])
        for r in rows:
            by = r.get("openalex_by_year", {})
            w.writerow([r["id"], r["name"], *[by.get(y, by.get(str(y), "")) for y in years],
                        r.get("openalex_cagr_4y", ""), r.get("openalex_fulltext_total", ""), r.get("arxiv_12m", ""),
                        r.get("arxiv_12m_source", ""), r.get("pubmed_5y", ""), "; ".join(r["warnings"]), "; ".join(r["errors"])])


def main(args) -> int:
    root = state.project_dir(args.project)
    src = Path(args.directions) if Path(args.directions).is_absolute() else root / args.directions
    directions = json.loads(src.read_text(encoding="utf-8"))
    rows = compute(directions)
    write(rows, root / "01_scoping")
    ledger.log(root, "S1.3 direction metrics", [f"{r['id']} {r['name']}: cagr={r.get('openalex_cagr_4y')} "
                                                f"arxiv_12m={r.get('arxiv_12m')} errors={len(r['errors'])}" for r in rows])
    ledger.record_spend(root, "S1.3 direction metrics", fetch.spend())
    for r in rows:
        by = r.get("openalex_by_year", {})
        print(f"{r['id']}: {r['name'][:50]} | " + " ".join(f"{y}:{c}" for y, c in by.items())
              + f" | CAGR4y={r.get('openalex_cagr_4y')} | arXiv12m={r.get('arxiv_12m')}"
              + f" | fulltext6y={r.get('openalex_fulltext_total')}"
              + (f" | PubMed5y={r['pubmed_5y']}" if "pubmed_5y" in r else "")
              + (f" | WARN {r['warnings']}" if r["warnings"] else "")
              + (f" | ERR {r['errors']}" if r["errors"] else ""))
    return 0
