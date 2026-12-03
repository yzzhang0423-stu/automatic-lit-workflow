"""litwf: command-line entry for every lit-workflow script.

Run through bin/litwf, which sets the interpreter and PYTHONPATH.
"""
from __future__ import annotations

import argparse
import sys


def build() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="litwf", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("doctor", help="health check of all sources")
    p.add_argument("--json", action="store_true")
    p.add_argument("--only", help="comma-separated check keys, e.g. openalex,asta")
    p.add_argument("--reset-breaker", action="store_true",
                   help="clear stored circuit-breaker trips (~/.config/lit-workflow/cache/breaker.json) and exit")

    p = sub.add_parser("register-mcp", help="register asta/zotero/scholar-sidekick in ~/.claude.json")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--force", action="store_true")

    sub.add_parser("openreview-login", help="(run it yourself) get an OpenReview token")

    p = sub.add_parser("status", help="project status")
    p.add_argument("project", nargs="?")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("init", help="create a project workspace")
    p.add_argument("name")

    p = sub.add_parser("stage", help="set the current stage")
    p.add_argument("project")
    p.add_argument("stage")
    p.add_argument("--step", type=int)

    p = sub.add_parser("decide", help="record one of the user's decisions")
    p.add_argument("project")
    p.add_argument("key")
    p.add_argument("value")

    p = sub.add_parser("pending", help="record a question waiting for the user")
    p.add_argument("project")
    p.add_argument("key")
    p.add_argument("question")

    p = sub.add_parser("degraded", help="record a fallback in use")
    p.add_argument("project")
    p.add_argument("source")
    p.add_argument("effect")

    p = sub.add_parser("commit", help="git commit the project workspace (checks the current step's gate)")
    p.add_argument("project")
    p.add_argument("message")
    p.add_argument("--wip", action="store_true", help="commit although the current step's gate fails")

    p = sub.add_parser("metrics", help="S1.3 per-direction counts and growth")
    p.add_argument("project")
    p.add_argument("--directions", default="01_scoping/directions.json")

    p = sub.add_parser("audit", help="citation audit (Sidekick + PMID check)")
    p.add_argument("project")
    p.add_argument("--input", required=True)
    p.add_argument("--out", required=True)

    p = sub.add_parser("refs", help="resolve identifiers to {title, author, year} records ready for `audit`")
    p.add_argument("project")
    p.add_argument("--ids", nargs="*", help="identifiers (DOI, PMID:..., arXiv:..., bare PMIDs/arXiv ids)")
    p.add_argument("--ids-file", help="text file containing identifiers")
    p.add_argument("--from-md", nargs="*", help="Markdown files to scan for identifiers (keeps the citing line)")
    p.add_argument("--source", default="", help="label stored in each record, e.g. 'R2 notes'")
    p.add_argument("--out", required=True)
    p.add_argument("--append", action="store_true", help="add to an existing refs file, skipping duplicates")

    p = sub.add_parser("refs-list", help="print 'Author Year, \"Title\", identifier' lines from a refs file")
    p.add_argument("project")
    p.add_argument("--refs", required=True, help="refs JSON, e.g. 01_scoping/refs_scoping.json")
    p.add_argument("--ids", nargs="*", help="only these identifiers, in this order (bare DOI / PMID / arXiv id)")

    p = sub.add_parser("gemini-claims", help="parse the reference table of a Gemini answer into claims JSON")
    p.add_argument("answer")
    p.add_argument("--out", required=True)
    p.add_argument("--source", default="gemini")

    p = sub.add_parser("peek", help="header, row count and value counts of a local xlsx/csv/tsv/json file")
    p.add_argument("file")
    p.add_argument("--top", type=int, default=8)
    p.add_argument("--sheet", type=int, default=1)

    p = sub.add_parser("tokens", help="record model token use (e.g. subagents) in state.json")
    p.add_argument("project")
    p.add_argument("label", help="e.g. 'S1.2 R1 sonnet'")
    p.add_argument("n", type=int)

    p = sub.add_parser("ids", help="list identifiers in Markdown files with context")
    p.add_argument("files", nargs="+")

    p = sub.add_parser("gate", help="check a step's exit gate")
    p.add_argument("project")
    p.add_argument("--step", type=int, required=True)
    p.add_argument("--stage", help="only the checks up to this stage, e.g. S3 (step 2)")

    # ---- step 2 (lit-seeds)
    p = sub.add_parser("seed-anchors", help="S0: resolve anchors into the graph (02_seeds/anchors.md)")
    p.add_argument("project")
    p.add_argument("--add", nargs="*", help="identifiers of extra anchors (S0 top-up, S4 terms, G1 feedback)")
    p.add_argument("--side", choices=["bio", "ai"])
    p.add_argument("--role", choices=["A", "B", "C", "a", "b", "c"])
    p.add_argument("--why", help="where the added anchors come from")

    p = sub.add_parser("snowball", help="S1-S2: snowball + three-track ranks (02_seeds/cache/graph.db)")
    p.add_argument("project")
    p.add_argument("--round", type=int, default=1)
    p.add_argument("--max-nodes", type=int)

    p = sub.add_parser("rank", help="recompute ranks_A/B/C.csv from a graph")
    p.add_argument("project")
    p.add_argument("--graph", default="02_seeds/cache/graph.db")
    p.add_argument("--out-dir", default="02_seeds")

    for name, hlp in (("screen-batches", "S3: batch files for abstract-screener"),
                      ("screen-merge", "S3: merge screener output, draw the spot-check sample"),
                      ("screen-agree", "S3: disagreement rate of the spot-check"),
                      ("extract-merge", "S5: merge field-extractor output (quotes checked)")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("project")
    p = sub.add_parser("extract-batches", help="S5: batch files for field-extractor")
    p.add_argument("project")
    p.add_argument("--top", type=int)
    p = sub.add_parser("fulltext", help="open full text (Europe PMC / arXiv HTML) into 02_seeds/fulltext/")
    p.add_argument("project")
    p.add_argument("--ids", nargs="*", help="node ids (or DOI / arXiv / PMID)")
    p.add_argument("--extract-set", action="store_true", help="all papers selected for S5")
    p.add_argument("--max-chars", type=int, default=60000)
    p = sub.add_parser("hard-checks", help="S6: open code and data links")
    p.add_argument("project")
    p.add_argument("--ids", nargs="*")
    p.add_argument("--repo", action="append", metavar="NODE=owner/name",
                   help="official repo the paper text does not link; verified like linked repos (repeatable)")
    p.add_argument("--reverdict", action="store_true", help="recompute code verdicts from hard_checks.json (no network)")
    p = sub.add_parser("shortlist", help="S6: record the papers left after hard checks")
    p.add_argument("project")
    p.add_argument("--set", nargs="+", required=True, help="ROLE:<node id>, e.g. A:W123 B:W456")
    p = sub.add_parser("precedent", help="S7: four-route prior-work check")
    p.add_argument("project")
    p.add_argument("--months", type=int)
    p = sub.add_parser("gemini-dispose", help="G1/G2: disposition of every Gemini claim, overlap rate")
    p.add_argument("project")
    p.add_argument("--checkpoint", required=True, choices=["G1", "G2"])
    p.add_argument("--audit", required=True)
    p.add_argument("--add", nargs="*", default=None, metavar="ID",
                   help="add valid claims missing from the graph and re-rank; with ids (claim number, DOI, PMID, "
                        "arXiv id) only those")
    p = sub.add_parser("seeds-final", help="S9: write seeds.json and audit the seeds")
    p.add_argument("project")
    p.add_argument("--set", nargs="+", required=True, help="ROLE:<node id>:bio|ai")
    p.add_argument("--backup", nargs="*", default=[])

    # ---- step 3 (lit-network) and step 4 (lit-verify)
    p = sub.add_parser("expand", help="S3.1: expand the graph from the seeds (03_network/graph_expanded.db)")
    p.add_argument("project")
    p.add_argument("--max-nodes", type=int)
    p = sub.add_parser("cluster", help="S3.2: Louvain clusters on coupling + co-citation")
    p.add_argument("project")
    p.add_argument("--gamma", type=float)
    p.add_argument("--summary-only", action="store_true", help="rewrite clusters_summary from clusters.csv")
    p = sub.add_parser("render-network", help="S3.5: static HTML citation map")
    p.add_argument("project")
    p = sub.add_parser("library", help="S4.1: master table papers.csv + master.bib")
    p.add_argument("project")
    p = sub.add_parser("verify", help="S4.2: Sidekick audit + field check + open access + report")
    p.add_argument("project")
    p.add_argument("--oa", choices=["sidekick", "openalex"], default="sidekick")
    p.add_argument("--recheck-titles", nargs="*", metavar="KEY",
                   help="only re-examine 'registered title differs' rows (or these keys) for translated titles")
    p = sub.add_parser("field-check", help="field-level check of a .bib file against Crossref/arXiv")
    p.add_argument("bib")
    p.add_argument("--out")

    # ---- steps 5-7
    for name, hlp in (("screen-sheet", "S5: batches to read + decisions.csv template"),
                      ("screen-check", "S5: validate decisions.csv, list rows waiting for the user"),
                      ("zotero-plan", "S6: push_plan.csv from the screening decisions"),
                      ("zotero-push", "S6: write the confirmed plan to Zotero and read back"),
                      ("reading-pack", "S7: numbered paper list + Gemini prompt"),
                      ("reading-compare", "S7: compare the two outlines"),
                      ("reading-plan", "S7: reading_plan.md from the outlines and the resolved disagreements")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("project")
    p = sub.add_parser("zotero-index", help="S6: DOI/arXiv/PMID index of the Zotero library")
    p.add_argument("project")
    p.add_argument("--full", action="store_true")
    p = sub.add_parser("zotero-trash", help="S6: move this project's items to the Zotero trash")
    p.add_argument("project")
    p.add_argument("--keys", nargs="*")
    p.add_argument("--all-project", action="store_true")

    p = sub.add_parser("gemini", help="Gemini cross-check via the Gemini CLI (or agy-ask)")
    p.add_argument("mode", choices=["deep", "critique"])
    p.add_argument("--project", required=True)
    p.add_argument("--prompt-file", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--timeout", type=int, default=900)
    p.add_argument("--model", help="model id for this call (default: [gemini] in limits.toml, else the mode's model)")
    p.add_argument("--checkpoint", choices=["G1", "G2", "S1.6", "S7"],
                   help="G2: apply g2_model / g2_skip_when_g1_empty from limits.toml")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build().parse_args(argv)
    c = args.cmd
    if c == "doctor":
        from .setup import doctor as m
        return m.main(args)
    if c == "register-mcp":
        from .setup import register_mcp as m
        return m.main(args)
    if c == "openreview-login":
        from .setup import openreview_login as m
        return m.main(args)
    if c == "status":
        from . import status as m
        return m.main(args)
    if c in ("init", "stage", "decide", "pending", "degraded", "commit"):
        from .scoping import project as m
        return getattr(m, c)(args)
    if c == "metrics":
        from .scoping import metrics as m
        return m.main(args)
    if c == "audit":
        from .scoping import audit as m
        return m.main(args)
    if c == "refs":
        from .scoping import resolve as m
        return m.main(args)
    if c == "refs-list":
        from .scoping import resolve as m
        return m.list_main(args)
    if c == "gemini-claims":
        from .scoping import audit as m
        return m.gemini_claims(args)
    if c == "peek":
        from . import peek as m
        return m.main(args)
    if c == "tokens":
        from .scoping import project as m
        return m.tokens(args)
    if c == "ids":
        from .scoping import audit as m
        return m.extract_ids(args)
    if c == "gate":
        from . import gate as m
        return m.main(args)
    if c == "seed-anchors":
        from .seeds import snowball as m
        return m.seed_anchors(args)
    if c == "snowball":
        from .seeds import snowball as m
        return m.snowball(args)
    if c == "rank":
        from .seeds import tracks as m
        return m.main(args)
    if c in ("screen-batches", "screen-merge", "screen-agree", "extract-batches", "extract-merge", "fulltext"):
        from .seeds import reading as m
        return getattr(m, c.replace("-", "_"))(args)
    if c == "hard-checks":
        from .seeds import hard_checks as m
        return m.main(args)
    if c == "shortlist":
        from .seeds import precedent as m
        return m.shortlist(args)
    if c == "precedent":
        from .seeds import precedent as m
        return m.main(args)
    if c == "gemini-dispose":
        from .seeds import decide as m
        return m.gemini_dispose(args)
    if c == "seeds-final":
        from .seeds import decide as m
        return m.seeds_final(args)
    if c == "expand":
        from .seeds import snowball as m
        return m.expand(args)
    if c == "cluster":
        from .network import cluster as m
        return m.main(args)
    if c == "render-network":
        from .network import render as m
        return m.main(args)
    if c == "library":
        from .verify import library as m
        return m.main(args)
    if c == "verify":
        from .verify import verify as m
        return m.main(args)
    if c == "field-check":
        from .verify import field_check as m
        return m.main(args)
    if c in ("screen-sheet", "screen-check"):
        from .screen import sheet as m
        return {"screen-sheet": m.sheet, "screen-check": m.check}[c](args)
    if c.startswith("zotero-"):
        from .zotero import zot as m
        return getattr(m, c.replace("-", "_"))(args)
    if c in ("reading-pack", "reading-compare", "reading-plan"):
        from .reading import plan as m
        return getattr(m, c.replace("-", "_"))(args)
    if c == "gemini":
        from . import gemini as m
        return m.main(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
