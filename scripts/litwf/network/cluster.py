"""Step 3: communities on a hybrid similarity graph (bibliographic coupling + co-citation), Louvain.

    litwf cluster <project> [--gamma G]   -> 03_network/clusters.csv, clusters_summary.md/.json
    litwf cluster <project> --summary-only  rewrite clusters_summary.md/.json from clusters.csv (no reclustering)
  The summary's "most cited" list per cluster keeps only papers whose title or abstract contains a terms.json
  phrase (generic hubs such as ResNet or PRISMA are listed separately as left out).

Similarity between two papers of the expanded graph:
  coupling   = weighted cosine of their reference sets (weights 1/log(2 + citations of the reference))
  co-citation= Salton cosine c_ij / sqrt(n_i n_j) over every known citing work
  sim        = 0.5 * coupling + 0.5 * co-citation   (references or citers shared by > 300 papers are skipped)
Louvain (modularity with resolution gamma) is implemented here (stdlib + numpy). Without --gamma, the
resolution is scanned and the first value giving `clusters_min`..`clusters_max` communities of at least
`min_cluster_size` papers is used (gamma closest to 1 preferred); smaller communities become cluster 0
("unclustered"). Leftovers then join the cluster holding most of their similarity (>= `attach_min_share` of
it and >= `attach_min_weight` in total; column `attached`), and the coverage is reported.
"""
from __future__ import annotations

import csv
import json
import math
import random
from collections import defaultdict
from pathlib import Path

import numpy as np

from ..common import config, ledger, state, venues
from ..seeds.graphdb import Graph
from ..seeds.tracks import weight

HUB = 300


def similarity(nodes: list[str], refs: dict[str, set[str]], cites: dict[str, int | None]) -> dict[tuple[int, int], float]:
    idx = {k: i for i, k in enumerate(nodes)}
    n = len(nodes)
    # coupling
    by_ref: dict[str, list[int]] = defaultdict(list)
    norm = np.zeros(n)
    for k in nodes:
        for r in refs.get(k, ()):
            w2 = weight(cites.get(r)) ** 2
            by_ref[r].append(idx[k])
            norm[idx[k]] += w2
    coup: dict[tuple[int, int], float] = defaultdict(float)
    for r, lst in by_ref.items():
        if len(lst) < 2 or len(lst) > HUB:
            continue
        w2 = weight(cites.get(r)) ** 2
        lst = sorted(lst)
        for a in range(len(lst)):
            for b in range(a + 1, len(lst)):
                coup[(lst[a], lst[b])] += w2
    # co-citation
    ncit = np.zeros(n)
    cocit: dict[tuple[int, int], float] = defaultdict(float)
    for c, rs in refs.items():
        lst = sorted(idx[r] for r in rs if r in idx)
        if len(lst) > HUB:
            continue
        for i in lst:
            ncit[i] += 1
        for a in range(len(lst)):
            for b in range(a + 1, len(lst)):
                cocit[(lst[a], lst[b])] += 1
    sim: dict[tuple[int, int], float] = {}
    for (a, b), v in coup.items():
        if norm[a] and norm[b]:
            sim[(a, b)] = 0.5 * v / math.sqrt(norm[a] * norm[b])
    for (a, b), v in cocit.items():
        if ncit[a] and ncit[b]:
            sim[(a, b)] = sim.get((a, b), 0.0) + 0.5 * v / math.sqrt(ncit[a] * ncit[b])
    return sim


# ---------------------------------------------------------------- Louvain


def _one_level(adj: list[dict[int, float]], gamma: float, rng: random.Random) -> list[int]:
    n = len(adj)
    k = [sum(a.values()) for a in adj]
    m2 = sum(k)
    comm = list(range(n))
    tot = k[:]
    if m2 == 0:
        return comm
    improved = True
    while improved:
        improved = False
        order = list(range(n))
        rng.shuffle(order)
        for i in order:
            ci = comm[i]
            w_to: dict[int, float] = defaultdict(float)
            for j, w in adj[i].items():
                if j != i:
                    w_to[comm[j]] += w
            tot[ci] -= k[i]
            best, best_gain = ci, w_to.get(ci, 0.0) - gamma * tot[ci] * k[i] / m2
            for c, w in w_to.items():
                g = w - gamma * tot[c] * k[i] / m2
                if g > best_gain + 1e-12:
                    best, best_gain = c, g
            tot[best] += k[i]
            if best != ci:
                comm[i] = best
                improved = True
    return comm


def louvain(n: int, edges: dict[tuple[int, int], float], gamma: float = 1.0, seed: int = 0) -> list[int]:
    """Community label per node (0..C-1)."""
    rng = random.Random(seed)
    adj: list[dict[int, float]] = [dict() for _ in range(n)]
    for (a, b), w in edges.items():
        if a != b and w > 0:
            adj[a][b] = adj[a].get(b, 0.0) + w
            adj[b][a] = adj[b].get(a, 0.0) + w
    labels = list(range(n))
    while True:
        comm = _one_level(adj, gamma, rng)
        ids = {c: i for i, c in enumerate(dict.fromkeys(comm))}
        comm = [ids[c] for c in comm]
        if len(ids) == len(adj):
            break
        labels = [comm[l] for l in labels]
        new: list[dict[int, float]] = [dict() for _ in range(len(ids))]
        for i, a in enumerate(adj):
            for j, w in a.items():
                new[comm[i]][comm[j]] = new[comm[i]].get(comm[j], 0.0) + w
        adj = new
    return labels


def modularity(n: int, edges: dict[tuple[int, int], float], labels: list[int]) -> float:
    k = np.zeros(n)
    for (a, b), w in edges.items():
        k[a] += w
        k[b] += w
    m2 = k.sum()
    if not m2:
        return 0.0
    q = sum(2 * w for (a, b), w in edges.items() if labels[a] == labels[b])
    tot = defaultdict(float)
    for i in range(n):
        tot[labels[i]] += k[i]
    return float(q / m2 - sum(t * t for t in tot.values()) / (m2 * m2))


def relabel(labels: list[int], min_size: int, key: list[float]) -> list[int]:
    """Clusters smaller than min_size -> 0; others renumbered 1.. by size (ties: summed key)."""
    size: dict[int, int] = defaultdict(int)
    score: dict[int, float] = defaultdict(float)
    for i, l in enumerate(labels):
        size[l] += 1
        score[l] += key[i]
    big = sorted((l for l in size if size[l] >= min_size), key=lambda l: (-size[l], -score[l]))
    new = {l: i + 1 for i, l in enumerate(big)}
    return [new.get(l, 0) for l in labels]


def attach_leftovers(labels: list[int], edges: dict[tuple[int, int], float], min_share: float, min_weight: float,
                     passes: int = 3) -> tuple[list[int], list[bool]]:
    """Unclustered papers (label 0) join the cluster they are most similar to when that cluster holds at least
    `min_share` of the paper's total similarity and the summed similarity is at least `min_weight`. Repeated up to
    `passes` times so chains of leftovers can follow. Returns (labels, attached flags)."""
    lab = labels[:]
    attached = [False] * len(lab)
    nb: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for (a, b), w in edges.items():
        if w > 0 and a != b:
            nb[a].append((b, w))
            nb[b].append((a, w))
    for _ in range(passes):
        moves = {}
        for i, l in enumerate(lab):
            if l or not nb.get(i):
                continue
            to: dict[int, float] = defaultdict(float)
            for j, w in nb[i]:
                if lab[j]:
                    to[lab[j]] += w
            if not to:
                continue
            total = sum(w for _, w in nb[i])
            ranked = sorted(to.items(), key=lambda kv: (-kv[1], kv[0]))
            c, w = ranked[0]
            if len(ranked) > 1 and ranked[1][1] >= w - 1e-12:
                continue  # tied between clusters: leave it unclustered
            if w >= min_weight and w / total >= min_share:
                moves[i] = c
        if not moves:
            break
        for i, c in moves.items():
            lab[i] = c
            attached[i] = True
    return lab, attached


def choose(n: int, edges: dict, lim: dict, key: list[float], gamma: float | None) -> tuple[list[int], float]:
    if gamma is not None:
        return relabel(louvain(n, edges, gamma), lim["min_cluster_size"], key), gamma
    tried = []
    for g in (1.0, 0.8, 1.25, 0.6, 1.5, 0.4, 2.0, 2.5, 3.0):
        lab = relabel(louvain(n, edges, g), lim["min_cluster_size"], key)
        c = len(set(lab) - {0})
        tried.append((abs(c - (lim["clusters_min"] + lim["clusters_max"]) / 2), g, lab))
        if lim["clusters_min"] <= c <= lim["clusters_max"]:
            return lab, g
    _, g, lab = min(tried, key=lambda t: t[0])
    return lab, g


def run(root: Path, gamma: float | None = None) -> dict:
    lim = config.limits()["network"]
    g = Graph(root / "03_network" / "graph_expanded.db")
    rows = {r["id"]: r for r in g.works("1=1")}
    nodes = [k for k, r in rows.items() if not r["stub"]]
    refs = g.refs()
    citers = g.citers()
    cites = {k: (r["cited_by"] if r["cited_by"] is not None else len(citers.get(k, ()))) for k, r in rows.items()}
    sim = similarity(nodes, refs, cites)
    key = [math.log1p(cites.get(k) or 0) for k in nodes]
    labels, used = choose(len(nodes), sim, lim, key, gamma)
    q = modularity(len(nodes), sim, labels)
    before = labels.count(0)
    labels, attached = attach_leftovers(labels, sim, lim.get("attach_min_share", 0.5), lim.get("attach_min_weight", 0.05))
    deg = defaultdict(float)
    for (a, b), w in sim.items():
        if labels[a] == labels[b]:
            deg[a] += w
            deg[b] += w
    seeds = set(g.anchors())
    out_rows = []
    for i, k in enumerate(nodes):
        r = rows[k]
        out_rows.append({"id": k, "cluster": labels[i], "identifier": g.ident(r), "title": r["title"], "year": r["year"],
                         "venue": r["venue"], "tier": venues.label(r["venue"]), "cited_by": r["cited_by"],
                         "internal_degree": round(deg[i], 4), "seed": int(k in seeds),
                         "attached": int(attached[i])})
    d = root / "03_network"
    with open(d / "clusters.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0]) if out_rows else ["id", "cluster"])
        w.writeheader()
        w.writerows(sorted(out_rows, key=lambda x: (x["cluster"] == 0, x["cluster"], -(x["cited_by"] or 0))))
    summary = summarize(g, out_rows, refs, cluster_terms(root))
    fut = g.future_years()
    n_cl = len(nodes) - labels.count(0)
    summary["coverage"] = {"nodes": len(nodes), "clustered": n_cl, "attached_leftovers": sum(attached),
                           "unclustered_after_louvain": before, "unclustered": labels.count(0),
                           "share_clustered": round(n_cl / len(nodes), 3) if nodes else 0.0}
    g.close()
    (d / "clusters_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "clusters_summary.md").write_text(summary_md(summary), encoding="utf-8")
    stats = {"nodes": len(nodes), "similarity_edges": len(sim), "gamma": used, "modularity": round(q, 3),
             "clusters": len(set(labels) - {0}), "unclustered_after_louvain": before, "attached_leftovers": sum(attached),
             "unclustered": labels.count(0), "coverage": summary["coverage"]["share_clustered"]}
    if fut:
        stats["future_year_flagged"] = [f"{k} {y}" for k, y in fut[:20]]
    return stats


def cluster_terms(root: Path) -> list[str]:
    """The project's terms.json phrases (S4), used to keep generic hubs (ResNet, PRISMA, Adam) out of the lists
    that name clusters."""
    from ..verify.library import protocol_terms
    return protocol_terms(root / "02_seeds")


def _abstract(g: Graph, nid: str) -> str:
    n = g.node(nid)
    return (n["abstract"] or "") if n is not None else ""


def summarize(g: Graph, rows: list[dict], refs: dict[str, set[str]], terms: list[str] | None = None) -> dict:
    """Per cluster: most cited papers that contain a terms.json phrase in title or abstract (all papers when the
    project has no terms.json), the most central papers (internal degree), the newest, and the generic hubs
    left out of the most-cited list."""
    from ..seeds.reading import fill_abstracts
    from ..verify.library import topical
    by: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by[r["cluster"]].append(r)
    lab = {r["id"]: r["cluster"] for r in rows}
    flows: dict[str, int] = defaultdict(int)
    for c, rs in refs.items():
        if c not in lab:
            continue
        for d in rs:
            if d in lab and lab[d] != lab[c] and lab[c] and lab[d]:
                flows[f"{lab[c]}->{lab[d]}"] += 1
    out = {"clusters": [], "flows": dict(sorted(flows.items(), key=lambda kv: -kv[1])[:40])}
    for c in sorted(k for k in by if k):
        rs = by[c]
        by_cites = sorted(rs, key=lambda r: -(r["cited_by"] or 0))
        if terms:
            on = [r for r in by_cites if topical(f"{r['title']} {_abstract(g, r['id'])}", terms)]
            top = on[:5]
            hubs = [r for r in by_cites[:10] if r not in on][:5]
        else:
            top, hubs = by_cites[:5], []
        new = sorted(rs, key=lambda r: -(r["year"] or 0))[:5]
        central = sorted(rs, key=lambda r: -float(r.get("internal_degree") or 0))[:5]
        fill_abstracts(g, [r["id"] for r in top + new + central])
        years = sorted(r["year"] for r in rs if r["year"])
        hist: dict[int, int] = defaultdict(int)
        for y in years:
            hist[y] += 1
        card = lambda r: {"id": r["id"], "identifier": r["identifier"], "title": r["title"], "year": r["year"],  # noqa: E731
                          "cited_by": r["cited_by"], "seed": r["seed"],
                          "abstract": ((g.node(r["id"])["abstract"] or "")[:700])}
        out["clusters"].append({"cluster": c, "size": len(rs), "seeds": [r["id"] for r in rs if r["seed"]],
                                "years": [years[0], years[len(years) // 2], years[-1]] if years else [],
                                "per_year": dict(sorted(hist.items())), "top_cited": [card(r) for r in top],
                                "top_cited_filter": "terms.json" if terms else "none",
                                "central": [card(r) for r in central], "newest": [card(r) for r in new],
                                "generic_hubs_left_out": [{"id": r["id"], "title": r["title"], "cited_by": r["cited_by"]}
                                                          for r in hubs]})
    return out


def summary_md(s: dict) -> str:
    lines = ["# Clusters (step 3, by `litwf cluster`)", "",
             "Read each cluster's most-cited and newest papers, then name it in 03_network/cluster_names.json.", ""]
    cv = s.get("coverage")
    if cv:
        lines += [f"Coverage: {cv['clustered']}/{cv['nodes']} papers clustered ({cv['share_clustered']:.0%}); "
                  f"{cv['attached_leftovers']} of {cv['unclustered_after_louvain']} Louvain leftovers attached to their "
                  f"most similar cluster (column `attached` in clusters.csv); {cv['unclustered']} remain unclustered.", ""]
    for c in s["clusters"]:
        filt = c.get("top_cited_filter") == "terms.json"
        lines += [f"## Cluster {c['cluster']} ({c['size']} papers, years {c['years']}, seeds {len(c['seeds'])})", "",
                  "Most cited on topic (title or abstract contains a terms.json phrase):" if filt else "Most cited:"]
        lines += [f"- {p['title']} ({p['year']}, {p['identifier']}, cited {p['cited_by']}) - {p['abstract'][:300]}"
                  for p in c["top_cited"]] or ["- (none: no member contains a terms.json phrase; likely a background "
                                               "cluster - use the central papers)"]
        if c.get("central"):
            lines += ["", "Most central (internal degree):"] + [
                f"- {p['title']} ({p['year']}, {p['identifier']}, cited {p['cited_by']})" for p in c["central"]]
        lines += ["", "Newest:"] + [f"- {p['title']} ({p['year']}, {p['identifier']}) - {p['abstract'][:300]}"
                                    for p in c["newest"]]
        if c.get("generic_hubs_left_out"):
            lines += ["", "Generic hubs left out of 'most cited' (no terms.json phrase; do not name the cluster after "
                      "them): " + "; ".join(f"{h['title'][:60]} ({h['cited_by']})" for h in c["generic_hubs_left_out"])]
        lines += [""]
    lines += ["## Citation flows between clusters (citing->cited: edges)", ""]
    lines += [f"- {k}: {v}" for k, v in s["flows"].items()]
    return "\n".join(lines) + "\n"


def summary_only(root: Path) -> dict:
    """Rewrite clusters_summary.md/.json from the existing clusters.csv (no reclustering)."""
    d = root / "03_network"
    with open(d / "clusters.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["cluster"] = int(r["cluster"])
        r["year"] = int(r["year"]) if r.get("year") else None
        r["cited_by"] = int(r["cited_by"]) if r.get("cited_by") not in (None, "") else None
        r["seed"] = int(r.get("seed") or 0)
    g = Graph(d / "graph_expanded.db")
    old = json.loads((d / "clusters_summary.json").read_text(encoding="utf-8")) if (d / "clusters_summary.json").exists() else {}
    summary = summarize(g, rows, g.refs(), cluster_terms(root))
    g.close()
    if old.get("coverage"):
        summary["coverage"] = old["coverage"]
    (d / "clusters_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "clusters_summary.md").write_text(summary_md(summary), encoding="utf-8")
    return {"clusters": len(summary["clusters"]), "filter": "terms.json" if cluster_terms(root) else "none",
            "hubs_left_out": sum(len(c["generic_hubs_left_out"]) for c in summary["clusters"])}


def main(args) -> int:
    root = state.project_dir(args.project)
    if getattr(args, "summary_only", False):
        stats = summary_only(root)
        ledger.log(root, "S3.2 cluster summary rewritten", [json.dumps(stats)])
        print(json.dumps(stats))
        return 0
    stats = run(root, args.gamma)
    ledger.log(root, "S3.2 cluster", [json.dumps(stats)])
    print(json.dumps(stats))
    return 0
