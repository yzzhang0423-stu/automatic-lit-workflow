"""Step 2 G1/G2 dispositions and S9 seeds.

    litwf gemini-dispose <project> --checkpoint G1|G2 --audit 02_seeds/gemini/audit_g1.json [--add [ID ...]]
        Every Gemini claim gets a disposition: in_graph / added (with --add: resolved through OpenAlex/S2 and put
        into graph.db, then ranks are recomputed) / discarded:<verdict> / web-check (no identifier).
        --add alone adds every valid claim missing from the graph; --add 3 10.1117/12.2670767 adds only those
        claims (claim number n, or an identifier: DOI, PMID, arXiv id, with or without the doi:/pmid:/arxiv:
        prefix); the other valid missing claims get `not_added` (your decision, closed for the gate).
        Overlap = share of valid claims already in the graph; below `gemini_overlap_min` the coordinator stops.
    litwf seeds-final <project> --set A:<node>:bio B:<node>:ai [C:<node>:bio|ai] [--backup A:<node>:ai ...]
        Role C may be a dataset or resource paper (side ai is fine); at least one seed must be bio.
        Writes 02_seeds/seeds.json, builds the refs for the seeds and runs the citation audit (audit_seeds.json).
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from ..common import config, fetch, ids, ledger, state
from ..scoping import audit as audit_mod
from ..scoping.resolve import resolve
from . import providers as pv
from . import tracks
from .graphdb import Graph
from .snowball import Snowball


def _wanted(sel: list[str] | None, n: int, kind: str, value: str) -> bool:
    """Is claim n (identifier kind:value) selected by --add? None/[] = every claim."""
    if not sel:
        return True
    norm = {"doi": ids.norm_doi, "pmid": ids.norm_pmid, "arxiv": ids.norm_arxiv}[kind]
    for x in sel:
        x = x.strip()
        if x.isdigit() and len(x) < 6 and int(x) == n:
            return True
        k, _, v = x.partition(":") if x.split(":", 1)[0].lower() in ("doi", "pmid", "arxiv") else ("", "", x)
        if k and k.lower() != kind:
            continue
        if norm(v) == value or (kind == "pmid" and v.isdigit() and v == value):
            return True
    return False


def dispositions(g: Graph, rep: dict, add: bool, sb: Snowball | None, select: list[str] | None = None) -> list[dict]:
    out = []
    for i, r in enumerate(rep.get("rows", []), 1):
        c = r.get("input") or {}
        row = {"n": i, "claimed_title": (c.get("claimed_title") or c.get("title") or "")[:200],
               "verdict": r.get("verdict"), "identifier": "", "node": "", "disposition": "", "note": ""}
        if r.get("verdict") == "no_identifier":
            row["disposition"] = "web-check"
            row["note"] = "no identifier: search the web/Asta before use; else list as unverified"
            out.append(row)
            continue
        if not r.get("pass") and r.get("verdict") in ("error", "errored", "unresolved", "not_found") and not r.get("retracted"):
            row["disposition"] = f"recheck:{r.get('verdict')}"
            row["note"] = "upstream error or not found: rerun the audit; never treat as fabricated"
            out.append(row)
            continue
        if not r.get("pass"):
            row["disposition"] = f"discarded:{r.get('verdict')}" + (":retracted" if r.get("retracted") else "")
            out.append(row)
            continue
        (k, v), = r["use_identifier"].items()
        row["identifier"] = f"{k}:{v}"
        nid = g.resolve(k, v)
        if nid and not g.node(nid)["stub"] and g.node(nid)["origin"] == "gemini":
            row.update(node=nid, disposition="added", note="added by an earlier gemini-dispose run")
        elif nid and not g.node(nid)["stub"]:
            row.update(node=nid, disposition="in_graph")
        elif add and not _wanted(select, i, k, v):
            row.update(disposition="not_added", note="valid, not in the graph; not selected by --add <ids>")
        elif add:
            rec = None
            try:
                rec = pv.oa_resolve(k, v) if pv.available("openalex") else None
                if rec is None and pv.available("s2"):
                    rec = pv.s2_paper({"doi": "DOI:", "pmid": "PMID:", "arxiv": "ARXIV:"}[k] + v)
            except (fetch.SourceUnavailable, fetch.BudgetPause) as ex:
                row["note"] = str(ex)[:80]
            if rec:
                src = "openalex" if rec["ids"].get("openalex") else "s2"
                nid = sb.add(rec, 1, src) if sb else g.upsert(rec, stub=False, hop=1, origin="gemini")
                g.mark(nid, stub=0, origin="gemini")
                row.update(node=nid, disposition="added")
            else:
                row["disposition"] = "discarded:not_resolvable_in_graph_sources"
        else:
            row["disposition"] = "to_add"
            row["note"] = "valid and not in the graph: rerun with --add"
        out.append(row)
    return out


def gemini_dispose(args) -> int:
    root = state.project_dir(args.project)
    lim = config.limits()["seeds"]
    aud = Path(args.audit) if Path(args.audit).is_absolute() else root / args.audit
    rep = json.loads(aud.read_text(encoding="utf-8"))
    g = Graph(root / "02_seeds" / "cache" / "graph.db")
    add = args.add is not None and args.add is not False
    select = [x for x in args.add] if isinstance(args.add, list) else None
    sb = Snowball(g, lim, root) if add else None
    rows = dispositions(g, rep, add, sb, select)
    if select:
        unknown = [x for x in select if not any(_wanted([x], r["n"], *r["identifier"].split(":", 1))
                                                for r in rows if r["identifier"])]
        if unknown:
            print(f"--add: no valid claim matches {', '.join(unknown)} (check the claim numbers in the audit)")
    if add and any(r["disposition"] == "added" for r in rows):
        res = tracks.score(g, lim)
        tracks.write_tables(g, res, root / "02_seeds", lim["track_top_n"])
    g.close()
    out = root / "02_seeds" / "gemini" / f"dispositions_{args.checkpoint}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["n", "claimed_title", "verdict", "identifier", "node", "disposition", "note"])
        w.writeheader()
        w.writerows(rows)
    valid = [r for r in rows if r["disposition"] in ("in_graph", "added", "to_add", "not_added")]
    in_g = sum(r["disposition"] == "in_graph" for r in rows)
    overlap = round(in_g / len(valid), 3) if valid else None
    summ = {"checkpoint": args.checkpoint, "claims": len(rows), "valid": len(valid), "in_graph": in_g,
            "added": sum(r["disposition"] == "added" for r in rows),
            "not_added": sum(r["disposition"] == "not_added" for r in rows),
            "to_add": sum(r["disposition"] == "to_add" for r in rows),
            "discarded": sum(r["disposition"].startswith("discarded") for r in rows),
            "web_check": sum(r["disposition"] == "web-check" for r in rows), "overlap": overlap}
    meta_p = root / "02_seeds" / "gemini" / "overlap.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
    meta[args.checkpoint] = summ
    meta_p.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    ledger.log(root, f"Gemini {args.checkpoint} dispositions", [json.dumps(summ)])
    ledger.record_spend(root, f"Gemini {args.checkpoint} dispositions", fetch.spend())
    print(json.dumps(summ))
    if args.checkpoint == "G1" and overlap is not None and overlap < lim["gemini_overlap_min"]:
        state.add_pending(root, "gemini_overlap", f"G1 overlap {overlap:.0%} < {lim['gemini_overlap_min']:.0%}: "
                                                  "change anchors, or continue?")
        print(f"STOP: overlap {overlap:.0%} is below {lim['gemini_overlap_min']:.0%}. Ask the user whether to change "
              "anchors (back to S0) or continue; record `litwf decide <p> gemini_overlap_ok \"...\"`.")
    return 0


# ---------------------------------------------------------------- S9 seeds


def parse_set(items: list[str], g: Graph) -> list[dict]:
    out = []
    for it in items or []:
        parts = it.split(":")
        if len(parts) < 3:
            raise SystemExit(f"litwf: '{it}': use ROLE:<node id>:bio|ai")
        role, side = parts[0].upper(), parts[-1].lower()
        nid = ":".join(parts[1:-1])
        r = g.node(nid)
        if r is None:
            raise SystemExit(f"litwf: {nid} is not a node of graph.db")
        kind, value = next(((k, r[k]) for k in ("doi", "pmid", "arxiv") if r[k]), (None, None))
        if not kind:
            raise SystemExit(f"litwf: {nid} has no DOI/PMID/arXiv id; it cannot be audited, pick another paper")
        out.append({"node": nid, "role": role, "side": side, "kind": kind, "value": value, "title": r["title"],
                    "year": r["year"], "identifier": g.ident(r)})
    return out


def seeds_final(args) -> int:
    root = state.project_dir(args.project)
    g = Graph(root / "02_seeds" / "cache" / "graph.db")
    seeds = parse_set(args.set, g)
    backups = parse_set(args.backup, g)
    g.close()
    for b in backups:
        b["backup"] = True
    allp = seeds + backups
    (root / "02_seeds" / "seeds.json").write_text(json.dumps(allp, ensure_ascii=False, indent=1), encoding="utf-8")
    recs = resolve([(p["kind"], p["value"]) for p in allp])
    refs = []
    for p in allp:
        r = recs.get(ids.key(p["kind"], p["value"]))
        if r and r.get("title"):
            refs.append({"title": r["title"], p["kind"]: p["value"], "author": r.get("author"), "year": r.get("year"),
                         "source": "seeds"})
    (root / "02_seeds" / "refs_seeds.json").write_text(json.dumps(refs, ensure_ascii=False, indent=1), encoding="utf-8")
    rep = audit_mod.run(refs, root / "02_seeds" / "audit_seeds_raw")
    (root / "02_seeds" / "audit_seeds.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    s = rep["summary"]
    ledger.log(root, "S9 seeds", [f"{len(seeds)} seeds + {len(backups)} backups; audit passed {s['passed']}/{s['total']}"])
    ledger.record_spend(root, "S9 seeds", fetch.spend())
    print(f"{len(seeds)} seeds + {len(backups)} backups -> 02_seeds/seeds.json; audit passed {s['passed']}/{s['total']}")
    for r in rep["rows"]:
        if not r["pass"]:
            print(f"FAIL [{r['verdict']}] {r['input'].get('title', '')[:80]}: replace this seed")
    print("NOTE: identity check only. The seeds' content is checked in S8 (open full text) and by the user in seeds.md.")
    return 0
