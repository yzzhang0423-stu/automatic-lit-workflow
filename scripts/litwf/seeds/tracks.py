"""Three-track scoring (step 2 S2): percentile ranks within each track, never raw scores across tracks.

A nearest neighbour : bibliographic coupling with the anchors (shared references weighted by
                      1/log(2 + citations of the reference), weighted cosine), + co-citation with anchors (20 %).
B strongest baseline: co-citation Salton cosine c_aj / sqrt(c_a * c_j) with the anchors, citers limited to the last
                      `cocitation_window_years`, raw counts < `cocitation_min_raw` ignored (70 %) + times cited by
                      the top A candidates (30 %). Reviews are listed separately (reviews.csv), not ranked.
C problem definition: iCite RCR (60 %) + times cited by the top A/B candidates (40 %); only papers with a PMID,
                      a link to the anchor neighbourhood and a biomedical topic profile (share of OpenAlex topic
                      scores in Health / Life Sciences >= `c_bio_min_share`; generic AI papers such as DeepLab or
                      UNet++ have RCR but no such profile). Excluded ones go to ranks_C_not_bio.csv.
Venue tier is used only to break ties.

    litwf rank <project> [--graph 02_seeds/cache/graph.db] [--out-dir 02_seeds]
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
from pathlib import Path

from ..common import config, ledger, state, venues
from .graphdb import Graph

DEFAULT_REF_CITES = 20  # citation count assumed for references whose count is unknown


def percentiles(scores: dict[str, float]) -> dict[str, float]:
    """Rank-based percentile in [0, 1] (ties share the average rank); a raw score of 0 gets percentile 0, so
    papers with no signal do not rise to the middle through the tie average."""
    if not scores:
        return {}
    zero = {k for k, v in scores.items() if not v}
    items = sorted(scores.items(), key=lambda kv: kv[1])
    out, i, n = {}, 0, len(items)
    while i < n:
        j = i
        while j + 1 < n and items[j + 1][1] == items[i][1]:
            j += 1
        p = ((i + j) / 2) / (n - 1) if n > 1 else 1.0
        for k in range(i, j + 1):
            out[items[k][0]] = round(p, 4)
        i = j + 1
    for k in zero:
        out[k] = 0.0
    return out


def weight(c: int | None) -> float:
    return 1.0 / math.log(2 + (DEFAULT_REF_CITES if c is None else max(c, 0)))


def coupling(ra: set[str], rc: set[str], cites: dict[str, int | None]) -> float:
    shared = ra & rc
    if not shared:
        return 0.0
    num = sum(weight(cites.get(r)) ** 2 for r in shared)
    da = sum(weight(cites.get(r)) ** 2 for r in ra)
    dc = sum(weight(cites.get(r)) ** 2 for r in rc)
    return num / math.sqrt(da * dc) if da and dc else 0.0


def is_bio(row, lim: dict) -> bool:
    """Track C filter: the share of the paper's OpenAlex topics in Health / Life Sciences must reach
    `c_bio_min_share` (unknown share passes; `c_bio_filter = false` turns the filter off)."""
    if not lim.get("c_bio_filter", True):
        return True
    share = row["bio_share"]
    return share is None or share >= lim.get("c_bio_min_share", 0.25)


def score(g: Graph, lim: dict, this_year: int | None = None) -> dict:
    this_year = this_year or dt.date.today().year
    rows = {r["id"]: r for r in g.works("1=1")}
    nodes = {k: r for k, r in rows.items() if not r["stub"]}
    refs, citers = g.refs(), g.citers()
    anchors = [a for a in g.anchors() if a in rows]
    cites = {k: (r["cited_by"] if r["cited_by"] is not None else len(citers.get(k, ()))) for k, r in rows.items()}
    year = {k: r["year"] for k, r in rows.items()}
    cand = [k for k in nodes if k not in anchors]

    # ---- A: coupling (+ co-citation with anchors as secondary signal)
    win = this_year - lim["cocitation_window_years"]
    anchor_citers = {a: {c for c in citers.get(a, ()) if (year.get(c) or 0) >= win} for a in anchors}
    cocit_raw: dict[str, int] = {}
    salton: dict[str, float] = {}
    for a in anchors:
        ca = len(anchor_citers[a])
        if not ca:
            continue
        counts: dict[str, int] = {}
        for c in anchor_citers[a]:
            for j in refs.get(c, ()):
                if j != a and j in nodes:
                    counts[j] = counts.get(j, 0) + 1
        for j, n in counts.items():
            cocit_raw[j] = cocit_raw.get(j, 0) + n
            if n >= lim["cocitation_min_raw"]:
                cj = max(cites.get(j) or 0, n)
                salton[j] = salton.get(j, 0.0) + n / math.sqrt(ca * cj)
    coup = {}
    for c in cand:
        rc = refs.get(c)
        if not rc:
            continue
        s = sum(coupling(refs[a], rc, cites) for a in anchors if refs.get(a))
        if s > 0:
            coup[c] = s
    a_cand = set(coup) | {j for j in cocit_raw if j not in anchors}
    pa_c = percentiles({k: coup.get(k, 0.0) for k in a_cand})
    pa_s = percentiles({k: cocit_raw.get(k, 0) for k in a_cand})
    sa = {k: round(0.8 * pa_c[k] + 0.2 * pa_s[k], 4) for k in a_cand}
    top_a = set(sorted(sa, key=lambda k: -sa[k])[:lim["track_top_n"]])

    # ---- B: co-citation Salton + cited by top A
    cited_by_a = {}
    for c in top_a:
        for j in refs.get(c, ()):
            if j in nodes and j not in anchors:
                cited_by_a[j] = cited_by_a.get(j, 0) + 1
    is_review = lambda k: (nodes[k]["type"] or "").lower() in ("review", "survey")  # noqa: E731
    b_all = {k for k in set(salton) | set(cited_by_a) if k in nodes and k not in anchors}
    reviews = sorted((k for k in b_all if is_review(k)), key=lambda k: -salton.get(k, 0))
    b_cand = [k for k in b_all if not is_review(k)]
    pb_s = percentiles({k: salton.get(k, 0.0) for k in b_cand})
    pb_a = percentiles({k: cited_by_a.get(k, 0) for k in b_cand})
    sb = {k: round(0.7 * pb_s[k] + 0.3 * pb_a[k], 4) for k in b_cand}
    top_b = set(sorted(sb, key=lambda k: -sb[k])[:lim["track_top_n"]])

    # ---- C: RCR + cited by top A/B, PMID required, linked to the anchor neighbourhood
    cited_by_ab = {}
    for c in top_a | top_b:
        for j in refs.get(c, ()):
            cited_by_ab[j] = cited_by_ab.get(j, 0) + 1
    linked = set()
    for a in anchors:
        linked |= refs.get(a, set()) | citers.get(a, set())
    c_link = [k for k in cand if nodes[k]["pmid"] and nodes[k]["rcr"] is not None
              and (k in linked or cited_by_ab.get(k) or cocit_raw.get(k, 0) >= lim["cocitation_min_raw"])]
    c_cand, c_not_bio = [], []
    for k in c_link:
        (c_not_bio if not is_bio(nodes[k], lim) else c_cand).append(k)
    pc_r = percentiles({k: nodes[k]["rcr"] for k in c_cand})
    pc_a = percentiles({k: cited_by_ab.get(k, 0) for k in c_cand})
    sc = {k: round(0.6 * pc_r[k] + 0.4 * pc_a[k], 4) for k in c_cand}

    signals = {k: {"coupling": round(coup.get(k, 0.0), 4), "cocit": cocit_raw.get(k, 0),
                   "salton": round(salton.get(k, 0.0), 4), "cited_by_topA": cited_by_a.get(k, 0),
                   "cited_by_topAB": cited_by_ab.get(k, 0)} for k in nodes}
    for k in nodes:
        signals[k]["bio_share"] = nodes[k]["bio_share"]
    return {"A": sa, "B": sb, "C": sc, "reviews": reviews, "signals": signals, "anchors": anchors,
            "c_not_bio": sorted(c_not_bio, key=lambda k: -(nodes[k]["rcr"] or 0))}


COLS = ["rank", "id", "identifier", "title", "year", "venue", "tier", "type", "cited_by", "rcr", "score", "signals"]


def ordered(g: Graph, scores: dict[str, float]) -> list[str]:
    tiers = {}
    for k in scores:
        r = g.node(k)
        tiers[k] = venues.tier(r["venue"]) if r else 9
    return sorted(scores, key=lambda k: (-scores[k], tiers[k], k))


def write_tables(g: Graph, res: dict, out_dir: Path, top_n: int) -> dict[str, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for t in ("A", "B", "C"):
        keys = ordered(g, res[t])[:top_n]
        counts[t] = len(keys)
        with open(out_dir / f"ranks_{t}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(COLS)
            for i, k in enumerate(keys, 1):
                r = g.node(k)
                w.writerow([i, k, g.ident(r), r["title"], r["year"], r["venue"], venues.label(r["venue"]), r["type"],
                            r["cited_by"], r["rcr"], res[t][k], json.dumps(res["signals"].get(k, {}))])
    with open(out_dir / "reviews.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "identifier", "title", "year", "salton"])
        for k in res["reviews"][:top_n]:
            r = g.node(k)
            w.writerow([k, g.ident(r), r["title"], r["year"], res["signals"][k]["salton"]])
    with open(out_dir / "ranks_C_not_bio.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "identifier", "title", "year", "rcr", "bio_share"])
        for k in res.get("c_not_bio", [])[:top_n]:
            r = g.node(k)
            w.writerow([k, g.ident(r), r["title"], r["year"], r["rcr"], r["bio_share"]])
    (out_dir / "tracks.json").write_text(json.dumps({t: res[t] for t in ("A", "B", "C")}), encoding="utf-8")
    return counts


def read_ranks(out_dir: Path, track: str) -> list[dict]:
    p = out_dir / f"ranks_{track}.csv"
    if not p.exists():
        return []
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main(args) -> int:
    root = state.project_dir(args.project)
    lim = config.limits()["seeds"]
    g = Graph(root / args.graph)
    res = score(g, lim)
    counts = write_tables(g, res, root / args.out_dir, lim["track_top_n"])
    msg = (f"ranks: A {counts['A']} (of {len(res['A'])}), B {counts['B']} (of {len(res['B'])}), "
           f"C {counts['C']} (of {len(res['C'])}; {len(res['c_not_bio'])} without a biomedical topic profile -> "
           f"ranks_C_not_bio.csv), reviews listed {min(len(res['reviews']), lim['track_top_n'])}")
    fut = g.future_years()
    if fut:
        msg += (f"\nWARN {len(fut)} papers still carry a future year (no source gave a plausible one): "
                + ", ".join(f"{k} {y}" for k, y in fut[:10]))
    g.close()
    ledger.log(root, "S2 rank", [msg])
    print(msg)
    return 0
