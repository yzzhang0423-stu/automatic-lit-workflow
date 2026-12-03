"""Offline tests for step 2 (lit-seeds). No network: providers are replaced by a small fake citation world."""
import csv
import json
import os
import tempfile
import unittest
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ.setdefault("LITWF_HOME", _tmp)
os.environ.setdefault("LITWF_PROJECTS", str(Path(_tmp) / "projects"))
Path(os.environ["LITWF_HOME"]).mkdir(parents=True, exist_ok=True)
kf = Path(os.environ["LITWF_HOME"], "keys.env")
if not kf.exists():
    kf.write_text("OPENALEX_API_KEY=secretvalue123456\n", encoding="utf-8")

import offline  # noqa: E402,F401  (blocks real HTTP)
from litwf.common import config, state, venues  # noqa: E402
from litwf import gate  # noqa: E402
from litwf.seeds import decide, graphdb, hard_checks, precedent, providers, reading, snowball, tracks  # noqa: E402
from litwf.seeds.graphdb import Graph  # noqa: E402


def oa(wid, title, year, refs=(), cited=10, doi=None, pmid=None, typ="article", author="Ann Smith", venue="X"):
    return {"ids": {"openalex": wid, "doi": doi, "pmid": pmid}, "title": title, "year": year, "type": typ,
            "venue": venue, "cited_by": cited, "first_author": author, "authors": [author], "refs": list(refs)}


class TestGraphDB(unittest.TestCase):
    def setUp(self):
        self.g = Graph(Path(tempfile.mkdtemp()) / "g.db")

    def test_merge_by_id_and_title_versions(self):
        a = self.g.upsert({"ids": {"arxiv": "2404.03010"}, "title": "Skeleton Recall Loss for Thin Tubular Structures",
                           "year": 2024, "first_author": "Yannick Kirchhoff"})
        b = self.g.upsert({"ids": {"doi": "10.1007/978-3-031-72111-3_21", "openalex": "W1"},
                           "title": "Skeleton recall loss for thin tubular structures!", "year": 2025,
                           "first_author": "Kirchhoff, Yannick"})
        self.assertEqual(a, b)  # title + surname + year +-1 merges arXiv and proceedings versions
        n = self.g.node(a)
        self.assertEqual((n["arxiv"], n["doi"], n["openalex"]), ("2404.03010", "10.1007/978-3-031-72111-3_21", "W1"))
        self.assertEqual(self.g.n_nodes(), 1)

    def test_long_title_merges_without_author(self):
        a = self.g.upsert({"ids": {"openalex": "W1"}, "title": "U-Net: Convolutional Networks for Biomedical Image Segmentation",
                           "year": 2015, "first_author": "Olaf Ronneberger"})
        b = self.g.upsert({"ids": {"openalex": "W2"}, "title": "U-Net: Convolutional Networks for Biomedical Image Segmentation",
                           "year": 2015})
        self.assertEqual(a, b)
        c = self.g.upsert({"ids": {"openalex": "W3"}, "title": "Short title here", "year": 2015})
        d = self.g.upsert({"ids": {"openalex": "W4"}, "title": "Short title here", "year": 2015, "first_author": "X Y"})
        self.assertNotEqual(c, d)  # short titles need the author

    def test_arxiv_doi_moves_to_arxiv(self):
        nid = self.g.upsert({"ids": {"doi": "https://doi.org/10.48550/arXiv.2304.12306"}, "title": "Segment anything in medical images"})
        self.assertEqual(self.g.node(nid)["arxiv"], "2304.12306")
        self.assertIsNone(self.g.node(nid)["doi"])

    def test_bridge_merges_two_nodes_and_edges(self):
        x = self.g.upsert({"ids": {"openalex": "W10"}}, stub=True)
        y = self.g.upsert({"ids": {"pmid": "123"}}, stub=True)
        c = self.g.upsert({"ids": {"openalex": "W99"}, "title": "Citing paper with a long title"})
        self.g.edge(c, x, "openalex")
        self.g.edge(c, y, "icite")
        z = self.g.upsert({"ids": {"openalex": "W10", "pmid": "123"}, "title": "The bridged paper title here"})
        self.assertEqual(z, x)
        self.assertIsNone(self.g.node(y))
        self.assertEqual(self.g.edge_sources()[(c, x)], {"openalex", "icite"})

    def test_stub_not_counted(self):
        self.g.upsert({"ids": {"openalex": "W5"}})
        self.assertEqual(self.g.n_nodes(), 0)


class TestSnowballAddAfterCap(unittest.TestCase):  # review item 7
    def test_known_node_keeps_refs_after_cap(self):
        g = Graph(Path(tempfile.mkdtemp()) / "g.db")
        g.upsert({"ids": {"openalex": "W1"}, "title": "A known paper with a long enough title"}, stub=False)
        sb = snowball.Snowball(g, dict(config.limits()["seeds"], max_nodes=1), Path(tempfile.mkdtemp()))
        rec = {"ids": {"openalex": "https://openalex.org/W1", "doi": "https://doi.org/10.1000/K"},
               "title": "A known paper with a long enough title", "refs": ["W7", "W8"]}
        nid = sb.add(rec, 1, "openalex")
        self.assertEqual(nid, "W1")
        self.assertEqual(g.node(nid)["stub"], 0)
        self.assertEqual(g.node(nid)["refs_known"], 1)
        self.assertEqual(len(g.refs()[nid]), 2)
        new = sb.add({"ids": {"openalex": "W9"}, "title": "A new paper beyond the node cap here", "refs": ["W7"]}, 1, "openalex")
        self.assertEqual(g.node(new)["stub"], 1)  # cap reached: new paper is only a stub, refs not claimed
        self.assertEqual(g.node(new)["refs_known"], 0)


class TestProviders(unittest.TestCase):
    def test_from_openalex(self):
        w = {"id": "https://openalex.org/W7", "doi": "https://doi.org/10.48550/arXiv.2411.03228", "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/42"},
             "display_name": "Topograph", "publication_year": 2025, "type": "preprint", "cited_by_count": 19,
             "authorships": [{"author": {"display_name": "Laurin Lux"}}], "primary_location": {"source": {"display_name": "arXiv"}},
             "referenced_works": ["https://openalex.org/W1", "https://openalex.org/W2"]}
        r = providers.from_openalex(w)
        self.assertEqual(r["ids"]["arxiv"], "2411.03228")
        self.assertEqual(r["refs"], ["W1", "W2"])
        self.assertEqual(graphdb.rec_ids(r), {"openalex": "W7", "pmid": "42", "arxiv": "2411.03228"})

    def test_bio_share_and_future_year(self):  # open issues 4 and 6
        topics = [{"score": 0.7, "domain": {"display_name": "Physical Sciences"}},
                  {"score": 0.25, "domain": {"display_name": "Health Sciences"}},
                  {"score": 0.05, "domain": {"display_name": "Life Sciences"}}]
        self.assertEqual(providers.bio_share(topics), 0.3)
        self.assertIsNone(providers.bio_share([]))
        from litwf.common.ids import plausible_year
        self.assertEqual(plausible_year(2027, "2026-11-03", 2026), (2026, False))
        self.assertEqual(plausible_year(2027, "2027-01-01", 2026), (2027, True))
        self.assertEqual(plausible_year(2025, None, 2026), (2025, False))
        self.assertEqual(plausible_year(None, None, 2026), (None, False))
        import datetime as dt
        nxt = dt.date.today().year + 1
        w = {"id": "https://openalex.org/W8", "display_name": "A paper out this year", "publication_year": nxt,
             "publication_date": f"{nxt - 1}-10-01", "topics": topics}
        r = providers.from_openalex(w)
        self.assertEqual((r["year"], r["bio_share"]), (nxt - 1, 0.3))
        # a future year stored first yields to a plausible year from another source
        g = Graph(Path(tempfile.mkdtemp()) / "g.db")
        k = g.upsert({"ids": {"openalex": "W9"}, "title": "Future dated paper title here", "year": nxt}, stub=False)
        self.assertEqual(g.future_years(), [(k, nxt)])
        g.upsert({"ids": {"openalex": "W9", "pmid": "9"}, "title": "Future dated paper title here", "year": nxt - 1})
        self.assertEqual((g.node(k)["year"], g.future_years()), (nxt - 1, []))
        g.upsert({"ids": {"openalex": "W9"}, "year": nxt - 3})
        self.assertEqual(g.node(k)["year"], nxt - 1)  # a plausible stored year is never overwritten

    def test_from_s2_and_icite(self):
        s = providers.from_s2({"paperId": "a" * 40, "externalIds": {"DOI": "10.1/X", "PubMedCentral": "123"},
                               "title": "T", "year": 2020, "publicationTypes": ["Review"], "authors": [{"name": "B C"}]})
        self.assertEqual((s["type"], s["ids"]["pmcid"]), ("review", "PMC123"))
        i = providers.from_icite({"pmid": 5, "title": "Title.", "authors": "Smith J, Doe A", "relative_citation_ratio": 2.5,
                                  "references": [1, 2], "cited_by": [3], "is_research_article": False})
        self.assertEqual((i["title"], i["first_author"], i["rcr"], i["type"]), ("Title", "Smith J", 2.5, "review"))
        self.assertEqual(i["refs"], ["1", "2"])


class TestTracks(unittest.TestCase):
    def test_percentiles(self):
        p = tracks.percentiles({"a": 1, "b": 2, "c": 2, "d": 3})
        self.assertEqual(p["a"], 0.0)
        z = tracks.percentiles({"z1": 0, "z2": 0, "z3": 0, "z4": 0, "x": 5})  # review item 14
        self.assertEqual((z["z1"], z["z4"], z["x"]), (0.0, 0.0, 1.0))
        self.assertEqual(p["b"], p["c"])
        self.assertEqual(p["d"], 1.0)

    def test_coupling_weights_rare_refs(self):
        cites = {"rare": 1, "hub": 100000}
        self.assertGreater(tracks.coupling({"rare", "x"}, {"rare", "y"}, cites),
                           tracks.coupling({"hub", "x"}, {"hub", "y"}, cites))

    def test_score_tracks(self):
        g = Graph(Path(tempfile.mkdtemp()) / "g.db")
        a = g.upsert(oa("W1", "Anchor paper about retinal OCTA vessels", 2024, cited=30, pmid="11"), stub=False, anchor=True)
        refs = [g.upsert({"ids": {"openalex": f"W{n}"}}, stub=True) for n in (100, 101, 102)]
        for r in refs:
            g.edge(a, r, "openalex")
        cand = g.upsert(oa("W2", "Neighbour paper sharing references", 2025, cited=3), stub=False)
        for r in refs[:2]:
            g.edge(cand, r, "openalex")
        base = g.upsert(oa("W3", "Strong baseline often cited together", 2021, cited=40), stub=False)
        rev = g.upsert(oa("W4", "A broad review of vessel segmentation", 2022, cited=50, typ="review"), stub=False)
        clin = g.upsert(dict(oa("W5", "Clinical classification standard paper", 2020, cited=500, pmid="55"), rcr=40.0), stub=False)
        g.edge(a, clin, "openalex")
        for i in range(4):
            c = g.upsert(oa(f"W2{i}", f"Citer number {i} of the anchor paper", 2025), stub=False)
            for t in (a, base, rev):
                g.edge(c, t, "openalex")
        lim = dict(config.limits()["seeds"])
        res = tracks.score(g, lim, this_year=2026)
        self.assertIn(cand, res["A"])
        self.assertIn(base, res["B"])
        self.assertNotIn(rev, res["B"])
        self.assertIn(rev, res["reviews"])
        self.assertIn(clin, res["C"])
        self.assertNotIn(cand, res["C"])  # no PMID

    def test_c_track_bio_filter(self):  # open issue 4: generic high-RCR AI papers stay out of C
        g = Graph(Path(tempfile.mkdtemp()) / "g.db")
        a = g.upsert(oa("W1", "Anchor paper about retinal OCTA vessels", 2024, cited=30, pmid="11"), stub=False, anchor=True)
        clin = g.upsert(dict(oa("W5", "Clinical classification standard paper", 2020, cited=500, pmid="55"), rcr=40.0,
                             bio_share=0.9), stub=False)
        ai = g.upsert(dict(oa("W6", "Generic semantic segmentation network", 2018, cited=9000, pmid="66"), rcr=175.0,
                           bio_share=0.0), stub=False)
        unk = g.upsert(dict(oa("W7", "Paper whose topics are unknown here", 2019, cited=10, pmid="77"), rcr=2.0), stub=False)
        for t in (clin, ai, unk):
            g.edge(a, t, "openalex")
        lim = dict(config.limits()["seeds"])
        res = tracks.score(g, lim, this_year=2026)
        self.assertIn(clin, res["C"])
        self.assertIn(unk, res["C"])  # unknown share passes
        self.assertNotIn(ai, res["C"])
        self.assertEqual(res["c_not_bio"], [ai])
        self.assertEqual(res["signals"][ai]["bio_share"], 0.0)
        lim["c_bio_filter"] = False
        self.assertIn(ai, tracks.score(g, lim, this_year=2026)["C"])


class FakeWorld:
    """Anchors W1 (bio, PMID 11) and W2; a few citers and references."""

    def __init__(self):
        self.works = {
            "W1": oa("W1", "Anchor one about retinal OCTA in diabetic retinopathy", 2024, ["W10", "W11", "W12"], 5, "10.1000/a1", "11"),
            "W2": oa("W2", "Anchor two dataset for glaucoma OCTA", 2025, ["W10", "W11", "W13"], 6, "10.1000/a2"),
            "W10": oa("W10", "Shared reference on vessel segmentation", 2019, ["W90"], 800, "10.1000/r10", "100"),
            "W11": oa("W11", "Shared reference on skeletonization methods", 2020, ["W90"], 50, "10.1000/r11"),
            "W12": oa("W12", "Clinical classification of diabetic retinopathy", 2020, [], 500, "10.1000/r12", "112"),
            "W13": oa("W13", "Topology-aware loss for thin structures", 2021, ["W90"], 120, "10.1000/r13"),
        }
        for i in range(5):
            self.works[f"W3{i}"] = oa(f"W3{i}", f"Recent citer number {i} on OCTA vessel topology", 2025,
                                      ["W1", "W2", "W10", "W11", "W13"], i)

    def available(self, s):
        return s in ("openalex", "icite")

    def oa_resolve(self, kind, value):
        return next((dict(w) for w in self.works.values() if w["ids"].get(kind) == value), None)

    def oa_batch(self, wids):
        return [dict(self.works[w]) for w in wids if w in self.works]

    def oa_citers(self, wid, cited_by, lim, since=None):
        return [dict(w) for w in self.works.values() if wid in w["refs"]]

    def icite(self, pmids):
        out = []
        for p in pmids:
            w = next((w for w in self.works.values() if w["ids"].get("pmid") == str(p)), None)
            if w:
                out.append({"ids": {"pmid": str(p), "doi": w["ids"]["doi"]}, "title": w["title"], "year": w["year"],
                            "rcr": 3.0 if p == "112" else 1.0, "refs": [], "citers": []})
        return out


class TestSnowballOffline(unittest.TestCase):
    def test_end_to_end_s0_s2_and_gate(self):
        fw = FakeWorld()
        saved = {k: getattr(providers, k) for k in ("available", "oa_resolve", "oa_batch", "oa_citers", "icite")}
        for k in saved:
            setattr(providers, k, getattr(fw, k))
        from litwf.sources import scholarly
        saved_pm = scholarly.pubmed_search
        scholarly.pubmed_search = lambda term, retmax=20, sort="relevance": []  # DOI -> PMID lookup for S0
        try:
            root = state.create("seeds offline test")
            (root / "00_protocol" / "anchors.md").write_text(
                "| # | Title | Identifier | Role | Side | Source | Why |\n|---|---|---|---|---|---|---|\n"
                "| 1 | Anchor one | DOI: 10.1000/a1 | A | bio | x | y |\n| 2 | Anchor two | DOI: 10.1000/a2 | C | ai | x | y |\n"
                "| 3 | Missing | DOI: 10.1000/zz | B | ai | x | y |\n", encoding="utf-8")
            args = type("A", (), {"project": str(root), "add": None, "side": None, "role": None, "why": None})
            with self.assertRaises(SystemExit):  # step 2 is locked until the user verified the anchors
                snowball.seed_anchors(args)
            (root / "00_protocol" / "anchor_check.md").write_text(
                "| # | Anchor | Role | Why | Where | By | Verdict | Note |\n|---|\n"
                "| 1 | DOI: 10.1000/a1 | A | y | T1 | x | verified | |\n| 2 | DOI: 10.1000/a2 | C | y | T1 | x | verified | |\n"
                "| 3 | DOI: 10.1000/zz | B | y | T1 | x | verified | |\n", encoding="utf-8")
            state.decide(root, "anchors_verified", "yes")
            state.decide(root, "protocol_confirmed", "yes")
            snowball.seed_anchors(args)
            anchors = json.loads((root / "02_seeds" / "anchors.json").read_text())
            self.assertEqual(len(anchors), 2)
            self.assertIn("Unresolved", (root / "02_seeds" / "anchors.md").read_text())
            lim = dict(config.limits()["seeds"], max_nodes=50, track_top_n=10)
            stats = snowball.run(root, root / "02_seeds" / "cache" / "graph.db", lim, 1, "test", out_dir=root / "02_seeds")
            self.assertGreaterEqual(stats["nodes"], 9)
            ra = tracks.read_ranks(root / "02_seeds", "A")
            self.assertTrue(ra)
            self.assertTrue(any("citer" in r["title"].lower() for r in ra))
            rc = tracks.read_ranks(root / "02_seeds", "C")
            self.assertTrue(any(r["identifier"] == "DOI: 10.1000/r12" for r in rc))
            checks = gate.step2(root, "S2")
            names = {n: ok for n, ok, _ in checks}
            self.assertFalse(names[">= 3 resolved anchors"])  # only 2 resolved
            self.assertTrue(names["three rank tables"])
            # S3 batches + merge + spot-check
            g = Graph(root / "02_seeds" / "cache" / "graph.db")
            for k in [c["id"] for c in reading.candidates(root)]:
                g.mark(k, abstract="An abstract about OCTA vessels.")
            g.close()
            reading.screen_batches(type("A", (), {"project": str(root)}))
            for f in (root / "02_seeds" / "batches").glob("screen_*.json"):
                papers = json.loads(f.read_text())["papers"]
                f.with_suffix(".jsonl").write_text("\n".join(json.dumps({"id": p["id"], "score": 3, "reason": "on topic"})
                                                             for p in papers), encoding="utf-8")
            rep = reading.merge_screen(root)
            self.assertEqual(rep["missing"], [])
            self.assertEqual(rep["screened"], rep["expected"])
            sp = root / "02_seeds" / "spotcheck.csv"
            rows = list(csv.DictReader(sp.read_text().splitlines()))
            with open(sp, "w", newline="") as fo:
                w = csv.DictWriter(fo, fieldnames=list(rows[0]))
                w.writeheader()
                for r in rows:
                    r["coordinator_score"] = "3"
                    w.writerow(r)
            self.assertEqual(reading.agreement(root)["disagreement"], 0.0)
            names = {n: ok for n, ok, _ in gate.step2(root, "S3")}
            self.assertTrue(names["every candidate screened (screen.jsonl)"])
            self.assertTrue(names["spot-check filled, disagreement <= 20%"])
        finally:
            for k, v in saved.items():
                setattr(providers, k, v)
            scholarly.pubmed_search = saved_pm


class TestReadingMerge(unittest.TestCase):
    def test_extract_drops_unquoted_and_flags_missing_quotes(self):
        root = state.create("extract merge test")
        b = root / "02_seeds" / "batches"
        b.mkdir(parents=True)
        (b / "extract_001.json").write_text(json.dumps({"fields": ["task", "method", "dataset"],
                                                     "papers": [{"id": "W1", "abstract": "We segment vessels in OCTA with a U-Net."}]}))
        (b / "extract_001.jsonl").write_text(json.dumps({"id": "W1", "fields": {
            "task": {"value": "vessel segmentation", "quote": "We segment vessels in OCTA"},
            "method": {"value": "U-Net", "quote": ""},
            "dataset": {"value": "X", "quote": "a sentence that is not in the abstract"}}}))
        rep = reading.merge_extract(root)
        self.assertEqual(rep["values_dropped_no_quote"], 1)
        self.assertEqual(rep["quotes_not_found_in_source"], 1)
        row = json.loads((root / "02_seeds" / "extract.jsonl").read_text())
        self.assertEqual(row["fields"]["method"]["value"], "")
        self.assertEqual(row["fields"]["task"]["status"], "ok")

    def test_protocol_fields_are_extracted_and_merged(self):
        # trial 2026-12-02: fields.md rows such as "statistics" were never asked for (fixed 9 fields only)
        proto = ("# Extraction fields\n\n| Field | Definition |\n|---|---|\n| method | core idea |\n"
                 "| vessel metrics | names |\n| statistics | test or model; repeated measures handled? |\n"
                 "| metrics | values |\n| main result | one line |\n| code public | URL |\n| data public | URL |\n")
        self.assertEqual(reading.protocol_fields(proto), ["vessel_metrics", "statistics"])
        root = state.create("extract protocol fields test")
        b = root / "02_seeds" / "batches"
        b.mkdir(parents=True)
        (b / "extract_001.json").write_text(json.dumps({
            "fields": reading.FIELDS + ["statistics"],
            "papers": [{"id": "W1", "abstract": "Groups were compared with two-sample t-tests."}]}))
        (b / "extract_001.jsonl").write_text(json.dumps({"id": "W1", "fields": {
            "statistics": {"value": "two-sample t-test", "quote": "compared with two-sample t-tests"}}}))
        rep = reading.merge_extract(root)
        # the row lacks the fixed keys: an agent that ignored the batch's field list -> rejected, batch named
        self.assertEqual(rep["extracted"], 0)
        self.assertIn("code_link", rep["incomplete"]["extract_001.jsonl"])
        full = {k: {"value": "", "quote": ""} for k in reading.FIELDS}
        full["statistics"] = {"value": "two-sample t-test", "quote": "compared with two-sample t-tests"}
        (b / "extract_001.jsonl").write_text(json.dumps({"id": "W1", "fields": full}))
        rep = reading.merge_extract(root)
        self.assertEqual(rep["incomplete"], {})
        row = json.loads((root / "02_seeds" / "extract.jsonl").read_text())
        self.assertEqual(row["fields"]["statistics"]["status"], "ok")
        self.assertIn("code_link", row["fields"])

    def test_value_support_check(self):
        # trial 2026-12-02: values carried numbers from elsewhere in the full text (W2945681174 metric)
        from litwf.seeds import support
        q = "the average distance between the centroids of the lesion areas calculated by the automatic"
        ok, why = support.check("metric", "Mean centroid distance: 0.59 +/- 0.42 mm", q)
        self.assertFalse(ok)
        self.assertIn("0.59", why)
        ok, _ = support.check("dataset", "Five public datasets (2D and 3D); sizes not given in abstract",
                              "We benchmark the soft-clDice loss on five public datasets, including vessels (2D and 3D).")
        self.assertTrue(ok)  # number words count, and the note about what is missing is not a claim
        ok, _ = support.check("modality", "OCTA, 3D", "optical coherence tomography angiography of three-dimensional volumes")
        self.assertTrue(ok)  # known expansions
        ok, _ = support.check("method", "ICC between raters", "the intraclass correlation coefficient between raters")
        self.assertTrue(ok)  # acronym from the initials of quote words
        ok, why = support.check("method", "nnU-Net with clDice loss", "We train a network with a topology loss.")
        self.assertFalse(ok)
        self.assertIn("nnU-Net", why)
        ok, _ = support.check("method", "TopCoW benchmark", "teams submitted algorithms", title="The TopCoW challenge")
        self.assertTrue(ok)  # a name from the paper's own title is context; numbers never are
        cats = support.protocol_categories("| Field | Definition |\n|---|---|\n| modality | OCTA / D-OCT / "
                                           "capillaroscopy / RSOM / other; 2D en face or 3D |\n")
        self.assertIn("capillaroscopy", cats["modality"])
        ok, why = support.check("modality", "capillaroscopy", "Images were taken with dynamic OCT.", cats["modality"])
        self.assertFalse(ok)
        self.assertIn("capillaroscopy", why)

    def test_value_support_review_v071(self):
        """Review v0.7.1: values that passed without support, and supported values that were rejected."""
        from litwf.seeds import support
        bad = [("1200 patients of unspecified age", "We enrolled 300 patients."),  # note strips only itself
               ("AUC 0.91/0.99", "The AUC was 0.91."), ("aged 20-99", "aged 20 to 60"),  # every number
               ("ROSE dataset", "retinal OCTA segmentation was evaluated"),  # loose initials
               ("SVM classifier", "a simple vector model"), ("GAN", "given a network")]
        for v, q in bad:
            self.assertFalse(support.check("x", v, q)[0], v)
        good = [("45°", "tilted by 45 degrees"), ("45 degrees", "tilted by 45°"), ("32 eyes", "thirty-two eyes"),
                ("5 years", "a five-year follow-up"), ("Dice 0.92 unclear split", "a Dice of 0.92"),
                ("aged 20-99", "aged 20-99 years"), ("OCTA-500", "the OCTA-500 dataset"),
                ("SVM classifier", "a support vector machine classifier"), ("ROSE", "on the ROSE dataset"),
                ("DRIVE dataset", "the Digital Retinal Images for Vessel Extraction set"), ("n=30, age unspecified", "30 subjects")]
        for v, q in good:
            ok, why = support.check("x", v, q)
            self.assertTrue(ok, f"{v}: {why}")
        # a note removes its own subject only when that carries no number; a value may define its own acronym
        self.assertTrue(support.check("modality", "OCTA; 2D vs 3D not stated in abstract", "OCTA images")[0])
        self.assertFalse(support.check("x", "1200 patients not reported in abstract", "300 patients")[0])
        self.assertTrue(support.check("metric", "Betti matching error (BM)", "the Betti matching error")[0])
        self.assertFalse(support.check("metric", "Relative Capillary Capacity (RCC)", "vessel segmentation")[0])
        ok, why = support.check("x", "C57BL/6J mice", "mice")  # numbers inside names are not numbers
        self.assertNotIn("number", why)

    def test_merge_routes_unsupported_values_to_review(self):
        root = state.create("extract support review test")
        b = root / "02_seeds" / "batches"
        b.mkdir(parents=True)
        (b / "extract_001.json").write_text(json.dumps({
            "fields": ["dataset", "code_link"], "fields_protocol": "",
            "papers": [{"id": "W1", "title": "T", "abstract": "We imaged 12 patients. Code: https://github.com/a/b"}]}))
        (b / "extract_001.jsonl").write_text(json.dumps({"id": "W1", "fields": {
            "dataset": {"value": "40 patients", "quote": "We imaged 12 patients."},
            "code_link": {"value": "https://github.com/a/b", "quote": "Code: https://github.com/a/b"}}}))
        rep = reading.merge_extract(root)
        self.assertEqual((rep["unsupported_values"], rep["review_open"]), (1, 1))
        row = json.loads((root / "02_seeds" / "extract.jsonl").read_text())
        self.assertEqual(row["fields"]["dataset"]["value"], "")  # never reaches ranking or hard checks
        self.assertEqual(row["fields"]["dataset"]["unsupported_value"], "40 patients")
        self.assertIn("number 40", row["fields"]["dataset"]["reason"])
        self.assertEqual(row["fields"]["code_link"]["status"], "ok")
        self.assertEqual(len(reading.review_open(root)), 1)
        # the coordinator accepts it; the ruling survives the next merge and restores the value
        p = root / "02_seeds" / "extract_review.csv"
        with open(p, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        rows[0]["ruling"] = "accept"
        with open(p, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=reading.REVIEW_FIELDS)
            w.writeheader()
            w.writerows(rows)
        rep = reading.merge_extract(root)
        self.assertEqual((rep["review_open"], rep["review_accepted"]), (0, 1))
        row = json.loads((root / "02_seeds" / "extract.jsonl").read_text())
        self.assertEqual((row["fields"]["dataset"]["value"], row["fields"]["dataset"]["status"]), ("40 patients", "accepted"))
        self.assertEqual(reading.review_open(root), [])
        # review v0.7.1: a rerun gives the same value with a different quote; the old accept does not carry over
        (b / "extract_001.jsonl").write_text(json.dumps({"id": "W1", "fields": {
            "dataset": {"value": "40 patients", "quote": "Code: https://github.com/a/b"},
            "code_link": {"value": "https://github.com/a/b", "quote": "Code: https://github.com/a/b"}}}))
        rep = reading.merge_extract(root)
        self.assertEqual((rep["review_open"], rep["review_accepted"]), (1, 0))
        row = json.loads((root / "02_seeds" / "extract.jsonl").read_text())
        self.assertEqual(row["fields"]["dataset"]["value"], "")

    def test_merge_accepts_several_quotes(self):
        # trial follow-up 2026-12-03: a value that summarises two sentences was flagged with one quote
        root = state.create("extract several quotes test")
        b = root / "02_seeds" / "batches"
        b.mkdir(parents=True)
        abstract = ("We imaged 52 healthy individuals and 11 individuals with T2DM. Scans covered the dorsum of the hand "
                    "and foot. Each scan was 5x5 mm. Code is not shared.")
        (b / "extract_001.json").write_text(json.dumps({
            "fields": ["dataset", "task", "method"], "fields_protocol": "",
            "papers": [{"id": "W1", "title": "T", "abstract": abstract}]}))
        two = ["We imaged 52 healthy individuals and 11 individuals with T2DM.", "Each scan was 5x5 mm."]
        (b / "extract_001.jsonl").write_text(json.dumps({"id": "W1", "fields": {
            "dataset": {"value": "52 healthy and 11 T2DM participants; 5x5 mm scans", "quote": two},
            "task": {"value": "52 healthy, 5x5 mm", "quote": two[0]},  # one quote does not carry 5x5
            "method": {"value": "52 healthy", "quote": [two[0], "a sentence that is not in the abstract"]}}}))
        rep = reading.merge_extract(root)
        row = json.loads((root / "02_seeds" / "extract.jsonl").read_text())["fields"]
        self.assertEqual(row["dataset"]["status"], "ok")
        self.assertEqual(row["dataset"]["quote"], reading.QUOTE_SEP.join(two))
        self.assertEqual(row["task"]["status"], "unsupported")
        self.assertEqual(row["method"]["status"], "quote_not_in_source")  # every quote must be in the source
        self.assertIn("quote 2 of 2", row["method"]["reason"])
        self.assertEqual(rep["review_open"], 2)
        # at most MAX_QUOTES quotes count, duplicates removed; the batch file tells the agent the rule
        self.assertEqual(reading._quotes({"quote": ["a", "a", "b", "c", "d"]}), ["a", "b", "c"])
        self.assertEqual(reading._quotes({"quote": ""}), [])
        self.assertIn("up to 3", reading.QUOTE_RULES)

    def test_paper_context_for_names_not_numbers(self):
        # follow-up 2026-12-03: acronyms the paper defines, and names in its abstract, are the paper's own
        from litwf.seeds import support
        src = ("We measured vessel area density (VAD) and the foveal avascular zone (FAZ) after post-occlusive "
               "reactive hyperaemia (PORH). Data from OCTA-500 were used.")
        defs = support.source_definitions(src)
        self.assertEqual(defs.get("VAD"), "vessel area density")
        self.assertIn("FAZ", defs)
        q = "Over all participants, the vessel area density was higher in the hand."
        self.assertTrue(support.check("metric", "VAD higher in hand", q, defs=defs)[0])
        self.assertFalse(support.check("metric", "FAZ higher in hand", q, defs=defs)[0])  # FAZ words not in quote
        self.assertTrue(support.check("dataset", "OCTA-500 images", "public images", abstract=src)[0])
        self.assertTrue(support.check("method", "OCTA-500-based model", "a model", abstract=src)[0])
        ok, why = support.check("dataset", "500 images", "public images", abstract="We used 500 images.")
        self.assertFalse(ok)  # numbers never come from context
        self.assertIn("500", why)
        cats = ["OCTA", "capillaroscopy"]
        self.assertFalse(support.check("modality", "capillaroscopy", "images", cats,
                                       abstract="capillaroscopy images")[0])  # categories need the quote

    def test_merge_reads_fulltext_of_a_copied_project(self):
        # validation 2026-12-03: batch files of a copied project still named the original project's full texts
        root = state.create("extract copied project test")
        b = root / "02_seeds" / "batches"
        b.mkdir(parents=True)
        (root / "02_seeds" / "fulltext").mkdir()
        (root / "02_seeds" / "fulltext" / "W1.txt").write_text("Methods. We scanned 17 forearms.")
        (b / "extract_001.json").write_text(json.dumps({
            "fields": ["dataset"], "fields_protocol": "",
            "papers": [{"id": "W1", "title": "T", "abstract": "Abstract only.",
                        "fulltext_file": "/elsewhere/old-project/02_seeds/fulltext/W1.txt"}]}))
        (b / "extract_001.jsonl").write_text(json.dumps({"id": "W1", "fields": {
            "dataset": {"value": "17 forearms", "quote": "We scanned 17 forearms."}}}))
        reading.merge_extract(root)
        row = json.loads((root / "02_seeds" / "extract.jsonl").read_text())["fields"]
        self.assertEqual(row["dataset"]["status"], "ok")
        self.assertIsNone(reading._local_fulltext(root, "/etc/hosts"))  # nothing outside the project is read

    def test_field_extractor_names_no_fields(self):
        # 7ba4150 still holds: field names come from the batch / spawn prompt, never from the agent definition
        txt = (Path(__file__).resolve().parents[2] / "agents" / "field-extractor.md").read_text(encoding="utf-8")
        for k in reading.FIELDS + ["vessel_metrics", "statistics", "clinical_variables"]:
            self.assertNotIn(f'"{k}"', txt)
            self.assertNotIn(f"`{k}`", txt)
        skill = (Path(__file__).resolve().parents[2] / "skills" / "lit-seeds" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Fields (every key required)", skill)

    def test_strip_html(self):
        t = reading.strip_html("<html><script>x</script><h2>Methods</h2><p>We used <b>nnU-Net</b>.</p></html>")
        self.assertIn("## Methods", t)
        self.assertIn("We used nnU-Net .", t)


class TestHardChecks(unittest.TestCase):
    def test_default_ids_include_anchors(self):
        root = state.create("hard checks default ids")
        d = root / "02_seeds"
        d.mkdir(parents=True, exist_ok=True)
        (d / "extract.jsonl").write_text(json.dumps({"id": "W1", "fields": {}}) + "\n")
        (d / "anchors.json").write_text(json.dumps([{"node": "W1"}, {"node": "W9"}, {"node": None}]))
        self.assertEqual(hard_checks.default_ids(root), ["W1", "W9"])

    def test_links_and_flags(self):
        txt = "Code: https://github.com/MIC-DKFZ/Skeleton-Recall. Data at https://zenodo.org/records/123 and github.com/orgs/x"
        self.assertEqual(hard_checks.repo_candidates(txt), ["MIC-DKFZ/Skeleton-Recall"])
        self.assertEqual(hard_checks.data_links(txt), ["https://zenodo.org/records/123"])
        # Europe PMC text keeps only the bare DOI (trial: VESSEL-OCTA showed "no data link found")
        self.assertEqual(hard_checks.data_links("downloadable at the following link: 10.5281/zenodo.15088516."),
                         ["https://doi.org/10.5281/zenodo.15088516"])
        self.assertEqual(hard_checks.data_links("see https://doi.org/10.5281/zenodo.42"), ["https://doi.org/10.5281/zenodo.42"])
        self.assertEqual(hard_checks.data_links("hosted on https://zenodo.org/ and https://zenodo.org"), [])
        f = hard_checks.tree_flags(["nnunet/training/train.py", "scripts/predict_simple.py", "README.md"])
        self.assertTrue(f["has_train"] and f["has_infer"])
        f = hard_checks.tree_flags(["nnunetv2/training/nnUNetTrainer/variants/nnUNetTrainerSkeletonRecall.py", "README.md"])
        self.assertTrue(f["has_train"])
        self.assertFalse(f["has_infer"])
        self.assertTrue(hard_checks.readme_matches("Official code for arXiv 2404.03010", "x", "2404.03010", None))
        self.assertTrue(hard_checks.readme_matches("# Skeleton Recall Loss for connectivity conserving segmentation",
                                                   "Skeleton Recall Loss for Connectivity Conserving Segmentation", None, None))
        self.assertFalse(hard_checks.readme_matches("Unrelated project", "Skeleton Recall Loss", None, None))
        rec = {"repos": [{"status": "reachable", "readme_names_paper": True, "has_train": True, "has_infer": False}]}
        self.assertEqual(hard_checks.verdict(rec), "code: partial")
        self.assertEqual(hard_checks.verdict({"repos": []}), "no verified code")
        # trial 2026-12-02: analysis tools (graph extractors) have no training stage; they still run end to end
        f = hard_checks.tree_flags(["VesselVio.py", "library/graph_processing.py", "README.md"])
        self.assertFalse(f["has_train"])
        rec = {"repos": [{"status": "reachable", "readme_names_paper": True, **f}]}
        self.assertEqual(hard_checks.verdict(rec), "code: repo only")
        f = hard_checks.tree_flags(["octava_main.m", "src/quantify_vessels.m", "README.md"])
        rec = {"repos": [{"status": "reachable", "readme_names_paper": True, **f}]}
        self.assertEqual(hard_checks.verdict(rec), "code: inference/analysis")
        rec = {"repos": [{"status": "reachable", "readme_names_paper": True, "has_train": False, "has_infer": True}]}
        self.assertEqual(hard_checks.verdict(rec), "code: inference/analysis")
        self.assertIn("code: inference/analysis", hard_checks.B_CODE_OK)
        root = state.create("reverdict test")
        (root / "02_seeds" / "hard_checks.json").write_text(json.dumps([{
            "id": "W1", "identifier": "DOI: 10.1/x", "title": "VesselVio", "code_verdict": "code: partial",
            "repos": [{"status": "reachable", "readme_names_paper": True, "has_train": False, "has_infer": True}]}]))
        (root / "02_seeds" / "hard_checks.md").write_text("| 1 | VesselVio (DOI: 10.1/x) | code: partial | r | d | yes | yes |\n")
        self.assertEqual(hard_checks.reverdict(root), {"W1": ("code: partial", "code: inference/analysis")})
        md = (root / "02_seeds" / "hard_checks.md").read_text()
        self.assertIn("| code: inference/analysis | r | d | yes | yes |", md)  # the filled Compute column is kept

    def test_coordinator_repo_and_title_search(self):
        self.assertEqual(hard_checks.parse_repo_args(["W1=jocpae/clDice", "W1=https://github.com/a/b.git", "W2=x/y"]),
                         {"W1": ["jocpae/clDice", "a/b"], "W2": ["x/y"]})
        with self.assertRaises(SystemExit):
            hard_checks.parse_repo_args(["W1"])
        self.assertEqual(hard_checks.title_query('clDice: a "Novel" Loss?'), '"clDice a Novel Loss" in:readme')
        self.assertIsNone(hard_checks.title_query("short"))
        row = {"arxiv": None, "doi": "10.1/x", "title": "clDice - a Novel Topology-Preserving Loss Function"}
        calls = []
        orig = hard_checks.gh_search, hard_checks.hf_repo
        try:
            hard_checks.hf_repo = lambda a: None
            hard_checks.gh_search = lambda q: calls.append(q) or (["jocpae/clDice"] if "Topology" in q else [])
            repos, via = hard_checks.gather_repos(row, "no links here", [])
            self.assertEqual((repos, via["jocpae/clDice"]), (["jocpae/clDice"], "github search"))
            self.assertEqual(len(calls), 2)  # DOI search found nothing, then the exact title
            calls.clear()
            repos, via = hard_checks.gather_repos(row, "see github.com/other/repo", ["jocpae/clDice"])
            self.assertEqual(repos, ["jocpae/clDice", "other/repo"])
            self.assertEqual((via["jocpae/clDice"], calls), ("coordinator", []))
        finally:
            hard_checks.gh_search, hard_checks.hf_repo = orig
        # a coordinator repo counts when its README names the paper anywhere (like a linked repo)
        rec = {"repos": [{"status": "reachable", "readme_names_paper": True, "readme_head_names_paper": False,
                          "found_via": "coordinator", "has_train": True, "has_infer": True}]}
        self.assertEqual(hard_checks.verdict(rec), "code: train + inference")


class TestPrecedent(unittest.TestCase):
    def test_merge_and_conclusion(self):
        hits = [precedent._hit("A Study Of Retinal OCTA Topology", 2025, "10.1/X", None, None, "graph", "q1"),
                precedent._hit("A study of retinal OCTA topology", 2025, None, "2501.00001", None, "arxiv", "q2"),
                precedent._hit("Other", 2025, None, "2501.00001", None, "dataset:arxiv", "VESSEL-OCTA")]
        m = precedent.merge_hits(hits)
        self.assertEqual(len(m), 1)
        self.assertEqual(m[0]["routes"], ["arxiv", "dataset:arxiv", "graph"])
        p = Path(tempfile.mkdtemp()) / "pc.md"
        p.write_text("## Conclusion\n\nConclusion: **Partial overlap** (differs in 3D)\n")
        self.assertEqual(precedent.conclusion(p), "partial overlap")
        p.write_text("Conclusion: <no precedent seen | partial overlap | already done>\n")
        self.assertIsNone(precedent.conclusion(p))
        self.assertEqual(precedent.default_queries({"tasks": ["seg"], "modalities": ["OCTA"]}), ["seg OCTA"])


class TestDispositions(unittest.TestCase):
    def test_dispositions(self):
        g = Graph(Path(tempfile.mkdtemp()) / "g.db")
        g.upsert({"ids": {"doi": "10.1000/in"}, "title": "Paper already in the graph"}, stub=False)
        rep = {"rows": [
            {"input": {"claimed_title": "In graph"}, "pass": True, "verdict": "matched", "use_identifier": {"doi": "10.1000/in"}},
            {"input": {"claimed_title": "Not in graph"}, "pass": True, "verdict": "matched", "use_identifier": {"doi": "10.1000/out"}},
            {"input": {"claimed_title": "Fake"}, "pass": False, "verdict": "points_elsewhere"},
            {"input": {"claimed_title": "No id"}, "pass": False, "verdict": "no_identifier"}]}
        rows = decide.dispositions(g, rep, add=False, sb=None)
        self.assertEqual([r["disposition"] for r in rows], ["in_graph", "to_add", "discarded:points_elsewhere", "web-check"])

    def test_dispose_add_selected_ids(self):
        # trial 2026-12-02: --add added every valid claim; the skill wants only those closer than the closest 5
        g = Graph(Path(tempfile.mkdtemp()) / "g.db")
        rep = {"rows": [
            {"input": {}, "pass": True, "verdict": "matched", "use_identifier": {"doi": "10.1117/12.2670767"}},
            {"input": {}, "pass": True, "verdict": "matched", "use_identifier": {"pmid": "12345678"}},
            {"input": {}, "pass": True, "verdict": "matched", "use_identifier": {"arxiv": "2401.00001"}}]}
        saved = (providers.available, providers.oa_resolve)
        providers.available = lambda s: s == "openalex"
        providers.oa_resolve = lambda k, v: {"ids": {"openalex": "W9" + v[-3:], k: v}, "title": f"T {v}", "year": 2024}
        try:
            rows = decide.dispositions(g, rep, add=True, sb=None, select=["doi:10.1117/12.2670767", "3"])
        finally:
            providers.available, providers.oa_resolve = saved
        self.assertEqual([r["disposition"] for r in rows], ["added", "not_added", "added"])
        self.assertTrue(decide._wanted(["10.1117/12.2670767"], 1, "doi", "10.1117/12.2670767"))
        self.assertTrue(decide._wanted(["PMID:12345678"], 2, "pmid", "12345678"))
        self.assertFalse(decide._wanted(["arxiv:2401.00002"], 3, "arxiv", "2401.00001"))
        self.assertTrue(decide._wanted([], 3, "arxiv", "2401.00001"))  # bare --add: every claim

    def test_g2_skip_and_model_config(self):
        from litwf import gemini
        root = state.create("g2 skip test")
        gd = root / "02_seeds" / "gemini"
        gd.mkdir(parents=True)
        (gd / "overlap.json").write_text(json.dumps({"G1": {"claims": 12, "added": 0, "web_check": 0}}))
        self.assertTrue(gemini.g1_found_nothing(root)[0])
        (root / "p.md").write_text("prompt")
        calls = []
        saved = (gemini.call, gemini.gemini_cfg)
        gemini.call = lambda mode, prompt, timeout, model=None: calls.append(model) or (0, "answer", "[agy-ask] tokens=5")
        gemini.gemini_cfg = lambda: {"g2_skip_when_g1_empty": True, "g2_model": "cheap-model", "critique_model": "big"}
        args = type("A", (), {"project": str(root), "prompt_file": str(root / "p.md"), "out": "02_seeds/gemini/g2.md",
                              "mode": "critique", "timeout": 5, "model": None, "checkpoint": "G2"})
        try:
            self.assertEqual(gemini.main(args), 0)
            self.assertEqual(calls, [])  # skipped: G1 found nothing
            self.assertTrue(gemini.skipped_g2(root)["skipped"])
            g2 = [(n, ok) for n, ok, _ in gate.step2(root, "S7") if n.startswith("Gemini G2")]
            self.assertEqual(g2, [("Gemini G2: skipped by config", True)])
            # review v0.7.1: the skip goes stale when G1 later finds something or the config changes
            (gd / "dispositions_G1.csv").write_text("n,claimed_title,verdict,identifier,node,disposition,note\n"
                                                    "1,T,pass,doi:10.1/x,,to_add,\n")
            self.assertFalse(gemini.g1_found_nothing(root)[0])  # an open to_add claim is not 'nothing found'
            g2 = [(n, ok, det) for n, ok, det in gate.step2(root, "S7") if n.startswith("Gemini G2")]
            self.assertEqual(g2[0][:2], ("Gemini G2: skipped by config", False))
            self.assertIn("stale", g2[0][2])
            (gd / "dispositions_G1.csv").write_text("n,claimed_title,verdict,identifier,node,disposition,note\n"
                                                    "1,T,pass,doi:10.1/x,W1,in_graph,\n")
            self.assertTrue([ok for n, ok, _ in gate.step2(root, "S7") if n.startswith("Gemini G2")][0])
            gemini.gemini_cfg = lambda: {"g2_skip_when_g1_empty": False}
            self.assertFalse([ok for n, ok, _ in gate.step2(root, "S7") if n.startswith("Gemini G2")][0])
            gemini.gemini_cfg = lambda: {"g2_skip_when_g1_empty": True, "g2_model": "cheap-model", "critique_model": "big"}
            (gd / "dispositions_G1.csv").unlink()
            (gd / "G2_skipped.json").unlink()
            (gd / "overlap.json").write_text(json.dumps({"G1": {"claims": 12, "added": 3, "web_check": 0}}))
            self.assertEqual(gemini.main(args), 0)
            self.assertEqual(calls, ["cheap-model"])  # G2 uses g2_model
            args.checkpoint = None
            gemini.main(args)
            self.assertEqual(calls[-1], "big")
        finally:
            gemini.call, gemini.gemini_cfg = saved


class TestVenues(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(venues.tier("Nature Communications"), 1)
        self.assertEqual(venues.tier("Science of The Total Environment"), 9)
        self.assertEqual(venues.tier("Cell Reports Medicine"), 2)
        self.assertEqual(venues.tier("Medical Image Analysis"), 3)
        self.assertEqual(venues.tier("Lecture Notes in Computer Science", "Medical Image Computing and Computer Assisted Intervention – MICCAI 2023"), 4)
        self.assertEqual(venues.tier("2021 IEEE/CVF Conference on Computer Vision and Pattern Recognition (CVPR)"), 4)


if __name__ == "__main__":
    unittest.main()


class GeminiBackendTest(unittest.TestCase):
    def test_command_per_backend(self):
        import subprocess
        from litwf import gemini
        from litwf.common import config as cfg
        seen = []
        saved = (subprocess.run, cfg.GEMINI_CMD, gemini.gemini_cfg)
        subprocess.run = lambda cmd, **kw: seen.append(cmd) or type("P", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()
        try:
            cfg.GEMINI_CMD = "/usr/local/bin/gemini"
            gemini.gemini_cfg = lambda: {"cli_model": ""}
            self.assertEqual(gemini.backend(), "gemini-cli")
            gemini.call("critique", "Q", 5)
            self.assertEqual(seen[-1][:2], ["/usr/local/bin/gemini", "-p"])
            self.assertNotIn("-m", seen[-1])
            cfg.GEMINI_CMD = "/opt/bin/agy-ask"
            gemini.gemini_cfg = lambda: {}
            self.assertEqual(gemini.backend(), "agy-ask")
            gemini.call("critique", "Q", 5, model="m1")
            self.assertEqual(seen[-1][:4], ["/opt/bin/agy-ask", "-n", "-m", "m1"])
            cfg.GEMINI_CMD = ""
            self.assertEqual(gemini.call("critique", "Q", 5)[0], 127)
        finally:
            subprocess.run, cfg.GEMINI_CMD, gemini.gemini_cfg = saved
