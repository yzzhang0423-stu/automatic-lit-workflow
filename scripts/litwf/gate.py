"""Exit gates: a step may not hand over to the next until every check passes.

    litwf gate <project> --step 1
Exit code 0 = pass, 1 = fail. Prints one line per check.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .common import config, ids, state

PROTOCOL_FILES = ["question.md", "criteria.md", "fields.md", "resources.md", "gap.md", "anchors.md"]


def _nonempty(p: Path, min_chars: int = 40) -> bool:
    return p.exists() and len(p.read_text(encoding="utf-8").strip()) >= min_chars


def anchor_rows(path: Path) -> list[dict]:
    """Parse the anchors table: | # | Title | Identifier | Role | Side | Source | Why |"""
    rows = []
    if not path.exists():
        return rows
    for ln in path.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) < 6 or not cells[0].isdigit():
            continue
        found = ids.extract(cells[2])
        rows.append({"n": int(cells[0]), "title": cells[1], "ids": found, "role": cells[3].upper(),
                     "side": cells[4].lower()})
    return rows


def anchor_check_rows(path: Path) -> list[dict]:
    """Parse anchor_check.md: | # | Anchor (identifier) | Role | Why | Where | Proposed by | Verdict | Note |"""
    rows = []
    if not path.exists():
        return rows
    for ln in path.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) >= 7 and cells[0].isdigit():
            found = ids.extract(cells[1])
            if not found:  # template placeholder row
                continue
            rows.append({"n": int(cells[0]), "ids": found, "verdict": cells[6].lower().strip("` ")})
    return rows


def _audit_pass_keys(path: Path) -> set[str]:
    if not path.exists():
        return set()
    rep = json.loads(path.read_text(encoding="utf-8"))
    keys = set()
    for r in rep.get("rows", []):
        if r.get("pass"):
            for kind in ("doi", "pmid", "arxiv"):
                v = (r.get("input") or {}).get(kind)
                if v:
                    fn = {"doi": ids.norm_doi, "pmid": ids.norm_pmid, "arxiv": ids.norm_arxiv}[kind]
                    keys.add(ids.key(kind, fn(str(v))))
    return keys


_NORM = {"doi": ids.norm_doi, "pmid": ids.norm_pmid, "arxiv": ids.norm_arxiv}
EXCLUDED_SECTION = re.compile(r"dropped|unverified|rejected|removed|failed", re.I)
EXCLUDED_LINE = re.compile(r"^[\s>*_\-]*(dropped|removed|rejected|excluded|failed)\b", re.I)


def _failed_keys(path: Path) -> set[str]:
    """Identifiers that must not be cited: failing references, and wrong identifiers dropped from passing claims."""
    if not path.exists():
        return set()
    bad: set[str] = set()
    for r in json.loads(path.read_text(encoding="utf-8")).get("rows", []):
        if "id_checks" in r:  # claims mode
            for k, x in r["id_checks"].items():
                if not r.get("pass") or x.get("status") != "consistent":
                    bad.add(ids.key(k, _NORM[k](str(x["value"])) if k in _NORM else x["value"]))
        elif not r.get("pass"):
            for k in _NORM:
                v = (r.get("input") or {}).get(k)
                if v:
                    bad.add(ids.key(k, _NORM[k](str(v))))
    return bad


def _cited_keys(paths: list[Path]) -> set[str]:
    """Identifiers cited in Markdown files, ignoring sections that list dropped/unverified items."""
    keys: set[str] = set()
    for p in paths:
        if not p.exists():
            continue
        keep, skip = [], False
        for ln in p.read_text(encoding="utf-8").splitlines():
            if ln.startswith("#"):
                skip = bool(EXCLUDED_SECTION.search(ln))
                continue
            # a line that itself says it lists dropped / failed items ("Dropped (failed audit): ...")
            if skip or EXCLUDED_LINE.match(ln):
                continue
            keep.append(ln)
        keys |= {ids.key(k, v) for k, v in ids.extract("\n".join(keep))}
    return keys


def known_keys(root: Path) -> set[str]:
    """Identifiers the project has verified: every row of 04_library/papers.csv (minus entries ruled 'drop') and
    every identifier that passed a citation audit anywhere in the project (step-1 audits, seeds, precedent, Gemini
    claims, reading additions), minus identifiers any audit marked wrong (review v0.7.1: a passed claim's
    points_elsewhere / unresolved identifier is not known). Library rows are verified in step 4 and stay known."""
    from .verify.verify import resolutions
    norm = {"doi": ids.norm_doi, "arxiv": ids.norm_arxiv, "pmid": ids.norm_pmid, "pmcid": str.upper}
    res = resolutions(root) if (root / "04_library" / "resolutions.csv").exists() else {}
    out: set[str] = set()
    for r in _csv_rows(root / "04_library" / "papers.csv"):
        if (res.get(r.get("key")) or {}).get("action") == "drop":
            continue
        for k, fn in norm.items():
            if (r.get(k) or "").strip():
                out.add(ids.key(k, fn(r[k])))
    passed: set[str] = set()
    failed: set[str] = set()
    for p in root.rglob("audit*.json"):
        if p.is_file():
            try:
                passed |= _audit_pass_keys(p)
                failed |= _failed_keys(p)
            except (json.JSONDecodeError, AttributeError, TypeError, KeyError):
                continue
    return out | (passed - failed)


def unknown_cited(root: Path, files: list[Path]) -> list[str]:
    """Identifiers written in these Markdown files (outside dropped/unverified sections) that are neither in the
    library nor in any passed audit; data-repository DOIs (Zenodo, figshare, ...) are datasets, not papers."""
    from .seeds.hard_checks import DATA_DOI
    known = known_keys(root)
    return sorted(k for k in _cited_keys(files) if k not in known
                  and not (k.startswith("doi:") and DATA_DOI.match(k[4:])))


PROSE_FILES = ["00_protocol/gap.md", "00_protocol/question.md", "00_protocol/anchors.md", "00_protocol/criteria.md"]


def step1(root: Path) -> list[tuple[str, bool, str]]:
    lim = config.limits()["scoping"]
    st = state.load(root)
    sc, pr = root / "01_scoping", root / "00_protocol"
    out: list[tuple[str, bool, str]] = []
    out.append(("intake.md written", _nonempty(sc / "intake.md"), "01_scoping/intake.md"))
    notes = list((sc / "research_notes").rglob("*.md"))
    deg = {d["source"] for d in st["degraded"]}
    out.append((f"research notes (>= {lim['researchers']})", len(notes) >= lim["researchers"] or "researchers" in deg,
                f"{len(notes)} files"))
    dm = sc / "direction_map.md"
    cards = re.findall(r"^###\s+D\d+", dm.read_text(encoding="utf-8"), re.M) if dm.exists() else []
    out.append((f"direction map with {lim['directions_min']}-{lim['directions_max']} cards",
                lim["directions_min"] <= len(cards) <= lim["directions_max"], f"{len(cards)} cards"))
    out.append(("direction metrics", (sc / "direction_metrics.csv").exists(), "01_scoping/direction_metrics.csv"))
    aud = sc / "audit_scoping.json"
    if aud.exists():
        s = json.loads(aud.read_text(encoding="utf-8"))["summary"]
        out.append(("scoping references audited", True, f"passed {s['passed']}/{s['total']}"))
    else:
        out.append(("scoping references audited", False, "01_scoping/audit_scoping.json missing"))
    kf = sc / "key_facts.json"
    out.append(("key facts checked", kf.exists() or "fact-checker" in deg,
                "01_scoping/key_facts.json" if kf.exists() else "missing (run the fact-checker, or record the fallback)"))
    out.append(("focused sweep written", _nonempty(sc / "focused_sweep.md"), "01_scoping/focused_sweep.md"))
    out.append(("direction selected by you", bool(state.decision(st, "direction_selected")),
                state.decision(st, "direction_selected") or "no decision 'direction_selected'"))
    gr = sc / "gemini_review.md"
    if "gemini" in deg:
        out.append(("Gemini review", True, "skipped (fallback recorded)"))
    else:
        txt = gr.read_text(encoding="utf-8") if gr.exists() else ""
        # only the Disagreements section itself, up to the next level-2 heading
        dis = re.split(r"^## ", txt.split("## Disagreements", 1)[1], maxsplit=1, flags=re.M)[0] \
            if "## Disagreements" in txt else None
        items = re.findall(r"^- ", dis, re.M) if dis else []
        unresolved = [ln for ln in (dis or "").splitlines() if ln.startswith("- ") and "Resolution:" not in ln]
        out.append(("Gemini review with every disagreement resolved", bool(dis is not None and not unresolved),
                    f"{len(items)} disagreements, {len(unresolved)} without 'Resolution:'" if dis is not None
                    else "01_scoping/gemini_review.md missing or has no '## Disagreements' section"))
    for f in PROTOCOL_FILES:
        out.append((f"00_protocol/{f}", _nonempty(pr / f), "present" if _nonempty(pr / f) else "missing or empty"))
    res = pr / "resources.md"
    out.append(("resources stated as numbers", res.exists() and bool(re.search(r"\d", res.read_text("utf-8"))), ""))
    rows = anchor_rows(pr / "anchors.md")
    out.append((f"{lim['anchors_min']}-{lim['anchors_max']} anchors", lim["anchors_min"] <= len(rows) <= lim["anchors_max"],
                f"{len(rows)} anchors"))
    out.append(("every anchor has an identifier", bool(rows) and all(r["ids"] for r in rows),
                (", ".join(str(r["n"]) for r in rows if not r["ids"]) or "ok") if rows else "no anchors"))
    out.append((">= 1 biomedical anchor", any(r["side"].startswith("bio") for r in rows), ""))
    passed = _audit_pass_keys(pr / "audit_anchors.json")
    bad = [str(r["n"]) for r in rows if not any(ids.key(k, v) in passed for k, v in r["ids"])]
    out.append(("every anchor passed the citation audit", bool(rows) and not bad,
                (f"failing/unaudited: {', '.join(bad)}" if bad else "ok") if rows else "no anchors"))
    gaud = sc / "gemini" / "audit_gemini.json"
    if "gemini" not in deg:
        out.append(("Gemini references audited", gaud.exists(), "01_scoping/gemini/audit_gemini.json"
                    if gaud.exists() else "missing: run `litwf gemini-claims` then `litwf audit`"))
        if gaud.exists():
            n_noid = json.loads(gaud.read_text(encoding="utf-8")).get("summary", {}).get("no_identifier", 0)
            txt = gr.read_text(encoding="utf-8") if gr.exists() else ""
            out.append(("Gemini claims without identifier listed as unverified",
                        n_noid == 0 or "## Unverified claims" in txt,
                        f"{n_noid} without identifier" + ("" if n_noid == 0 or "## Unverified claims" in txt
                                                           else ": add a '## Unverified claims' section")))
    bad = (_failed_keys(aud) | _failed_keys(gaud) | _failed_keys(pr / "audit_anchors.json")) & _cited_keys(
        [sc / "direction_map.md", sc / "focused_sweep.md", gr, pr / "anchors.md", pr / "gap.md", pr / "question.md"])
    out.append(("no failed or wrong identifier is cited", not bad, ", ".join(sorted(bad)) or "ok"))
    unk = unknown_cited(root, [root / f for f in PROSE_FILES])
    out.append(("every identifier in the protocol prose is in the library or a passed audit", not unk,
                f"unknown (typed by hand?): {', '.join(unk)}" if unk else "ok"))
    chk = anchor_check_rows(pr / "anchor_check.md")
    checked = {}
    for r in chk:
        for k, v in r["ids"]:
            checked[ids.key(k, v)] = r["verdict"]
    missing = [str(r["n"]) for r in rows if not any(ids.key(k, v) in checked for k, v in r["ids"])]
    not_ok = [str(r["n"]) for r in rows if any(ids.key(k, v) in checked for k, v in r["ids"])
              and not any(checked.get(ids.key(k, v)) == "verified" for k, v in r["ids"])]
    out.append(("anchor check list covers every anchor", bool(rows) and bool(chk) and not missing,
                f"anchors without a row: {', '.join(missing)}" if missing else
                ("00_protocol/anchor_check.md missing" if not chk else "ok")))
    out.append(("every anchor verified by you against the original text", bool(rows) and not missing and not not_ok,
                f"not 'verified' yet: anchors {', '.join(not_ok)}" if not_ok else ("ok" if rows and not missing else "")))
    out.append(("anchor check signed off by you", bool(state.decision(st, "anchors_verified")),
                "" if state.decision(st, "anchors_verified") else "no decision 'anchors_verified'"))
    out.append(("protocol confirmed by you", bool(state.decision(st, "protocol_confirmed")), ""))
    return out


def _jsonl_ids(p: Path) -> set[str]:
    out = set()
    if p.exists():
        for ln in p.read_text(encoding="utf-8").splitlines():
            try:
                out.add(json.loads(ln)["id"])
            except (json.JSONDecodeError, KeyError):
                pass
    return out


def _csv_rows(p: Path) -> list[dict]:
    import csv
    if not p.exists():
        return []
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def step2(root: Path, stage: str | None = None) -> list[tuple[str, bool, str]]:
    """Step 2 exit gate (v0.3 section 2.6); with stage=S<n>, only the checks up to that stage."""
    from .seeds import precedent, reading
    lim = config.limits()["seeds"]
    st = state.load(root)
    d = root / "02_seeds"
    deg = {x["source"] for x in st["degraded"]}
    upto = int(stage.lstrip("Ss")) if stage else 9
    out: list[tuple[int, str, bool, str]] = []
    anchors = json.loads((d / "anchors.json").read_text(encoding="utf-8")) if (d / "anchors.json").exists() else []
    n_bio = sum(a["side"].startswith("bio") for a in anchors)
    out.append((0, f">= {lim['anchors_min']} resolved anchors", len(anchors) >= lim["anchors_min"], f"{len(anchors)}"))
    out.append((0, ">= 1 biomedical anchor", n_bio >= 1, f"{n_bio}"))
    out.append((1, "graph built", (d / "cache" / "graph.db").exists(), "02_seeds/cache/graph.db"))
    ranks = {t: len(reading.tracks.read_ranks(d, t)) for t in "ABC"}
    out.append((2, "three rank tables", all(ranks.values()), json.dumps(ranks)))
    cand = {c["id"] for c in reading.candidates(root)} if all(ranks.values()) else set()
    scored = _jsonl_ids(d / "screen.jsonl")
    miss = cand - scored
    out.append((3, "every candidate screened (screen.jsonl)", bool(cand) and not miss,
                f"{len(cand) - len(miss)}/{len(cand)}" if cand else "no candidates"))
    agr = reading.agreement(root)
    ok_sp = agr["filled"] > 0 and agr["filled"] == agr["total"] and (
        agr["disagreement"] <= lim["spotcheck_max_disagreement"] or bool(state.decision(st, "spotcheck_override")))
    out.append((3, f"spot-check filled, disagreement <= {lim['spotcheck_max_disagreement']:.0%}", ok_sp,
                f"{agr['filled']}/{agr['total']} filled, disagreement {agr['disagreement']}"))
    out.append((4, f"loop rounds <= {lim['max_rounds']}", st.get("round", 1) <= lim["max_rounds"], f"round {st.get('round')}"))
    out.append((4, "terms.json written (S4)", (d / "terms.json").exists(), "02_seeds/terms.json"))
    ext = _jsonl_ids(d / "extract.jsonl")
    want = {c["id"] for c in reading.extract_set(root, lim["extract_top_n"])} if scored else set()
    # papers added later (S4 round 2, G1/G2 --add) can shift the selection; >= 30 of the current top must be done
    need = min(30, len(want))
    out.append((5, "field extraction covers the selected papers (extract.jsonl)", bool(ext) and len(ext & want) >= need,
                f"{len(ext & want)}/{len(want)} papers (need {need})"))
    rev = reading.review_open(root)
    out.append((5, "every extracted value not supported by its quote ruled (extract_review.csv)", not rev,
                f"{len(rev)} open: write accept/reject, rerun extract-merge" if rev else
                f"{len(reading.read_review(root))} reviewed"))
    hc = json.loads((d / "hard_checks.json").read_text(encoding="utf-8")) if (d / "hard_checks.json").exists() else []
    out.append((6, "hard checks run", bool(hc), f"{len(hc)} papers"))
    sl = json.loads((d / "shortlist.json").read_text(encoding="utf-8")) if (d / "shortlist.json").exists() else []
    out.append((6, "shortlist written", bool(sl), f"{len(sl)} papers"))
    concl = precedent.conclusion(d / "precedent_check.md")
    out.append((7, "prior-work conclusion stated", concl is not None, concl or "no 'Conclusion:' line with one of "
                + " / ".join(precedent.CONCLUSIONS)))
    closest = [ids.key(k, v) for ln in (d / "precedent_check.md").read_text(encoding="utf-8").split("## Closest 5", 1)[-1]
               .split("## Conclusion", 1)[0].splitlines() if ln.strip().startswith("|") for k, v in ids.extract(ln)] \
        if (d / "precedent_check.md").exists() else []
    passed = _audit_pass_keys(d / "audit_precedent.json")
    bad = [k for k in closest if k not in passed]
    out.append((7, "closest papers audited (audit_precedent.json)", bool(closest) and not bad,
                f"not passed: {', '.join(bad)}" if bad else f"{len(closest)} identifiers"))
    if "gemini" in deg:
        out.append((7, "Gemini G1/G2", True, "skipped (fallback recorded)"))
    else:
        from .gemini import skipped_g2
        for cp in ("G1", "G2"):
            sk = skipped_g2(root) if cp == "G2" else None
            if sk and not (d / "gemini" / "dispositions_G2.csv").exists():
                from .gemini import g2_skip_valid
                ok, why = g2_skip_valid(root)
                out.append((7, "Gemini G2: skipped by config", ok, why))
                continue
            rows = _csv_rows(d / "gemini" / f"dispositions_{cp}.csv")
            open_ = [r["n"] for r in rows if r["disposition"] in ("", "to_add") or r["disposition"].startswith("recheck")]
            out.append((5 if cp == "G1" else 7, f"Gemini {cp}: every claim has a disposition", bool(rows) and not open_,
                        f"{len(rows)} claims, open: {', '.join(open_) or 'none'}" if rows else
                        f"02_seeds/gemini/dispositions_{cp}.csv missing"))
        ov = json.loads((d / "gemini" / "overlap.json").read_text(encoding="utf-8")).get("G1", {}) \
            if (d / "gemini" / "overlap.json").exists() else {}
        low = ov.get("overlap") is not None and ov["overlap"] < lim["gemini_overlap_min"]
        out.append((5, f"G1 overlap >= {lim['gemini_overlap_min']:.0%} or your decision", bool(ov) and
                    (not low or bool(state.decision(st, "gemini_overlap_ok"))), f"overlap {ov.get('overlap')}"))
    seeds = [s for s in (json.loads((d / "seeds.json").read_text(encoding="utf-8")) if (d / "seeds.json").exists() else [])
             if not s.get("backup")]
    out.append((9, "2-3 seeds", 2 <= len(seeds) <= 3, f"{len(seeds)}"))
    out.append((9, ">= 1 biomedical seed", any(s["side"].startswith("bio") for s in seeds), ""))
    sp = _audit_pass_keys(d / "audit_seeds.json")
    out.append((9, "every seed passed the citation audit", bool(seeds) and all(ids.key(s["kind"], s["value"]) in sp
                                                                               for s in seeds), ""))
    hc_ids = {h["id"]: h for h in hc}
    no_rec = [s["node"] for s in seeds if s["node"] not in hc_ids]
    out.append((9, "every seed has a code/data verification record", bool(seeds) and not no_rec,
                f"missing: {', '.join(no_rec)}" if no_rec else "ok"))
    from .seeds.hard_checks import B_CODE_OK
    nob = [f"{s['node']} ({hc_ids.get(s['node'], {}).get('code_verdict', 'no record')})" for s in seeds
           if s["role"] == "B" and hc_ids.get(s["node"], {}).get("code_verdict", "") not in B_CODE_OK]
    ok_b = not nob or bool(state.decision(st, "b_code_ok"))
    out.append((9, "B seed has runnable code (train + inference, or inference/analysis)", ok_b,
                ("ok" if not nob else f"accepted by decision b_code_ok: {', '.join(nob)}") if ok_b else
                f"{', '.join(nob)}: rerun hard-checks with --repo, or record `litwf decide P b_code_ok \"...\"` "
                "after the user agrees"))
    out.append((9, "seeds.md written", _nonempty(d / "seeds.md", 200), "02_seeds/seeds.md"))
    bad = (_failed_keys(d / "audit_seeds.json") | _failed_keys(d / "audit_precedent.json")
           | _failed_keys(d / "gemini" / "audit_g1.json") | _failed_keys(d / "gemini" / "audit_g2.json")) & \
        _cited_keys([d / "seeds.md", d / "precedent_check.md"])
    out.append((9, "no failed or wrong identifier is cited", not bad, ", ".join(sorted(bad)) or "ok"))
    out.append((9, "seeds confirmed by you", bool(state.decision(st, "seeds_confirmed")), ""))
    return [(n, ok, det) for s_, n, ok, det in out if s_ <= upto]


def step3(root: Path) -> list[tuple[str, bool, str]]:
    lim = config.limits()["network"]
    st = state.load(root)
    d = root / "03_network"
    out = [("expanded graph", (d / "graph_expanded.db").exists(), "03_network/graph_expanded.db")]
    rows = _csv_rows(d / "clusters.csv")
    clusters = sorted({r["cluster"] for r in rows if r["cluster"] != "0"}, key=int)
    out.append((f"{lim['clusters_min']}-{lim['clusters_max']} clusters", lim["clusters_min"] <= len(clusters) <= lim["clusters_max"]
                or bool(state.decision(st, "cluster_count_ok")), f"{len(clusters)} clusters"))
    names = json.loads((d / "cluster_names.json").read_text(encoding="utf-8")) if (d / "cluster_names.json").exists() else {}
    members = {}
    for r in rows:
        members.setdefault(r["cluster"], set()).add(r["id"])
    unnamed = [c for c in clusters if not (names.get(c) or {}).get("name")]
    out.append(("every cluster has a name", bool(clusters) and not unnamed, f"unnamed: {', '.join(unnamed)}" if unnamed else "ok"))
    norep = [c for c in clusters if not set((names.get(c) or {}).get("representatives") or []) & members.get(c, set())]
    out.append(("every cluster has representative papers (members of that cluster)", bool(clusters) and not norep,
                f"missing: {', '.join(norep)}" if norep else "ok"))
    mains = {(v or {}).get("lineage") for v in names.values() if (v or {}).get("role") == "main" and (v or {}).get("lineage")}
    out.append((f"<= {lim['max_main_lineages']} main lineages", 0 < len(mains) <= lim["max_main_lineages"],
                f"{len(mains)} main lineages"))
    out.append(("lineage_draft.md written", _nonempty(d / "lineage_draft.md", 200), ""))
    out.append(("network.html rendered", (d / "network.html").exists(), ""))
    out.append(("lineage.md final", _nonempty(d / "lineage.md", 200), ""))
    out.append(("lineage confirmed by you", bool(state.decision(st, "lineage_confirmed")), ""))
    return out


def step4(root: Path) -> list[tuple[str, bool, str]]:
    from .verify.verify import DONE, resolutions
    st = state.load(root)
    d = root / "04_library"
    rows = _csv_rows(d / "papers.csv")
    out = [("papers.csv and master.bib", bool(rows) and (d / "master.bib").exists(), f"{len(rows)} papers")]
    unchecked = [r["key"] for r in rows if r.get("status") not in DONE]
    out.append(("every paper went through the four checks", bool(rows) and not unchecked,
                f"unchecked: {len(unchecked)}" if unchecked else "ok"))
    out.append(("retraction status recorded for every paper", bool(rows) and all(r.get("retracted") in ("yes", "no") for r in rows), ""))
    res = resolutions(root)
    open_ = [r["key"] for r in rows if r.get("status") == "needs_ruling" and r["key"] not in res]
    out.append(("no unhandled ❌ (every 'needs_ruling' has a resolution)", not open_,
                f"open: {', '.join(open_)}" if open_ else "ok"))
    retr = [r["key"] for r in rows if r.get("status") == "retracted"]
    out.append(("retractions flagged in audit_report.md", all(k in (d / "audit_report.md").read_text(encoding="utf-8")
                                                               for k in retr) if (d / "audit_report.md").exists() else False,
                f"{len(retr)} retracted"))
    tv = [r for r in rows if r.get("status") == "to_verify"]
    out.append(("'to verify' list shown to you", not tv or bool(state.decision(st, "to_verify_reviewed")),
                f"{len(tv)} to verify" + ("" if not tv or state.decision(st, "to_verify_reviewed") else
                                          ": record `litwf decide <p> to_verify_reviewed ...`")))
    return out


def step5(root: Path) -> list[tuple[str, bool, str]]:
    from .screen.sheet import check_rows
    lim = config.limits()["screen"]
    st = state.load(root)
    d = root / "05_screen"
    rows = _csv_rows(d / "decisions.csv")
    rep = check_rows(rows) if rows else {"rows": 0, "invalid": [], "awaiting_user": [], "counts": {}}
    from .screen.sheet import eligible
    from .verify import library as lib
    want = {r["key"] for r in eligible(lib.read_papers(root), root)}  # library minus dropped / unruled entries
    have = {r["key"] for r in rows}
    out = [("decisions.csv covers the library (same keys)", bool(rows) and have == want,
            f"missing {len(want - have)}, extra {len(have - want)}" if have != want else f"{len(rows)} papers"),
           ("every paper has a tier, a reason and its rules", bool(rows) and not rep["invalid"],
            f"{len(rep['invalid'])} invalid" if rep["invalid"] else "ok"),
           ("every borderline / gap-conflict paper ruled by you", bool(rows) and not rep["awaiting_user"],
            f"waiting: {', '.join(rep['awaiting_user'][:10])}" if rep["awaiting_user"] else "ok")]
    core = rep["counts"].get("core", 0)
    gt = d / "gap_table.md"
    n_gt = len([ln for ln in gt.read_text(encoding="utf-8").splitlines() if re.match(r"^\|\s*\d+\s*\|", ln)]) \
        if gt.exists() else 0
    out.append((f"gap_table.md with {lim['core_min']}-{lim['core_max']} core papers", gt.exists() and
                lim["core_min"] <= n_gt <= lim["core_max"] or (gt.exists() and n_gt == core and core > 0 and
                                                                bool(state.decision(st, "core_count_ok"))),
                f"{n_gt} rows, {core} core"))
    crit = root / "00_protocol" / "criteria.md"
    out.append(("your rulings written back to criteria.md", not any((r.get("user_decision") or "").strip() for r in rows)
                or (crit.exists() and "## Rulings" in crit.read_text(encoding="utf-8")), "00_protocol/criteria.md '## Rulings'"))
    out.append(("revised gap statement", bool(state.decision(st, "gap_revised")), "decision 'gap_revised' (yes / unchanged)"))
    unk = unknown_cited(root, [root / f for f in PROSE_FILES] + [gt])
    out.append(("every identifier in gap.md, the protocol and gap_table.md is in papers.csv or a passed audit", not unk,
                f"unknown (typed by hand?): {', '.join(unk)}" if unk else "ok"))
    return out


def step6(root: Path) -> list[tuple[str, bool, str]]:
    st = state.load(root)
    d = root / "06_zotero"
    plan = _csv_rows(d / "push_plan.csv")
    res = json.loads((d / "push_result.json").read_text(encoding="utf-8")) if (d / "push_result.json").exists() else {}
    from .zotero.zot import fingerprint
    fp = fingerprint(d / "push_plan.csv") if (d / "push_plan.csv").exists() else None
    conf = state.decision(st, "push_plan_confirmed") or ""
    out = [("library index built", (d / "library_index.json").exists(), "06_zotero/library_index.json"),
           ("current push plan confirmed by you (fingerprint)", bool(plan) and bool(fp) and fp in conf,
            f"{len(plan)} items, fingerprint {fp}" + ("" if fp and fp in conf else ": not confirmed"))]
    if "zotero" in {x["source"] for x in st["degraded"]}:
        out.append(("Zotero fallback: RIS exported", (d / "export.ris").exists(), "06_zotero/export.ris"))
        return out
    failed = _csv_rows(d / "push_failed.csv")
    failed_keys = {r["key"] for r in failed}
    if res and isinstance(res.get("read_back"), dict) and isinstance(res.get("pushed"), dict):
        missing = sorted(k for t, ks in res["pushed"].items() for k in ks if k not in set(res["read_back"].get(t, [])))
        n_pushed = sum(len(v) for v in res["pushed"].values())
        ok = res.get("fingerprint") == fp and not missing and n_pushed + len(failed_keys) == len(plan)
        det = (f"pushed {n_pushed}, failed {len(failed_keys)}, plan {len(plan)}, not read back: {missing or 'none'}"
               + ("" if res.get("fingerprint") == fp else "; push_result is from another plan"))
    else:
        ok, det = False, "not pushed yet"
    out.append(("every written item read back in its sub-collection", ok, det))
    out.append(("failed items listed (push_failed.csv + RIS)", (d / "push_failed.csv").exists() and
                (not failed or (d / "push_failed.ris").exists()), f"{len(failed)} failed"))
    return out


def step7(root: Path) -> list[tuple[str, bool, str]]:
    st = state.load(root)
    d = root / "07_reading"
    out = [("Claude outline", _nonempty(d / "outline_claude.md", 200), ""),
           ("Gemini outline", _nonempty(d / "outline_gemini.md", 200) or "gemini" in {x["source"] for x in st["degraded"]}, "")]
    from .reading import plan
    un = plan.unresolved(d / "disagreements.md")
    un_new = plan.unresolved(d / "disagreements_new.md") if (d / "disagreements_new.md").exists() else ([], 0)
    cur = plan.open_disagreements(d) or ([], 0)  # computed fresh from the outlines (review v0.7.1)
    if un is None:
        ok, det = False, "07_reading/disagreements.md missing or has no '## Disagreements' section"
    else:
        res = plan.all_resolutions(d)  # a row of the new file already ruled in disagreements.md counts as ruled
        open_ = list(dict.fromkeys(un[0] + [p for p in (un_new or ([], 0))[0] if p not in res] + cur[0]))
        ok = not open_
        det = (f"{len(open_)} without a Take / 'Resolution:' (current outlines: {cur[1]} disagreements)"
               + (f": {', '.join(open_[:8])}" if open_ else ""))
    out.append(("every outline disagreement resolved", ok, det))
    out.append(("reading_plan.md written", _nonempty(d / "reading_plan.md", 200), ""))
    mp = json.loads((d / "pack_map.json").read_text(encoding="utf-8")) if (d / "pack_map.json").exists() else {}
    rp = d / "reading_plan.md"
    order = rp.read_text(encoding="utf-8").split("## Order", 1)[-1].split("\n## ", 1)[0] if rp.exists() else ""
    in_plan = {m for ln in order.splitlines() if ln.strip().startswith("|") for m in re.findall(r"\bP\d+\b", ln)}
    gone = sorted(set(mp) - in_plan, key=lambda x: int(x[1:]))
    out.append(("reading plan orders every pack paper", bool(mp) and not gone,
                f"not in the Order table: {', '.join(gone[:10])}" if gone else f"{len(mp)} papers"))
    out.append(("notes/ and idea_log.md ready", (d / "notes").is_dir() and (d / "idea_log.md").exists(), ""))
    out.append(("reading plan confirmed by you", bool(state.decision(st, "reading_plan_confirmed")), ""))
    return out


USER_CHECKS_BEFORE_STEP2 = ("anchor check list covers every anchor",
                            "every anchor verified by you against the original text",
                            "anchor check signed off by you", "protocol confirmed by you")


def step2_entry_failures(root: Path) -> list[str]:
    """The user's own checks from step 1 that must be done before step 2 may start (enforced by seed-anchors)."""
    return [f"{n} ({d})" if d else n for n, ok, d in step1(root) if n in USER_CHECKS_BEFORE_STEP2 and not ok]


STEPS = {1: step1, 2: step2, 3: step3, 4: step4, 5: step5, 6: step6, 7: step7}


def main(args) -> int:
    root = state.project_dir(args.project)
    fn = STEPS.get(args.step)
    if fn is None:
        raise SystemExit(f"litwf: no gate for step {args.step}")
    checks = fn(root, args.stage) if getattr(args, "stage", None) else fn(root)
    for name, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    failed = [c for c in checks if not c[1]]
    print(f"\nGate step {args.step}: {'PASSED' if not failed else f'{len(failed)} check(s) failing'}")
    return 0 if not failed else 1
