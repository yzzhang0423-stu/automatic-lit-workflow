"""Offline unit tests. Run: PYTHONPATH=scripts python3 -m unittest discover -s tests/unit"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests" / "fixtures"

# isolate user dirs before importing config
_tmp = tempfile.mkdtemp()
os.environ["LITWF_HOME"] = _tmp
os.environ["LITWF_PROJECTS"] = str(Path(_tmp) / "projects")
Path(_tmp, "keys.env").write_text("OPENALEX_API_KEY=secretvalue123456\nEMPTY=\n", encoding="utf-8")

import offline  # noqa: E402,F401  (blocks real HTTP)
from litwf.common import config, fetch, ids, state  # noqa: E402
from litwf import gate  # noqa: E402
from litwf.scoping import audit, metrics  # noqa: E402
from litwf.sources import sidekick  # noqa: E402


class TestIds(unittest.TestCase):
    def test_extract_and_normalise(self):
        self.assertEqual(ids.extract("data: 10.5281/zenodo.15088516: open"), [("doi", "10.5281/zenodo.15088516")])
        t = ("MedSAM (DOI: https://doi.org/10.1038/S41467-024-44824-z), PMID: 38253604, arXiv:2304.12306v2, "
             "PMC10803759; Wakefield 10.1016/S0140-6736(97)11096-0). Also 10.48550/arXiv.2304.02643.")
        got = ids.extract(t)
        self.assertIn(("doi", "10.1038/s41467-024-44824-z"), got)
        self.assertIn(("pmid", "38253604"), got)
        self.assertIn(("arxiv", "2304.12306"), got)
        self.assertIn(("pmcid", "PMC10803759"), got)
        self.assertIn(("doi", "10.1016/s0140-6736(97)11096-0"), got)
        self.assertIn(("arxiv", "2304.02643"), got)

    def test_norm(self):
        self.assertEqual(ids.norm_doi("doi: 10.1/ABC."), "10.1/abc")
        self.assertEqual(ids.norm_arxiv("https://arxiv.org/abs/2304.12306v3"), "2304.12306")
        self.assertEqual(ids.norm_pmid("PMID:123456"), "123456")


class TestConfig(unittest.TestCase):
    def test_keys_and_redact(self):
        self.assertEqual(config.keys()["OPENALEX_API_KEY"], "secretvalue123456")
        self.assertNotIn("EMPTY", config.keys())
        self.assertEqual(config.redact("url?api_key=secretvalue123456&x=1"), "url?api_key=***&x=1")

    def test_sources_and_limits_load(self):
        self.assertIn("openalex", config.sources())
        self.assertEqual(config.limits()["scoping"]["researchers"], 4)


class TestFetch(unittest.TestCase):
    def test_bucket_spacing(self):
        b = fetch._Bucket(20)
        t = time.monotonic()
        for _ in range(5):
            b.wait()
        self.assertGreaterEqual(time.monotonic() - t, 0.19)

    def test_cache_roundtrip_and_key_excludes_secret(self):
        k = fetch._cache_key("GET", "https://x/y", {"a": 1}, None)
        fetch._cache_put(k, '{"ok": 1}')
        self.assertEqual(fetch._cache_get(k, 60), '{"ok": 1}')
        self.assertIsNone(fetch._cache_get(k, -1))

    def test_auth_injection_query(self):
        p, h = {}, {}
        fetch._auth("openalex", p, h)
        self.assertEqual(p["api_key"], "secretvalue123456")

    def test_arxiv_buckets_shared_and_breaker(self):
        self.assertIs(fetch._bucket("arxiv"), fetch._bucket("arxiv_html"))
        self.assertLessEqual(config.sources()["arxiv_html"]["rate"], 1 / 3 + 1e-9)
        fetch._breaker("arxiv_html", 403)
        with self.assertRaises(fetch.SourceUnavailable):
            fetch._breaker("arxiv")
        fetch._tripped.clear()
        with self.assertRaises(fetch.SourceUnavailable):  # a new process still sees the trip during the cooldown
            fetch._breaker("arxiv")
        fetch._tripped.clear()
        st = fetch._breaker_state()
        st["arxiv"] -= config.sources()["arxiv"]["breaker_cooldown_s"] + 1
        fetch._breaker_file().write_text(__import__("json").dumps(st))
        fetch._breaker("arxiv")  # closed again after the cooldown
        fetch._breaker_file().unlink()
        # review v0.7.1: a later success clears the trip; --reset-breaker clears it by hand
        fetch._breaker("arxiv", 403)
        fetch._tripped.clear()
        fetch._breaker("arxiv_html", 200)
        self.assertNotIn("arxiv", fetch._breaker_state())
        fetch._breaker("arxiv")
        fetch._breaker("arxiv", 403)
        from litwf.setup import doctor
        self.assertEqual(doctor.main(type("A", (), {"reset_breaker": True})), 0)
        self.assertEqual(fetch._breaker_state(), {})
        fetch._breaker("arxiv")

    def test_openalex_search_text_from_arxiv_query(self):
        from litwf.sources import scholarly
        q = scholarly.openalex_search_text('all:"optical coherence" AND abs:retina, vessels ANDNOT cat:astro-ph')
        self.assertNotIn(",", q)
        self.assertNotIn(":", q)
        self.assertEqual(q, '"optical coherence" AND retina vessels NOT astro-ph')

    def test_missing_required_credential(self):
        with self.assertRaises(fetch.SourceUnavailable):
            fetch._auth("zotero_web", {}, {})


class TestSidekickParse(unittest.TestCase):
    def test_audit_fixture(self):
        data = json.loads((FIX / "sidekick" / "r_audit.json").read_text())
        rows = [sidekick.summarize_entry(e) for e in data["entries"]]
        self.assertEqual([r["verdict"] for r in rows].count("matched"), 5)
        self.assertEqual(rows[3]["verdict"], "mismatch")
        self.assertTrue(rows[4]["retracted"])
        self.assertFalse(sidekick.passes(rows[4]))
        self.assertTrue(sidekick.passes(rows[0]))
        self.assertTrue(rows[3]["candidates"])

    def test_claims(self):
        c = audit.build_claims([{"title": "T", "doi": "https://doi.org/10.1/X", "pmid": "PMID:1"}])
        self.assertEqual(c, [{"title": "T", "doi": "10.1/x"}])

    def test_title_sim(self):
        self.assertGreater(audit.title_sim("Segment anything in medical images", "Segment Anything in Medical Images."), 0.95)
        self.assertLess(audit.title_sim("Segment anything in medical images", "Flaxseed and hemoglobin"), 0.5)


class TestRefsList(unittest.TestCase):  # trial 2026-12-02: closest-work list for the Gemini prompt
    def test_ref_line_and_list(self):
        import contextlib
        import io
        import types
        from litwf.scoping import resolve
        r = {"title": "VESSEL-OCTA: A Dataset", "doi": "10.1000/example-1", "author": "Doe", "year": 2025}
        self.assertEqual(resolve.ref_line(r), 'Doe 2025, "VESSEL-OCTA: A Dataset", DOI 10.1000/example-1')
        self.assertEqual(resolve.ref_line({"title": "T", "arxiv": "2404.03010", "author": "K", "year": 2024}),
                         'K 2024, "T", arXiv 2404.03010')
        d = Path(tempfile.mkdtemp())
        (d / "refs.json").write_text(json.dumps([r, {"title": "U", "pmid": "11151969", "author": "J", "year": 2000}]))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = resolve.list_main(types.SimpleNamespace(project=str(d), refs=str(d / "refs.json"),
                                                         ids=["PMID:11151969", "10.1000/EXAMPLE-1", "10.9/x"]))
        out = buf.getvalue().splitlines()
        self.assertEqual(rc, 1)
        self.assertEqual(out[0], '- J 2000, "U", PMID 11151969')
        self.assertTrue(out[1].startswith("- Doe 2025"))
        self.assertTrue(out[2].startswith("NOT IN REFS 10.9/x"))


class TestMetrics(unittest.TestCase):
    def test_cagr(self):
        y = time.localtime().tm_year
        self.assertAlmostEqual(metrics.cagr({y - 4: 100, y - 3: 0, y - 2: 0, y - 1: 800, y: 5}), 1.0, places=3)
        self.assertIsNone(metrics.cagr({y - 1: 5}))

    def test_arxiv_fallback_to_openalex(self):  # trial 2026-12-02: arXiv 403 left arxiv_12m empty
        from litwf.common import fetch
        from litwf.sources import scholarly
        calls = []

        def refuse(*a, **k):
            raise fetch.SourceUnavailable("arxiv: HTTP 403")
        orig = (scholarly.arxiv_count, scholarly.openalex_counts_by_year, scholarly.openalex_count, scholarly.pubmed_count)
        try:
            scholarly.arxiv_count = refuse
            scholarly.openalex_counts_by_year = lambda *a, **k: {2025: 1, 2026: 2}
            scholarly.openalex_count = lambda search=None, filter_=None: calls.append(filter_) or 7
            rows = metrics.compute([{"id": "D1", "name": "n", "openalex_search": "retinal octa", "arxiv_query": "octa vessel"}])
        finally:
            scholarly.arxiv_count, scholarly.openalex_counts_by_year, scholarly.openalex_count, scholarly.pubmed_count = orig
        r = rows[0]
        self.assertEqual((r["arxiv_12m"], r["arxiv_12m_source"], r["errors"]), (7, "openalex", []))
        self.assertIn("locations.source.id:S4306400194", calls[0])
        self.assertIn("title_and_abstract.search:octa vessel", calls[0])
        self.assertTrue(any("arXiv unavailable" in w for w in r["warnings"]))


class TestStateAndGate(unittest.TestCase):
    def test_project_and_gate(self):
        root = state.create("Test Project One")
        self.assertTrue((root / "01_scoping" / "research_notes").is_dir())
        st = state.load(root)
        self.assertEqual(st["stage"], "S1.0")
        res = dict((n, ok) for n, ok, _ in gate.step1(root))
        self.assertFalse(res["intake.md written"])
        # fill a minimal passing workspace
        sc, pr = root / "01_scoping", root / "00_protocol"
        (sc / "intake.md").write_text("x" * 60)
        for i in range(4):
            (sc / "research_notes" / f"R{i}.md").write_text("notes")
        (sc / "direction_map.md").write_text("### D1 a\n### D2 b\n### D3 c\n")
        (sc / "direction_metrics.csv").write_text("id\n")
        (sc / "key_facts.json").write_text("[]")
        (sc / "focused_sweep.md").write_text("focused sweep notes " * 5)
        (sc / "gemini").mkdir(exist_ok=True)
        (sc / "gemini" / "audit_gemini.json").write_text(json.dumps({"summary": {"no_identifier": 0}, "rows": []}))
        (sc / "audit_scoping.json").write_text(json.dumps({"summary": {"passed": 3, "total": 3}, "rows": []}))
        (sc / "gemini_review.md").write_text("## Agreements\n- a\n## Disagreements\n- b. Resolution: kept\n## New leads (audited)\n- lead without resolution\n")
        for f in gate.PROTOCOL_FILES:
            (pr / f).write_text("content " * 10 + " 2 GPUs")
        rows = "\n".join(f"| {i} | Paper {i} | DOI: 10.1234/p{i} | A | {'bio' if i == 1 else 'ai'} | R2 | why |"
                         for i in range(1, 6))
        (pr / "anchors.md").write_text("| # | Title | Identifier | Role | Side | Source | Why |\n|---|\n" + rows)
        (pr / "audit_anchors.json").write_text(json.dumps({"rows": [
            {"pass": True, "input": {"doi": f"10.1234/p{i}"}} for i in range(1, 6)]}))
        (pr / "anchor_check.md").write_text(
            "| # | Anchor | Role | Why | Where | By | Verdict | Note |\n|---|\n" + "\n".join(
                f"| {i} | Paper {i}, DOI: 10.1234/p{i} | A | why | Results | R2 | verified | |" for i in range(1, 6)))
        state.decide(root, "direction_selected", "D1")
        state.decide(root, "anchors_verified", "yes")
        state.decide(root, "protocol_confirmed", "yes")
        failing = [(n, d) for n, ok, d in gate.step1(root) if not ok]
        self.assertEqual(failing, [])
        # trial 2026-12-02: a DOI typed by hand into gap.md must exist in the library or a passed audit
        name = "every identifier in the protocol prose is in the library or a passed audit"
        (pr / "gap.md").write_text("Gap. Evidence: Aarts 2014 (DOI: 10.1038/nn.3648); data DOI 10.5281/zenodo.15088516: "
                                   "public; anchor 10.1234/p2.")
        det = {n: (ok, d) for n, ok, d in gate.step1(root)}[name]
        self.assertFalse(det[0])
        self.assertIn("doi:10.1038/nn.3648", det[1])
        self.assertNotIn("zenodo", det[1])  # dataset DOIs are not papers
        with open(root / "04_library" / "papers.csv", "w", newline="") as f:
            f.write("key,doi,arxiv,pmid,pmcid,status\naarts2014solution,10.1038/nn.3648,,,,ok\n")
        self.assertTrue({n: ok for n, ok, _ in gate.step1(root)}[name])
        self.assertEqual(gate.unknown_cited(root, [pr / "gap.md"]), [])
        # review v0.7.1: a wrong identifier of a passed claim (points_elsewhere) is not known
        (root / "02_seeds" / "audit_claims.json").write_text(json.dumps({"rows": [
            {"pass": True, "input": {"doi": "10.1/ok", "pmid": "28760670"},
             "id_checks": {"doi": {"value": "10.1/ok", "status": "consistent"},
                           "pmid": {"value": "28760670", "status": "points_elsewhere"}}}]}))
        kk = gate.known_keys(root)
        self.assertIn("doi:10.1/ok", kk)
        self.assertNotIn("pmid:28760670", kk)
        (pr / "gap.md").write_text("content " * 10 + "\nDropped (failed audit): 10.9999/bad\n")
        self.assertTrue({n: ok for n, ok, _ in gate.step1(root)}[name])  # dropped lines are not citations
        # one anchor failing the audit must fail the gate
        (pr / "audit_anchors.json").write_text(json.dumps({"rows": [
            {"pass": i != 3, "input": {"doi": f"10.1234/p{i}"}} for i in range(1, 6)]}))
        res = dict((n, ok) for n, ok, _ in gate.step1(root))
        self.assertFalse(res["every anchor passed the citation audit"])


class TestCommitGate(unittest.TestCase):
    def test_commit_refuses_failing_gate_without_wip(self):
        """Trial 2026-12-02: 'S7: reading plan' was committed before the step-7 gate passed."""
        import subprocess
        from litwf.scoping import project
        root = state.create("commit gate test")
        log = lambda: subprocess.run(["git", "log", "--format=%s"], cwd=root, capture_output=True,  # noqa: E731
                                     text=True).stdout
        args = type("A", (), {"project": str(root), "message": "S1.4: direction selected", "wip": False})
        (root / "01_scoping" / "intake.md").write_text("x" * 60)
        self.assertEqual(project.commit(args), 1)
        self.assertNotIn("S1.4", log())
        args.wip = True
        self.assertEqual(project.commit(args), 0)
        self.assertIn("S1.4: direction selected [gate failing]", log())
        scope, failing = project.gate_failures(root)
        self.assertEqual(scope, "step 1")
        self.assertTrue(failing)
        state.set_stage(root, "S2.3", 2)  # step 2 is checked only up to the current stage
        self.assertEqual(project.gate_failures(root)[0], "step 2 up to S3")


class TestProjectResolve(unittest.TestCase):
    def test_dot_inside_project_and_missing(self):
        root = state.create("resolve test")
        old = os.getcwd()
        try:
            os.chdir(root)
            self.assertEqual(state.project_dir("."), root.resolve())
            self.assertEqual(state.load(state.project_dir("."))["project"], root.name)
            sub = root / "03_network"
            sub.mkdir(exist_ok=True)
            os.chdir(sub)  # "." from a project subfolder finds the project
            self.assertEqual(state.project_dir("."), root.resolve())
            other = state.create("resolve other")  # a bare name never resolves to the cwd project
            self.assertEqual(state.project_dir(other.name), other)
        finally:
            os.chdir(old)
        self.assertEqual(state.project_dir(root.name), root)
        with self.assertRaises(SystemExit):
            state.load(Path(_tmp) / "nope")


class TestSkillText(unittest.TestCase):
    def test_no_dollar_digit(self):
        """Claude Code replaces $0, $1, ... in SKILL.md with skill arguments."""
        import re
        for f in (ROOT / "skills").glob("*/SKILL.md"):
            self.assertIsNone(re.search(r"\$\d", f.read_text(encoding="utf-8")), str(f))

    def test_seed_grammar_wording(self):
        """Trial 2026-12-02: role C was written as ':bio' only although a dataset paper was the natural C, and the
        B rule 'train + inference' did not fit analysis tools without a training stage."""
        seeds = (ROOT / "skills" / "lit-seeds" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("[C:<node>:<bio|ai>]", seeds)
        self.assertIn("dataset or resource paper", seeds)
        self.assertIn("code: inference/analysis", seeds)
        self.assertNotIn("(B needs `code: train + inference`)", seeds)
        for t in ("skills/lit-seeds/templates/g1_prompt.md", "skills/lit-scoping/templates/protocol/anchors.md"):
            self.assertIn("inference/analysis", (ROOT / t).read_text(encoding="utf-8"), t)


if __name__ == "__main__":
    unittest.main()


class TestTrialFixes(unittest.TestCase):
    """Fixes from the P2 trial (docs/trial-p2-2026-12-01.md items 5-16)."""

    def test_claim_consistency(self):
        rec = {"title": "Segment anything in medical images", "author": "Ma", "year": 2024}
        good = {"claimed_title": "Segment Anything in Medical Images", "claimed_author": "Jun Ma", "claimed_year": "2024"}
        bad = {"claimed_title": "Deep learning delineation of nasopharyngeal carcinoma GTV on MRI",
               "claimed_author": "Luo", "claimed_year": "2023"}
        self.assertTrue(audit.consistency(good, rec)["consistent"])
        self.assertFalse(audit.consistency(bad, rec)["consistent"])
        self.assertTrue(audit._surname_match("Ma et al.", "Ma"))
        self.assertFalse(audit._surname_match("Luo", "Ma"))

    def test_gemini_claims_parser(self):
        md = Path(_tmp) / "answer.md"
        md.write_text("Text\n\n## References\n\n| # | Full title | First author | Year | DOI | PMID | arXiv |\n"
                      "|---|---|---|---|---|---|---|\n"
                      "| 1 | Segment anything in medical images | Ma | 2024 | `10.1038/s41467-024-44824-z` | 38253604 | |\n"
                      "| 2 | CuVA: something | Smith | 2026 | | | |\n", encoding="utf-8")
        out = Path(_tmp) / "claims.json"
        audit.gemini_claims(type("A", (), {"answer": str(md), "out": str(out), "source": "gemini"})())
        claims = json.loads(out.read_text())
        self.assertEqual(len(claims), 2)
        self.assertEqual(claims[0]["doi"], "10.1038/s41467-024-44824-z")
        self.assertEqual(claims[0]["pmid"], "38253604")
        self.assertNotIn("doi", claims[1])

    def test_context_overlap(self):
        from litwf.scoping import resolve
        self.assertGreater(resolve.context_overlap("Segment anything in medical images",
                                                   "- MedSAM: segment anything in medical images (DOI ...)"), 0.6)
        self.assertLess(resolve.context_overlap("Flaxseed supplementation reduces hemoglobin",
                                                "- NPC GTV delineation on MRI, PMID 36640581"), 0.25)

    def test_peek_xlsx(self):
        import zipfile
        from litwf import peek
        p = Path(_tmp) / "meta.xlsx"
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("xl/sharedStrings.xml", f'<sst {ns}><si><t>ID</t></si><si><t>CEAP</t></si>'
                                               f'<si><t>C2</t></si><si><t>C3</t></si></sst>')
            z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData>'
                       '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                       '<row r="2"><c r="A2"><v>1</v></c><c r="B2" t="s"><v>2</v></c></row>'
                       '<row r="3"><c r="A3"><v>2</v></c><c r="B3" t="s"><v>2</v></c></row>'
                       '<row r="4"><c r="A4"><v>3</v></c><c r="B4" t="s"><v>3</v></c></row>'
                       '</sheetData></worksheet>')
        s = peek.summarize(peek.read_any(p))
        self.assertEqual(s["rows"], 3)
        self.assertEqual(s["columns"][1]["top"][0], ("C2", 2))

    def test_gate_blocks_cited_failed_identifier(self):
        root = state.create("Gate Fail Cited")
        sc = root / "01_scoping"
        (sc / "audit_scoping.json").write_text(json.dumps({"summary": {"passed": 0, "total": 1}, "rows": [
            {"pass": False, "verdict": "mismatch", "input": {"doi": "10.1234/bad"}}]}))
        (sc / "direction_map.md").write_text("### D1 x\n- Representative: Foo 2024, DOI: 10.1234/bad\n")
        res = {n: ok for n, ok, _ in gate.step1(root)}
        self.assertFalse(res["no failed or wrong identifier is cited"])
        (sc / "direction_map.md").write_text("### D1 x\n- Dropped (failed audit): DOI: 10.1234/bad\n")
        res = {n: ok for n, ok, _ in gate.step1(root)}
        self.assertTrue(res["no failed or wrong identifier is cited"])
        self.assertFalse(res["key facts checked"])

    def test_tokens(self):
        root = state.create("Token Project")
        state.add_tokens(root, "S1.2 R1 sonnet", 1000)
        state.add_tokens(root, "S1.2 R1 sonnet", 500)
        self.assertEqual(state.load(root)["tokens"]["S1.2 R1 sonnet"], 1500)

    def test_arxiv_query_and_source_config(self):
        from litwf.sources import scholarly
        self.assertEqual(scholarly._arxiv_query("retinal OCTA segmentation"), "all:retinal AND all:OCTA AND all:segmentation")
        self.assertLessEqual(config.sources()["s2"]["rate"], 0.5)


class TestAnchorCheck(unittest.TestCase):
    def test_every_anchor_needs_user_verification(self):
        root = state.create("Anchor Check")
        pr = root / "00_protocol"
        rows = "\n".join(f"| {i} | Paper {i} | DOI: 10.1234/q{i} | B | ai | R2 | why |" for i in range(1, 6))
        (pr / "anchors.md").write_text("| # | Title | Identifier | Role | Side | Source | Why |\n|---|\n" + rows)
        (pr / "anchor_check.md").write_text(
            "| # | Anchor | Role | Why | Where | By | Verdict | Note |\n|---|\n"
            "| 1 | Author Year, DOI: … | B | template | x | y | | |\n"
            + "\n".join(f"| {i} | P{i}, DOI: 10.1234/q{i} | B | why | T2 | R2 | {'verified' if i < 4 else ''} | |"
                         for i in range(1, 5)))
        res = {n: (ok, d) for n, ok, d in gate.step1(root)}
        self.assertFalse(res["anchor check list covers every anchor"][0])
        self.assertIn("5", res["anchor check list covers every anchor"][1])
        self.assertFalse(res["every anchor verified by you against the original text"][0])
        self.assertFalse(res["anchor check signed off by you"][0])
