"""Step 4: four-stage verification of the master table (all by script).

    litwf verify <project> [--oa sidekick|openalex]
    litwf verify <project> --recheck-titles [KEY ...]   re-examine title-mismatch rulings for translated titles

  1 Scholar Sidekick auditBibliography (25 per call, one session): matched / mismatch / ambiguous / not_found,
    retraction, correction, expression of concern
  2 field_check (nature-ref-verifier rules) of the graph-built entry against Crossref / arXiv
  3 open access: Sidekick checkOpenAccess (default) or the OpenAlex best OA location (--oa openalex)
  4 merge into 04_library/audit_report.md, papers.csv (status, retracted) and a corrected master.bib

Merge rules (v0.3 step 4):
  matched, not retracted, no red         -> ok            (yellow -> "check" listed as suggestions)
  matched + red fields                   -> fixed         (Crossref values applied to master.bib; listed)
  mismatch                               -> needs_ruling  (moved out of the main table until you rule), unless the
                                            two titles are language versions of one record (translation.py:
                                            PubMed VernacularTitle, Crossref original-title, OpenAlex language)
                                            and no other critical field differs -> check
  ambiguous                              -> candidate re-checked: same paper -> id_replaced; else needs_ruling
  not_found / error (after the Sidekick retry) -> Crossref title search: found -> ok_via_crossref; else to_verify
  retracted                              -> flagged red (status retracted); correction / concern -> flagged yellow
A paper is never judged fake because of a not_found or an upstream error.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from ..common import fetch, ledger, state
from ..scoping import audit as audit_mod
from ..sources import sidekick
from ..sources.mcp_http import MCPSession, MCPError
from . import field_check as fc
from . import library as lib
from . import translation

DONE = {"ok", "check", "fixed", "id_replaced", "ok_via_crossref", "retracted", "to_verify", "needs_ruling"}


def refs_for_audit(recs: list[dict]) -> list[dict]:
    out = []
    for r in recs:
        # identity only: title + identifier. Year/author go to the field check (a merged preprint keeps its year,
        # which made Sidekick report "mismatch" for correct papers in the smoke test)
        ref = {"title": r["title"]}
        for k in ("doi", "pmid", "arxiv"):
            if r.get(k):
                ref[k] = r[k]
                break
        out.append(ref)
    return out


def apply_fix(entry: dict, rec: dict) -> dict:
    """Replace graph-built author, year, volume, issue and pages with the authoritative record's values.
    The title is never replaced (identity is confirmed separately; registered titles can carry markup or an old
    version's wording)."""
    e = dict(entry)
    if rec.get("authors"):
        e["author"] = " and ".join(f"{a['family']}, {a['given']}".strip(", ") for a in rec["authors"])
    for k_out, k_in in (("year", "year"), ("volume", "volume"), ("number", "issue")):
        if rec.get(k_in):
            e[k_out] = str(rec[k_in])
    if rec.get("pages"):
        e["pages"] = str(rec["pages"]).replace("-", "--")
    return e


def open_access(recs: list[dict], mode: str, raw_dir: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    errors: list[str] = []
    if mode == "sidekick":
        try:
            s = MCPSession("sidekick")
        except (fetch.SourceUnavailable, MCPError) as ex:
            print(f"NOTE Sidekick unavailable for open access ({str(ex)[:60]}): using OpenAlex locations")
            s = None
        if s:
            try:
                for r in recs:
                    if not r.get("doi"):
                        continue
                    try:
                        res = s.call("checkOpenAccess", {"id": r["doi"]})
                    except MCPError as ex:
                        errors.append(str(ex)[:120])
                        continue
                    d = (res[0] or {}).get("result", {}) if res and isinstance(res[0], dict) else {}
                    best = d.get("bestLocation") or {}
                    out[r["key"]] = {"is_oa": d.get("isOa"), "status": d.get("oaStatus"), "url": best.get("pdfUrl") or best.get("url"),
                                     "license": best.get("license"), "version": best.get("version"), "via": "sidekick"}
            finally:
                s.close()
    if errors:
        print(f"NOTE Sidekick checkOpenAccess failed for {len(errors)} papers (first: {errors[0]}); OpenAlex used for them")
    for r in recs:
        if r["key"] not in out and r.get("oa_url"):
            out[r["key"]] = {"is_oa": True, "url": r["oa_url"], "license": None, "via": "openalex"}
    (raw_dir / "open_access.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def decide(row_sk: dict, fcr: dict) -> tuple[str, str]:
    v = row_sk.get("verdict")
    if row_sk.get("retracted"):
        return "retracted", "retracted (Sidekick)"
    if v == "matched" and fcr.get("red"):
        # identity is confirmed by Sidekick: a title difference is a version/format question, not a field error
        titles = [x for x in fcr["red"] if x.startswith("title mismatch")]
        if titles:
            fcr = dict(fcr, red=[x for x in fcr["red"] if x not in titles], yellow=fcr.get("yellow", []) + titles)
            fcr["grade"] = "fix" if fcr["red"] else "check"
    if v == "matched":
        if fcr.get("grade") == "fix":
            return "fixed", "; ".join(fcr.get("red", []))
        if fcr.get("grade") == "check":
            return "check", "; ".join(fcr.get("yellow", []))
        return "ok", ""
    if v == "mismatch":
        rt = (fcr.get("record") or {}).get("title") or row_sk.get("resolved_title") or "?"
        return "needs_ruling", f"Sidekick: the identifier's registered title differs (registered: \"{rt[:90]}\"); " \
                               "for papers from the graph this usually means the sources disagree; check which is right"
    if v == "ambiguous":
        return "ambiguous", "identifier points to another real paper"
    return "not_found", f"Sidekick {v}"


TITLE_DIFFERS = "registered title differs"


def translated(r: dict, registered_title: str, red: list[str], fetchers=None) -> tuple[bool, str]:
    """A title mismatch that is a translation (original-language registered title, English library title) with no
    other critical field difference: identity holds; status 'check' instead of a ruling."""
    if any(not x.startswith("title mismatch") for x in red or []):
        return False, "other critical differences"
    info = translation.gather(r, fetchers)
    return translation.is_translation(r.get("title") or "", registered_title or "", info)


def recheck_titles(root: Path, keys: list[str] | None = None, fetchers=None) -> dict[str, str]:
    """Re-examine 'registered title differs' rulings (or the given keys, still only needs_ruling ones) for translated
    titles without rerunning the whole verification: matching records become 'check' and go back into master.bib."""
    d = root / "04_library"
    recs = json.loads((d / "records.json").read_text(encoding="utf-8"))
    fcres = json.loads((d / "audit_raw" / "field_check.json").read_text(encoding="utf-8")) \
        if (d / "audit_raw" / "field_check.json").exists() else {}
    bib = (d / "master.bib").read_text(encoding="utf-8") if (d / "master.bib").exists() else ""
    out = {}
    for r in recs:
        if keys and r["key"] not in keys:
            continue
        if not keys and not (r.get("status") == "needs_ruling" and TITLE_DIFFERS in (r.get("notes") or "")):
            continue
        if r.get("status") != "needs_ruling":  # review v0.7.1: never overwrite ok / retracted / check by key
            out[r["key"]] = f"unchanged: status is {r.get('status')}, only needs_ruling records are rechecked"
            continue
        f = fcres.get(r["key"], {})
        rt = (f.get("record") or {}).get("title") or (r.get("crossref") or {}).get("title") or ""
        ok, why = translated(r, rt, f.get("red", []), fetchers)
        out[r["key"]] = ("check: " + why) if ok else ("unchanged: " + why)
        if ok:
            r.update(status="check", notes=why)
            if f"{{{r['key']}," not in bib:
                bib = bib.rstrip("\n") + "\n\n" + lib.bib_text([lib.bib_entry(r)])
    if any(v.startswith("check") for v in out.values()):
        (d / "records.json").write_text(json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
        lib.write_papers(root, recs)
        (d / "master.bib").write_text(bib, encoding="utf-8")
        counts: dict[str, int] = {}
        for r in recs:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        write_report(root, recs, counts)
    return out


def run(root: Path, oa_mode: str) -> dict:
    d = root / "04_library"
    raw = d / "audit_raw"
    raw.mkdir(parents=True, exist_ok=True)
    recs = json.loads((d / "records.json").read_text(encoding="utf-8"))
    refs = refs_for_audit(recs)
    sk = audit_mod.run(refs, raw / "sidekick")["rows"]
    entries = {e["key"]: e for e in (lib.bib_entry(r) for r in recs)}
    fcres = {}
    for r in recs:
        try:
            fcres[r["key"]] = fc.check(entries[r["key"]])
        except fetch.SourceUnavailable as ex:
            fcres[r["key"]] = {"grade": "unverifiable", "issues": [f"lookup failed: {str(ex)[:60]}"], "record": None}
    (raw / "field_check.json").write_text(json.dumps(fcres, ensure_ascii=False, indent=1), encoding="utf-8")
    oa = open_access(recs, oa_mode, raw)
    for r, row in zip(recs, sk):
        f = fcres[r["key"]]
        status, note = decide(row, f)
        if status == "needs_ruling" and TITLE_DIFFERS in note:  # trial 2026-12-02: a French paper, English title
            ok, why = translated(r, (f.get("record") or {}).get("title") or row.get("resolved_title") or "",
                                 f.get("red", []))
            if ok:
                status, note = "check", why
        if status == "ambiguous":
            cand = (row.get("candidates") or [{}])[0]
            cid = str(cand.get("id") or "")
            ok = cand.get("title") and fc.sim(cand["title"], r["title"]) >= 0.9
            if ok:
                if cid.lower().startswith("10."):
                    r["doi"] = cid.lower()
                elif cid.isdigit():
                    r["pmid"] = cid
                status, note = "id_replaced", f"identifier replaced by Sidekick candidate {cid}"
            else:
                status, note = "needs_ruling", f"ambiguous; candidate {cid} is not the same title"
        if status == "not_found" and f.get("record") and f["via"] == "crossref-doi" and \
                fc.sim(f["record"].get("title"), r["title"]) >= 0.85:
            status, note = "ok_via_crossref", f"{note}; the DOI resolves in Crossref to this title"
        if status == "not_found":
            try:
                hit = fc.crossref_search(r["title"], lib.surname(r.get("first_author")))
            except fetch.SourceUnavailable:
                hit = None
            if hit:
                hd = (hit.get("DOI") or "").lower() or None
                status, note = "ok_via_crossref", f"{note}; found by Crossref title search ({hd})"
                if hd and hd != r.get("doi"):  # the old DOI did not resolve to this paper: use the one found
                    if r.get("doi"):
                        note += f"; DOI {r['doi']} replaced"
                    r["doi"] = hd
            else:
                status, note = "to_verify", f"{note}; Crossref title search found nothing (not judged fake)"
        if status in ("id_replaced", "ok_via_crossref"):  # identifier changed: rebuild the bib entry from it
            entries[r["key"]] = lib.bib_entry(r)
        if status == "fixed" and f.get("record"):
            entries[r["key"]] = apply_fix(entries[r["key"]], f["record"])
        flags = []
        if row.get("corrected"):
            flags.append("correction")
        if row.get("concern"):
            flags.append("expression of concern")
        if f.get("retracted_hint") and status != "retracted":
            flags.append("Crossref retraction hint")
        r.update(status=status, retracted="yes" if status == "retracted" else "no",
                 notes="; ".join(x for x in [note] + flags if x), oa=oa.get(r["key"]),
                 oa_url=(oa.get(r["key"]) or {}).get("url") or r.get("oa_url"))
    (d / "records.json").write_text(json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    lib.write_papers(root, recs)
    main_entries = [entries[r["key"]] for r in recs if r["status"] not in ("needs_ruling",)]
    (d / "master.bib").write_text(lib.bib_text(main_entries), encoding="utf-8")
    counts: dict[str, int] = {}
    for r in recs:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    write_report(root, recs, counts)
    return counts


def write_report(root: Path, recs: list[dict], counts: dict) -> None:
    sym = {"ok": "✅", "check": "✅ (check)", "fixed": "❌→fixed", "id_replaced": "❌→id replaced",
           "ok_via_crossref": "✅ (Crossref)", "retracted": "🔴 retracted", "to_verify": "❓ to verify",
           "needs_ruling": "❌ needs your ruling"}
    lines = ["# Verification report (step 4)", "",
             "Identity and field checks only (Sidekick audit, field check against Crossref/arXiv, open access). "
             "They do not check what a paper says.", "",
             "| Status | Count |", "|---|---|"] + [f"| {sym.get(k, k)} | {v} |" for k, v in sorted(counts.items())]
    for title, keys in (("Needs your ruling (moved out of master.bib)", ("needs_ruling",)),
                        ("Retracted / flagged", ("retracted",)), ("To verify (not found, not judged fake)", ("to_verify",)),
                        ("Fields corrected from Crossref", ("fixed", "id_replaced")), ("Suggested checks (yellow)", ("check",))):
        rows = [r for r in recs if r["status"] in keys]
        lines += ["", f"## {title}", ""]
        if not rows:
            lines.append("(none)")
        for r in rows:
            ident = r.get("doi") and f"DOI: {r['doi']}" or r.get("arxiv") and f"arXiv: {r['arxiv']}" or \
                r.get("pmid") and f"PMID: {r['pmid']}" or ""
            lines.append(f"- {r['key']}: {r['title'][:100]} ({ident}) - {r['notes']}")
    flagged = [r for r in recs if any(x in (r.get("notes") or "") for x in ("correction", "concern", "retraction hint"))]
    lines += ["", "## Corrections and expressions of concern (yellow flags)", ""]
    lines += [f"- {r['key']}: {r['notes']}" for r in flagged] or ["(none)"]
    n_oa = sum(1 for r in recs if (r.get("oa") or {}).get("is_oa"))
    lines += ["", f"Open access: {n_oa}/{len(recs)} papers have an open copy (04_library/audit_raw/open_access.json)."]
    (root / "04_library" / "audit_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def resolutions(root: Path) -> dict[str, dict]:
    p = root / "04_library" / "resolutions.csv"
    if not p.exists():
        return {}
    with open(p, encoding="utf-8") as f:
        return {r["key"]: r for r in csv.DictReader(f)}


def main(args) -> int:
    root = state.project_dir(args.project)
    if getattr(args, "recheck_titles", None) is not None:
        res = recheck_titles(root, args.recheck_titles or None)
        ledger.log(root, "S4.2 translated-title recheck", [f"{k}: {v}" for k, v in res.items()] or ["nothing to recheck"])
        print(json.dumps(res, ensure_ascii=False))
        return 0
    counts = run(root, args.oa)
    ledger.log(root, "S4.2 verify", [json.dumps(counts)])
    ledger.record_spend(root, "S4.2 verify", fetch.spend())
    print(json.dumps(counts))
    if counts.get("needs_ruling") or counts.get("to_verify"):
        print("Show the user the 'needs your ruling' and 'to verify' lists in 04_library/audit_report.md; record each "
              "ruling in 04_library/resolutions.csv (key,action,reason; action = keep | drop | replace:<identifier>).")
    return 0
