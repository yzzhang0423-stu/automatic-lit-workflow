"""Step 2 S0-S2 (and step 3 expansion): resolve anchors, snowball, fill metadata, score the three tracks.

    litwf seed-anchors <project> [--add <ids...> --side bio|ai --role A|B|C --why "..."]
        S0: resolve the protocol anchors (00_protocol/anchors.md) plus added ones -> 02_seeds/anchors.json/.md
    litwf snowball <project> [--round N] [--max-nodes N]
        S1-S2: full 1 hop + restricted 2nd hop, version merge, writes 02_seeds/cache/graph.db and ranks_A/B/C.csv
    litwf expand <project>   (step 3: seeds as anchors, network limits, 03_network/graph_expanded.db)

Sources: OpenAlex (refs free in each record; citers by `cites:` filter) + S2 references/citations for anchors
and the top `s2_hop2_top_n` of each track (edges are the union, each edge keeps its source) + iCite for PMIDs.
Fallbacks: no OpenAlex key -> S2 is the backbone; no S2 either -> OpenCitations. Each fallback is recorded.
Expansion limits (limits.toml [seeds]): citers above `citers_threshold` are capped to top-cited + recent;
reviews, datasets and foundation models do not expand forward in hop 2; the node cap stops new nodes.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from ..common import config, fetch, ids, ledger, state
from .. import gate
from . import providers as pv
from . import tracks
from .graphdb import Graph, norm_id, rec_ids

FOUNDATION = re.compile(r"\b(foundation model|segment anything|large language model|survey|review of|a review|"
                        r"benchmark dataset|dataset for)\b", re.I)


# ---------------------------------------------------------------- S0 anchors


def anchor_specs(root: Path) -> list[dict]:
    """Protocol anchors + anchors added in step 2 (02_seeds/anchors_added.json)."""
    out = []
    for r in gate.anchor_rows(root / "00_protocol" / "anchors.md"):
        if r["ids"]:
            k, v = r["ids"][0]
            out.append({"kind": k, "value": v, "role": r["role"], "side": r["side"], "title": r["title"],
                        "from": "protocol"})
    added = root / "02_seeds" / "anchors_added.json"
    if added.exists():
        out += json.loads(added.read_text(encoding="utf-8"))
    seen, uniq = set(), []
    for a in out:
        key = (a["kind"], a["value"])
        if key not in seen:
            seen.add(key)
            uniq.append(a)
    return uniq


def resolve_anchor(a: dict) -> dict:
    """Best record for an anchor from OpenAlex, S2 and iCite (merged by the graph)."""
    recs = []
    if pv.available("openalex"):
        try:
            r = pv.oa_resolve(a["kind"], a["value"])
            if r:
                recs.append(r)
        except (fetch.SourceUnavailable, fetch.BudgetPause):
            pass
    if pv.available("s2"):
        try:
            r = pv.s2_paper({"doi": "DOI:", "pmid": "PMID:", "arxiv": "ARXIV:"}[a["kind"]] + a["value"])
            if r:
                recs.append(r)
        except fetch.SourceUnavailable:
            pass
    pmid = a["value"] if a["kind"] == "pmid" else next((r["ids"].get("pmid") for r in recs if r["ids"].get("pmid")), None)
    if not pmid and a["kind"] == "doi":  # e.g. no OpenAlex key and S2 lacks the DOI: PubMed maps DOI -> PMID
        try:
            from ..sources import scholarly
            hit = scholarly.pubmed_search(f'"{a["value"]}"[AID]', retmax=1)
            pmid = hit[0] if hit else None
        except (fetch.SourceUnavailable, KeyError):
            pmid = None
    if pmid:
        try:
            recs += pv.icite([norm_id("pmid", pmid)])
        except fetch.SourceUnavailable:
            pass
    return {"spec": a, "records": recs}


def seed_anchors(args) -> int:
    root = state.project_dir(args.project)
    from .. import gate  # local import: gate imports seeds helpers for steps 2+
    missing = gate.step2_entry_failures(root)
    if missing:
        raise SystemExit("litwf: step 2 cannot start before the user has verified the anchors and confirmed the "
                         "protocol (step 1, S1.7):\n  - " + "\n  - ".join(missing))
    d = root / "02_seeds"
    d.mkdir(exist_ok=True)
    if args.add:
        added_p = d / "anchors_added.json"
        added = json.loads(added_p.read_text(encoding="utf-8")) if added_p.exists() else []
        for k, v in ids.extract(" ".join(args.add)):
            if k in ("doi", "pmid", "arxiv") and not any(x["kind"] == k and x["value"] == v for x in added):
                added.append({"kind": k, "value": v, "role": (args.role or "A").upper(), "side": args.side or "ai",
                              "title": "", "from": args.why or "added in step 2"})
        added_p.write_text(json.dumps(added, indent=1), encoding="utf-8")
    g = Graph(d / "cache" / "graph.db")
    rows, bad = [], []
    for a in anchor_specs(root):
        res = resolve_anchor(a)
        if not res["records"]:
            bad.append(f"{a['kind']}:{a['value']}")
            continue
        nid = None
        for r in res["records"]:
            nid = g.upsert(r, stub=False, hop=0, anchor=True, origin="anchor")
        n = g.node(nid)
        rows.append({"node": nid, "kind": a["kind"], "value": a["value"], "role": a["role"], "side": a["side"],
                     "from": a.get("from", ""), "title": n["title"], "year": n["year"], "openalex": n["openalex"],
                     "s2": n["s2"], "pmid": n["pmid"], "doi": n["doi"], "arxiv": n["arxiv"]})
    g.close()
    (d / "anchors.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# Resolved anchors (step 2 S0)", "",
             "Written by `litwf seed-anchors` from 00_protocol/anchors.md (+ anchors added in step 2).", "",
             "| # | Title | Identifier | Role | Side | OpenAlex | S2 | From |", "|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        lines.append(f"| {i} | {r['title']} | {r['kind']}: {r['value']} | {r['role']} | {r['side']} | "
                     f"{r['openalex'] or '-'} | {'yes' if r['s2'] else '-'} | {r['from']} |")
    if bad:
        lines += ["", "## Unresolved", ""] + [f"- {b}" for b in bad]
    (d / "anchors.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    n_bio = sum(r["side"].startswith("bio") for r in rows)
    ledger.log(root, "S0 anchors", [f"{len(rows)} resolved ({n_bio} bio), unresolved: {bad or 'none'}"])
    ledger.record_spend(root, "S0 anchors", fetch.spend())
    print(f"{len(rows)} anchors resolved ({n_bio} bio); unresolved: {', '.join(bad) or 'none'} -> 02_seeds/anchors.md")
    return 0


# ---------------------------------------------------------------- snowball


class Snowball:
    def __init__(self, g: Graph, lim: dict, root: Path, round_: int = 1, log=None):
        self.g, self.lim, self.root, self.round = g, lim, root, round_
        self.use_oa = pv.available("openalex")
        self.use_s2 = pv.available("s2")
        self.use_oc = not self.use_oa and not self.use_s2
        self.notes: list[str] = []
        self.cap_hit = False
        self.errors: dict[str, int] = {}
        self.log = log or (lambda m: None)

    def room(self) -> bool:
        ok = self.g.n_nodes() < self.lim["max_nodes"]
        if not ok and not self.cap_hit:
            self.cap_hit = True
            self.notes.append(f"node cap {self.lim['max_nodes']} reached: no new nodes after this point")
        return ok

    def _err(self, src: str, ex: Exception) -> None:
        self.errors[src] = self.errors.get(src, 0) + 1
        if isinstance(ex, fetch.BudgetPause):
            raise ex

    def add(self, rec: dict, hop: int, source: str) -> str:
        """Upsert a record (stub if the cap is reached and it is new) and its references."""
        exists = bool(self.g.find(rec_ids(rec)))  # aliases are normalised: look up with normalised ids
        stub = not rec.get("title") or (not exists and not self.room())
        nid = self.g.upsert(rec, stub=stub, hop=hop, origin=source, round_=self.round)
        if rec.get("refs") and not stub:
            for w in rec["refs"]:
                kind = "pmid" if source == "icite" else "openalex"
                rid = self.g.upsert({"ids": {kind: w}}, stub=True, hop=hop + 1, origin=source, round_=self.round)
                self.g.edge(nid, rid, source)
            self.g.mark(nid, refs_known=1)
        return nid

    def _cap(self, recs: list[dict], lim: dict) -> list[dict]:
        if len(recs) <= lim["citers_threshold"]:
            return recs
        top = sorted(recs, key=lambda r: -(r.get("cited_by") or 0))[:lim["citers_cap_top_cited"]]
        rec = sorted(recs, key=lambda r: -(r.get("year") or 0))[:lim["citers_cap_recent"]]
        seen, out = set(), []
        for r in top + rec:
            k = json.dumps(r["ids"], sort_keys=True)
            if k not in seen:
                seen.add(k)
                out.append(r)
        return out

    def expand(self, nid: str, child_hop: int, forward: bool = True, use_s2: bool = True, lim: dict | None = None):
        lim = lim or self.lim
        n = self.g.node(nid)
        ids_ = {k: n[k] for k in ("openalex", "doi", "pmid", "arxiv", "s2") if n[k]}
        # OpenAlex: references come with the record; citers by filter
        if self.use_oa and n["openalex"]:
            try:
                if not n["refs_known"]:
                    for r in pv.oa_batch([n["openalex"]]):
                        self.add(r, child_hop - 1, "openalex")
                if forward:
                    for r in pv.oa_citers(n["openalex"], n["cited_by"], lim):
                        cid = self.add(r, child_hop, "openalex")
                        self.g.edge(cid, nid, "openalex")
            except (fetch.SourceUnavailable, fetch.BudgetPause) as ex:
                self._err("openalex", ex)
        # Semantic Scholar: union of edges
        key = pv.s2_key(ids_)
        if self.use_s2 and use_s2 and key:
            try:
                for r in pv.s2_links(key, "references"):
                    rid = self.add(r, child_hop, "s2")
                    self.g.edge(nid, rid, "s2")
                if forward:
                    for r in self._cap(pv.s2_links(key, "citations"), lim):
                        cid = self.add(r, child_hop, "s2")
                        self.g.edge(cid, nid, "s2")
            except fetch.SourceUnavailable as ex:
                self._err("s2", ex)
        # OpenCitations only when both are missing
        if self.use_oc and n["doi"]:
            for d in pv.oc_links(n["doi"], "references"):
                self.g.edge(nid, self.g.upsert({"ids": {"doi": d}}, stub=True, hop=child_hop), "opencitations")
            if forward:
                for d in pv.oc_links(n["doi"], "citations")[:lim["citers_threshold"]]:
                    self.g.edge(self.g.upsert({"ids": {"doi": d}}, stub=True, hop=child_hop), nid, "opencitations")
        # iCite (biomedical edges)
        if n["pmid"]:
            try:
                for r in pv.icite([n["pmid"]]):
                    refs = r.pop("refs", [])
                    cit = r.pop("citers", [])
                    self.g.upsert(r, stub=False)
                    for p in refs:
                        self.g.edge(nid, self.g.upsert({"ids": {"pmid": p}}, stub=True, hop=child_hop), "icite")
                    if forward:
                        for p in sorted(cit, key=int, reverse=True)[:lim["citers_cap_top_cited"] + lim["citers_cap_recent"]]:
                            self.g.edge(self.g.upsert({"ids": {"pmid": p}}, stub=True, hop=child_hop), nid, "icite")
            except fetch.SourceUnavailable as ex:
                self._err("icite", ex)
        self.g.mark(nid, refs_known=1, citers_known=1 if forward else n["citers_known"])
        self.g.commit()

    def fill(self, priority: list[str]) -> int:
        """Fetch metadata (+ references) for stub nodes, in priority order, while there is room."""
        todo = [k for k in priority if (r := self.g.node(k)) is not None and r["stub"]]
        filled = 0
        oa_ids = [self.g.node(k)["openalex"] for k in todo if self.g.node(k)["openalex"]]
        if self.use_oa and oa_ids:
            for i in range(0, len(oa_ids), 100):
                if not self.room():
                    break
                try:
                    for r in pv.oa_batch(oa_ids[i:i + 100]):
                        self.add(r, 2, "openalex")
                        filled += 1
                except (fetch.SourceUnavailable, fetch.BudgetPause) as ex:
                    self._err("openalex", ex)
                    break
        rest = [k for k in todo if (r := self.g.node(k)) is not None and r["stub"]]
        keys = [pv.s2_key({c: self.g.node(k)[c] for c in ("s2", "doi", "arxiv", "pmid")}) for k in rest]
        keys = [k for k in keys if k]
        if self.use_s2 and keys and self.room():
            try:
                for r in pv.s2_batch(keys[: max(0, self.lim["max_nodes"] - self.g.n_nodes())]):
                    self.add(r, 2, "s2")
                    filled += 1
            except fetch.SourceUnavailable as ex:
                self._err("s2", ex)
        pm = [self.g.node(k)["pmid"] for k in rest if (r := self.g.node(k)) is not None and r["stub"] and r["pmid"]]
        if pm and self.room():
            try:
                for r in pv.icite(pm[: max(0, self.lim["max_nodes"] - self.g.n_nodes())]):
                    r.pop("refs", None)
                    r.pop("citers", None)
                    self.add(r, 2, "icite")
                    filled += 1
            except fetch.SourceUnavailable as ex:
                self._err("icite", ex)
        self.g.commit()
        return filled

    def enrich_rcr(self) -> int:
        pm = [r["pmid"] for r in self.g.works("stub=0 AND pmid IS NOT NULL AND rcr IS NULL")]
        if not pm:
            return 0
        try:
            recs = pv.icite(pm)
        except fetch.SourceUnavailable as ex:
            self._err("icite", ex)
            return 0
        for r in recs:
            r.pop("refs", None)
            r.pop("citers", None)
            self.g.upsert({"ids": r["ids"], "rcr": r["rcr"]}, stub=False)
        self.g.commit()
        return len(recs)

    def priority_stubs(self) -> list[str]:
        """Stubs worth filling: anchor references first, then papers co-cited with anchors (most first)."""
        anchors = self.g.anchors()
        refs, citers = self.g.refs(), self.g.citers()
        first = [r for a in anchors for r in refs.get(a, ())]
        counts: dict[str, int] = {}
        for a in anchors:
            for c in citers.get(a, ()):
                for j in refs.get(c, ()):
                    counts[j] = counts.get(j, 0) + 1
        co = [k for k, n in sorted(counts.items(), key=lambda kv: -kv[1]) if n >= self.lim["cocitation_min_raw"]]
        seen, out = set(), []
        for k in first + co:
            if k not in seen:
                seen.add(k)
                out.append(k)
        return out

    def agreement(self) -> dict:
        es = self.g.edge_sources()
        anchors = set(self.g.anchors())
        oa = {e for e, s in es.items() if "openalex" in s and (e[0] in anchors or e[1] in anchors)}
        s2 = {e for e, s in es.items() if "s2" in s and (e[0] in anchors or e[1] in anchors)}
        both = oa & s2
        union = oa | s2
        return {"openalex_edges": len(oa), "s2_edges": len(s2), "both": len(both),
                "agreement": round(len(both) / len(union), 3) if union else None}


def run(root: Path, db: Path, lim: dict, round_: int, label: str, anchor_nodes: list[str] | None = None,
        out_dir: Path | None = None) -> dict:
    t0 = time.time()
    g = Graph(db)
    sb = Snowball(g, lim, root, round_)
    if not sb.use_oa:
        state.add_degraded(root, "openalex", "no OpenAlex key: citation edges from S2 (+iCite); counts approximate")
        sb.notes.append("OpenAlex unavailable: S2 is the citation backbone")
    if sb.use_oc:
        state.add_degraded(root, "s2", "no OpenAlex or S2 key: OpenCitations edges only, recall lower")
        sb.notes.append("OpenAlex and S2 unavailable: OpenCitations only")
    anchors = anchor_nodes if anchor_nodes is not None else g.anchors()
    if anchor_nodes is not None:
        for a in anchor_nodes:
            g.mark(a, anchor=1, stub=0, hop=0)
    for a in anchors:
        if not g.node(a)["citers_known"]:
            sb.expand(a, 1, forward=True, use_s2=True)
    n1 = g.n_nodes()
    sb.fill(sb.priority_stubs())
    sb.enrich_rcr()
    res = tracks.score(g, lim)
    # second hop: top N of each track
    hop2 = []
    for t in ("A", "B", "C"):
        hop2 += [k for k in tracks.ordered(g, res[t])[:lim["second_hop_top_n"]] if k not in hop2]
    s2_top = set()
    for t in ("A", "B", "C"):
        s2_top |= set(tracks.ordered(g, res[t])[:lim["s2_hop2_top_n"]])
    todo = [k for k in hop2 if not g.node(k)["citers_known"]]
    quota = max(20, (lim["max_nodes"] - g.n_nodes()) // max(1, len(todo)))
    lim2 = dict(lim, citers_threshold=quota, citers_cap_top_cited=quota // 2, citers_cap_recent=quota // 2)
    skipped_fwd = []
    for k in todo:
        if not sb.room():
            break
        r = g.node(k)
        fwd = (r["type"] or "").lower() not in ("review", "dataset", "survey") and not FOUNDATION.search(r["title"] or "")
        if not fwd:
            skipped_fwd.append(k)
        sb.expand(k, 2, forward=fwd, use_s2=k in s2_top, lim=lim2)
    sb.fill(sb.priority_stubs())
    sb.enrich_rcr()
    res = tracks.score(g, lim)
    counts = tracks.write_tables(g, res, out_dir or db.parent.parent, lim["track_top_n"])
    agr = sb.agreement()
    g.set_meta(f"round{round_}", {"nodes_hop1": n1, "nodes": g.n_nodes(), "edges": g.n_edges(), "agreement": agr,
                                  "cap_hit": sb.cap_hit, "errors": sb.errors})
    stats = {"anchors": len(anchors), "nodes_after_hop1": n1, "nodes": g.n_nodes(), "edges": g.n_edges(),
             "hop2_expanded": len(todo), "hop2_no_forward": len(skipped_fwd), "cap_hit": sb.cap_hit,
             "agreement_openalex_s2": agr, "errors": sb.errors, "ranks": counts,
             "wall_s": round(time.time() - t0)}
    g.close()
    lines = [f"{k}: {json.dumps(v)}" for k, v in stats.items()] + sb.notes
    ledger.log(root, label, lines)
    ledger.record_spend(root, label, fetch.spend())
    return stats


def snowball(args) -> int:
    root = state.project_dir(args.project)
    lim = dict(config.limits()["seeds"])
    if args.max_nodes:
        lim["max_nodes"] = args.max_nodes
    if not (root / "02_seeds" / "anchors.json").exists():
        raise SystemExit("litwf: run `litwf seed-anchors` first (S0)")
    db = root / "02_seeds" / "cache" / "graph.db"
    if args.round > 1:  # new anchors from S4 / G1 were added with seed-anchors; they are anchors in the graph
        pass
    st = state.load(root)
    st["round"] = args.round
    state.save(root, st)
    stats = run(root, db, lim, args.round, f"S1-S2 snowball round {args.round}", out_dir=root / "02_seeds")
    print(json.dumps(stats))
    return 0


def expand(args) -> int:
    """Step 3: seeds (02_seeds/seeds.json) as anchors, network limits, separate database."""
    import shutil
    root = state.project_dir(args.project)
    seeds_p = root / "02_seeds" / "seeds.json"
    if not seeds_p.exists():
        raise SystemExit("litwf: 02_seeds/seeds.json missing (write it in S9 with `litwf seeds-final`)")
    src = root / "02_seeds" / "cache" / "graph.db"
    db = root / "03_network" / "graph_expanded.db"
    if not db.exists():
        db.parent.mkdir(exist_ok=True)
        shutil.copy(src, db)
    lim = dict(config.limits()["seeds"])
    net = config.limits()["network"]
    lim.update(max_nodes=args.max_nodes or net["max_nodes"], second_hop_top_n=net["second_hop_top_n"])
    g = Graph(db)
    nodes = []
    for s in json.loads(seeds_p.read_text(encoding="utf-8")):
        nid = g.resolve(s["kind"], s["value"]) or s.get("node")
        if nid and g.node(nid):
            nodes.append(nid)
    g.con.execute("UPDATE works SET anchor=0")
    g.close()
    if not nodes:
        raise SystemExit("litwf: no seed resolves in the graph")
    stats = run(root, db, lim, 1, "S3.1 expand", anchor_nodes=nodes, out_dir=root / "03_network")
    print(json.dumps(stats))
    return 0
