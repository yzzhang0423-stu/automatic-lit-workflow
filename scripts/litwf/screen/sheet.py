"""Step 5: screening by the fast-research rules (Claude proposes, the user rules on borderline papers).

    litwf screen-sheet <project>   -> 05_screen/batches/screen_NNN.md (papers to read) + decisions.csv template
    litwf screen-check <project>   -> validates decisions.csv, lists borderline / gap-conflict rows, tier counts

decisions.csv columns:
  key, title, year, venue, tier_venue, cluster, roles, tier, reason, rules, borderline, gap_conflict, user_decision
  tier  : core / related / background / exclude
  rules : rule codes the paper hits, separated by "|": problem, challenge, state_gap, gap_truth, new_a, feasible
  borderline / gap_conflict: yes / no. Every row marked yes needs user_decision (the user's tier, or "agree").
Venue tier is shown for ordering only; it is never a reason to exclude.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from ..common import config, ledger, state
from ..verify import library as lib
from ..seeds.reading import fill_abstracts

RULES = ("problem", "challenge", "state_gap", "gap_truth", "new_a", "feasible")
COLS = ["key", "title", "year", "venue", "tier_venue", "cluster", "roles", "tier", "reason", "rules", "borderline",
        "gap_conflict", "user_decision"]


def cluster_names(root: Path) -> dict[str, str]:
    p = root / "03_network" / "cluster_names.json"
    return {k: (v or {}).get("name", "") for k, v in json.loads(p.read_text(encoding="utf-8")).items()} if p.exists() else {}


def eligible(rows: list[dict], root: Path) -> list[dict]:
    from ..verify.verify import resolutions
    res = resolutions(root)
    out = []
    for r in rows:
        act = (res.get(r["key"]) or {}).get("action", "")
        if r.get("status") == "needs_ruling" and not act.startswith(("keep", "replace")):
            continue
        if act == "drop":
            continue
        out.append(r)
    return out


def sheet(args) -> int:
    root = state.project_dir(args.project)
    rows = eligible(lib.read_papers(root), root)
    recs = {r["key"]: r for r in json.loads((root / "04_library" / "records.json").read_text(encoding="utf-8"))}
    names = cluster_names(root)
    g = lib._graph(root)
    # trial 2026-12-02: 91 of 171 rows had no abstract (OpenAlex withholds many publishers'); fetch missing ones
    nids = [recs[r["key"]]["node"] for r in rows if recs.get(r["key"], {}).get("node")]
    n_abs = fill_abstracts(g, [n for n in nids if g.node(n) is not None])
    g.commit()
    d = root / "05_screen"
    (d / "batches").mkdir(parents=True, exist_ok=True)
    size = config.limits()["screen"]["batch"]
    old = {}
    if (d / "decisions.csv").exists():
        with open(d / "decisions.csv", encoding="utf-8") as f:
            old = {r["key"]: r for r in csv.DictReader(f)}
    for f in (d / "batches").glob("screen_*.md"):
        f.unlink()
    no_abs = 0
    for i in range(0, len(rows), size):
        lines = [f"# Screening batch {i // size + 1}", "",
                 "Rules: problem / challenge / state_gap / gap_truth / new_a / feasible (lit-screen skill).", ""]
        for r in rows[i:i + size]:
            node = g.node(recs.get(r["key"], {}).get("node", "")) if recs.get(r["key"]) else None
            ab = (node["abstract"] if node is not None and node["abstract"] else "(no abstract in cache)")[:1500]
            no_abs += ab == "(no abstract in cache)"
            lines += [f"## {r['key']}: {r['title']}", f"{r['year']} · {r['venue']} · venue {r['tier']} · cluster "
                      f"{r['cluster']} {names.get(r['cluster'], '')} · roles {r['roles']} · verification {r['status']}",
                      "", ab, ""]
        (d / "batches" / f"screen_{i // size + 1:03d}.md").write_text("\n".join(lines), encoding="utf-8")
    g.close()
    with open(d / "decisions.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            o = old.get(r["key"], {})
            w.writerow({"key": r["key"], "title": r["title"], "year": r["year"], "venue": r["venue"],
                        "tier_venue": r["tier"], "cluster": r["cluster"], "roles": r["roles"],
                        **{k: o.get(k, "") for k in ("tier", "reason", "rules", "borderline", "gap_conflict", "user_decision")}})
    n_b = (len(rows) + size - 1) // size
    ledger.log(root, "S5 screen sheet", [f"{len(rows)} papers, {n_b} batches, {n_abs} abstracts fetched, "
                                         f"{no_abs} without abstract"])
    print(f"{len(rows)} papers in {n_b} batches ({n_abs} abstracts fetched, {no_abs} still without) -> "
          "05_screen/batches/; fill 05_screen/decisions.csv")
    return 0


def check_rows(rows: list[dict]) -> dict:
    tiers = config.limits()["screen"]["tiers"]
    bad, ask, counts = [], [], {t: 0 for t in tiers}
    for r in rows:
        t = (r.get("tier") or "").strip().lower()
        rules = [x.strip() for x in (r.get("rules") or "").split("|") if x.strip()]
        probs = []
        if t not in tiers:
            probs.append("tier")
        if not (r.get("reason") or "").strip():
            probs.append("reason")
        if t in tiers and t != "exclude" and not rules:
            probs.append("rules")
        if any(x not in RULES for x in rules):
            probs.append("unknown rule")
        if (r.get("borderline") or "").lower() not in ("yes", "no") or (r.get("gap_conflict") or "").lower() not in ("yes", "no"):
            probs.append("borderline/gap_conflict yes|no")
        if probs:
            bad.append((r["key"], probs))
        else:
            counts[t] += 1
        if "yes" in ((r.get("borderline") or "").lower(), (r.get("gap_conflict") or "").lower()) and \
                not (r.get("user_decision") or "").strip():
            ask.append(r["key"])
    return {"rows": len(rows), "counts": counts, "invalid": bad, "awaiting_user": ask}


def check(args) -> int:
    root = state.project_dir(args.project)
    p = root / "05_screen" / "decisions.csv"
    with open(p, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    rep = check_rows(rows)
    print(json.dumps({k: v for k, v in rep.items() if k != "invalid"}))
    for k, probs in rep["invalid"][:30]:
        print(f"INVALID {k}: {', '.join(probs)}")
    for k in rep["awaiting_user"]:
        r = next(x for x in rows if x["key"] == k)
        print(f"ASK USER {k}: {r['title'][:80]} | proposed {r['tier']} | {r['reason'][:100]}")
    lim = config.limits()["screen"]
    if not lim["core_min"] <= rep["counts"]["core"] <= lim["core_max"]:
        print(f"NOTE core papers: {rep['counts']['core']} (gap_table.md expects {lim['core_min']}-{lim['core_max']})")
    ledger.log(root, "S5 screen check", [json.dumps({k: v for k, v in rep.items() if k != "invalid"})])
    return 0
