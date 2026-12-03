"""Offline tests for steps 3-4 (lit-network, lit-verify)."""
import csv
import json
import os
import tempfile
import unittest
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ.setdefault("LITWF_HOME", _tmp)
os.environ.setdefault("LITWF_PROJECTS", str(Path(_tmp) / "projects"))

import offline  # noqa: E402,F401  (blocks real HTTP)
from litwf.common import state  # noqa: E402
from litwf import gate  # noqa: E402
from litwf.network import cluster, render  # noqa: E402
from litwf.verify import field_check as fc, library, verify  # noqa: E402

FIX = Path(__file__).resolve().parents[1] / "fixtures"

# expected grades on testset.bib (evaluation file, with the v0.3 relaxation: "authors missing" is yellow for
# preprints, conference papers and records with > 10 authors -> e07, e10, e12 are "check")
EXPECTED = {"e01_ok": "ok", "e02_ok": "ok", "e03_ok": "ok", "e04_fab": "fix", "e05_wrongdoi": "fix",
            "e06_nodoi": "fix", "e07_retracted": "check", "e08_author": "fix", "e09_pages": "fix",
            "e10_missauth": "check", "e11_titleonly": "ok", "e12_arxiv_ok": "check", "e13_arxiv_fab": "fix",
            "e14_fake_noid": "unverifiable", "e15_case": "ok", "e16_volume": "check"}


class TestFieldCheck(unittest.TestCase):
    def test_testset_matches_evaluation(self):
        recs = json.loads((FIX / "ref-verify" / "records.json").read_text())
        fx = {"doi": lambda d: recs["doi:" + d], "arxiv": lambda a: recs["arxiv:" + a],
              "search": lambda t, a: recs["search:" + t]}
        ents = fc.parse_bib((FIX / "testset.bib").read_text())
        got = {e["key"]: fc.check(e, fx) for e in ents}
        self.assertEqual({k: v["grade"] for k, v in got.items()}, EXPECTED)
        self.assertTrue(got["e07_retracted"]["retracted_hint"])
        self.assertTrue(any("first author" in i for i in got["e08_author"]["red"]))
        self.assertTrue(any("pages" in i for i in got["e09_pages"]["red"]))
        self.assertTrue(any("year" in i for i in got["e09_pages"]["yellow"]))


class TestLouvain(unittest.TestCase):
    def test_two_cliques(self):
        edges = {}
        for grp in (range(0, 6), range(6, 12)):
            g = list(grp)
            for i in g:
                for j in g:
                    if i < j:
                        edges[(i, j)] = 1.0
        edges[(5, 6)] = 0.1
        lab = cluster.louvain(12, edges, 1.0)
        self.assertEqual(len(set(lab)), 2)
        self.assertEqual(len(set(lab[:6])), 1)
        self.assertGreater(cluster.modularity(12, edges, lab), 0.4)
        rel = cluster.relabel(lab + [99], 3, [1.0] * 13)
        self.assertEqual(rel[-1], 0)  # singleton -> unclustered

    def test_attach_leftovers(self):
        # clusters 1 = {0,1}, 2 = {2,3}; leftovers: 4 mostly tied to cluster 1, 5 split evenly, 6 isolated,
        # 7 only tied to leftover 4 (joins on the second pass), 8 too weak
        lab = [1, 1, 2, 2, 0, 0, 0, 0, 0]
        edges = {(0, 1): 1.0, (2, 3): 1.0, (0, 4): 0.3, (2, 4): 0.05, (1, 5): 0.2, (3, 5): 0.2, (4, 7): 0.2, (0, 8): 0.01}
        new, att = cluster.attach_leftovers(lab, edges, 0.5, 0.05)
        self.assertEqual(new, [1, 1, 2, 2, 1, 0, 0, 1, 0])
        self.assertEqual([i for i, a in enumerate(att) if a], [4, 7])

    def test_similarity(self):
        refs = {"a": {"r1", "r2"}, "b": {"r1", "r2"}, "c": {"r9"}, "x": {"a", "b"}, "y": {"a", "b"}}
        sim = cluster.similarity(["a", "b", "c"], refs, {})
        self.assertGreater(sim[(0, 1)], 0.9)  # identical references and always co-cited
        self.assertNotIn((0, 2), sim)


class TestRender(unittest.TestCase):
    def test_html(self):
        rows = [{"id": f"W{i}", "cluster": str(1 + i % 2), "identifier": f"DOI: 10.1/{i}", "title": f"P<{i}>",
                 "year": str(2015 + i), "cited_by": str(i * 3), "seed": "1" if i == 0 else "0"} for i in range(6)]
        html = render.build(rows, [("W1", "W0"), ("W5", "W2")], {"1": {"name": "Topology losses", "role": "main"}}, 4, "T")
        self.assertIn("<svg", html)
        self.assertIn("Topology losses", html)
        self.assertIn("P&lt;0&gt;", html)
        self.assertEqual(html.count("<circle"), 4)
        self.assertIn("prefers-color-scheme: dark", html)


class TestLibrary(unittest.TestCase):
    def test_bib_and_keys(self):
        used = set()
        r = {"title": "Segment anything in medical images", "first_author": "Jun Ma", "year": 2024,
             "authors": ["Jun Ma", "Yuting He"], "venue": "Nature Communications", "doi": "10.1038/s41467-024-44824-z",
             "crossref": {"volume": "15", "issue": "1", "pages": "654", "type": "journal-article"}}
        r["key"] = library.bib_key(r, used)
        self.assertEqual(r["key"], "ma2024segment")
        self.assertEqual(library.bib_key(dict(r), used), "ma2024segment2")
        e = library.bib_entry(r)
        self.assertEqual((e["entrytype"], e["author"], e["volume"]), ("article", "Ma, Jun and He, Yuting", "15"))
        txt = library.bib_text([e])
        self.assertTrue(txt.startswith("@article{ma2024segment,"))
        self.assertEqual(fc.parse_bib(txt)[0]["doi"], "10.1038/s41467-024-44824-z")
        pre = library.bib_entry({"key": "k", "title": "T", "arxiv": "2304.02643", "first_author": "A"})
        self.assertEqual(pre["eprint"], "2304.02643")


class TestSelection(unittest.TestCase):
    def test_anchors_first(self):
        root = state.create("selection test")
        (root / "02_seeds" / "anchors.json").write_text(json.dumps([{"node": "W1", "role": "A"}]))
        (root / "02_seeds" / "seeds.json").write_text(json.dumps([{"node": "W2", "role": "B"}]))
        sel = library.selection(root)
        self.assertEqual(sel[:2], [("W1", "anchor:A", "anchors"), ("W2", "seed:B", "seeds")])

    def test_cluster_picks_are_on_topic(self):
        """Trial 2026-12-02: generic hubs (ResNet) must not enter as 'most cited'; background clusters give
        only their representatives; step-3 rank tables win over step-2 ones."""
        root = state.create("selection topical test")
        (root / "02_seeds" / "terms.json").write_text(json.dumps(
            {"tasks": ["vessel segmentation"], "datasets": ["VESSEL-OCTA"], "queries": ["deep residual"]}))
        d3 = root / "03_network"
        d3.mkdir(exist_ok=True)
        with open(d3 / "clusters.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["id", "cluster", "title", "year", "cited_by"])
            w.writerow(["W10", "1", "Deep residual learning for image recognition", "2016", "290000"])
            w.writerow(["W11", "1", "Ridge-based vessel segmentations in retina", "2004", "4700"])
            w.writerow(["W12", "1", "A VESSEL OCTA study", "2025", "3"])
            w.writerow(["W20", "2", "Vessel segmentation in a background cluster", "2020", "50"])
            w.writerow(["W21", "2", "Diabetes care guideline", "2024", "40"])
        (d3 / "cluster_names.json").write_text(json.dumps(
            {"1": {"role": "main", "representatives": []}, "2": {"role": "background", "representatives": ["W21"]}}))
        (d3 / "ranks_A.csv").write_text("rank,id\n1,W99\n")
        ids_ = [n for n, _, _ in library.selection(root)]
        self.assertNotIn("W10", ids_)
        self.assertTrue({"W11", "W12", "W21", "W99"} <= set(ids_))
        self.assertNotIn("W20", ids_)
        self.assertEqual(library.protocol_terms(root / "02_seeds"), [" vessel octa ", " vessel segmentation "])


class TestClusterSummary(unittest.TestCase):
    def test_most_cited_is_on_topic(self):
        """Trial 2026-12-02: 'most cited' per cluster was ResNet, PRISMA, Adam: useless for naming clusters."""
        from litwf.seeds.graphdb import Graph
        root = state.create("cluster summary topical test")
        (root / "02_seeds" / "terms.json").write_text(json.dumps({"tasks": ["vessel segmentation"], "queries": ["x"]}))
        d3 = root / "03_network"
        d3.mkdir(exist_ok=True)
        g = Graph(d3 / "graph_expanded.db")
        rows = []
        for wid, title, cites, deg in (("W1", "Deep residual learning for image recognition", 290000, 0.1),
                                       ("W2", "PRISMA 2020 statement", 90000, 0.2),
                                       ("W3", "Retinal vessel segmentation with a U-Net", 900, 0.9),
                                       ("W4", "A study of cats", 5, 0.3)):
            g.upsert({"ids": {"openalex": wid}, "title": title, "year": 2020, "cited_by": cites,
                      "abstract": "We study vessel segmentation." if wid == "W4" else "abc"}, stub=False)
            rows.append({"id": wid, "cluster": 1, "identifier": "", "title": title, "year": 2020, "cited_by": cites,
                         "internal_degree": deg, "seed": 0})
        nid = {r["id"]: g.resolve("openalex", r["id"]) or r["id"] for r in rows}
        for r in rows:
            r["id"] = nid[r["id"]]
        import litwf.seeds.reading as rd
        saved = rd.fill_abstracts
        rd.fill_abstracts = lambda g_, ids_: 0
        try:
            s = cluster.summarize(g, rows, {}, cluster.cluster_terms(root))
            plain = cluster.summarize(g, rows, {}, [])
        finally:
            rd.fill_abstracts = saved
        c = s["clusters"][0]
        self.assertEqual([p["title"] for p in c["top_cited"]], ["Retinal vessel segmentation with a U-Net",
                                                                 "A study of cats"])  # abstract counts too
        self.assertEqual({h["title"] for h in c["generic_hubs_left_out"]},
                         {"Deep residual learning for image recognition", "PRISMA 2020 statement"})
        self.assertEqual(c["central"][0]["title"], "Retinal vessel segmentation with a U-Net")
        self.assertEqual(plain["clusters"][0]["top_cited"][0]["title"], "Deep residual learning for image recognition")
        md = cluster.summary_md(s)
        self.assertIn("Most cited on topic", md)
        self.assertIn("Generic hubs left out", md)
        g.close()


class TestTranslatedTitles(unittest.TestCase):
    """Trial 2026-12-02: auffret2013 (French original, English PubMed title) was flagged as a title mismatch."""
    EN = '["Surface" capillaroscopy and trophic disorders of the lower limbs].'
    FR = "Capillaroscopie en « pleine peau » et troubles trophiques des membres inférieurs"

    def fetchers(self, fr_lang="fre", vernacular=FR + "."):
        return {"pubmed": lambda pmid: {"article_title": self.EN, "vernacular_title": vernacular, "language": [fr_lang]},
                "crossref": lambda doi: {"title": self.FR, "original_title": "", "translated_title": "", "language": "fr"},
                "openalex": lambda doi: {"title": self.FR, "language": "fr"}}

    def test_translation_recognised(self):
        from litwf.verify import translation
        rec = {"key": "auffret2013surface", "title": self.EN, "doi": "10.1016/j.jmv.2013.01.007", "pmid": "23668957"}
        ok, why = verify.translated(rec, self.FR, ["title mismatch (sim=0.40) -> " + self.FR], self.fetchers())
        self.assertTrue(ok, why)
        self.assertIn("pubmed article_title", why)
        # no vernacular title in PubMed and nothing in Crossref: no record states the link
        ok, _ = verify.translated(rec, self.FR, [], self.fetchers(vernacular=""))
        self.assertFalse(ok)
        self.assertEqual(translation.unbracket(self.EN), '"Surface" capillaroscopy and trophic disorders of the lower limbs')
        # a different paper behind the identifier is still a mismatch
        ok, _ = verify.translated(dict(rec, title="Deep learning for retinal OCTA"), self.FR, [], self.fetchers())
        self.assertFalse(ok)
        # another critical difference (first author) keeps the ruling
        ok, _ = verify.translated(rec, self.FR, ["first author differs"], self.fetchers())
        self.assertFalse(ok)

    def test_unrelated_doi_is_not_a_translation(self):
        """Review v0.7.1 reproducer: a French PMID plus an unrelated DOI must not pass as a translation."""
        fx = {"pubmed": lambda pmid: {"article_title": "[Capillaroscopy in venous ulcers].",
                                      "vernacular_title": "", "language": ["fre"]},
              "crossref": lambda doi: {"title": "Laser Doppler imaging of diabetic foot", "original_title": "",
                                       "translated_title": "", "language": "en"},
              "openalex": lambda doi: {"title": "Laser Doppler imaging of diabetic foot", "language": "en"}}
        rec = {"key": "x", "title": "[Capillaroscopy in venous ulcers].", "doi": "10.1/x", "pmid": "1"}
        ok, why = verify.translated(rec, "Laser Doppler imaging of diabetic foot", ["title mismatch"], fx)
        self.assertFalse(ok, why)
        # Crossref stating the translation itself is accepted
        fx["crossref"] = lambda doi: {"title": "Capillaroscopie des ulceres veineux", "original_title": "",
                                      "translated_title": "Capillaroscopy in venous ulcers", "language": "fr"}
        ok, why = verify.translated(rec, "Capillaroscopie des ulceres veineux", ["title mismatch"], fx)
        self.assertTrue(ok, why)

    def test_recheck_titles_updates_library(self):
        root = state.create("translated title recheck")
        d = root / "04_library"
        rec = {"key": "auffret2013surface", "title": self.EN, "first_author": "N. Auffret", "year": 2013,
               "venue": "J Mal Vasc", "type": "article", "doi": "10.1016/j.jmv.2013.01.007", "pmid": "23668957",
               "authors": ["N. Auffret"], "roles": ["cluster:11"], "sources": ["network"], "status": "needs_ruling",
               "retracted": "no", "notes": "Sidekick: the identifier's registered title differs (registered: x)"}
        (d / "records.json").write_text(json.dumps([rec]))
        (d / "audit_raw").mkdir(parents=True)
        (d / "audit_raw" / "field_check.json").write_text(json.dumps(
            {"auffret2013surface": {"red": ["title mismatch (sim=0.40)"], "record": {"title": self.FR}}}))
        (d / "master.bib").write_text("")
        with open(d / "papers.csv", "w", newline="") as f:
            f.write("key,status,zotero_key\nauffret2013surface,needs_ruling,8SZC2W5V\n")
        res = verify.recheck_titles(root, None, self.fetchers())
        self.assertTrue(res["auffret2013surface"].startswith("check"))
        row = library.read_papers(root)[0]
        self.assertEqual((row["status"], row["zotero_key"]), ("check", "8SZC2W5V"))  # step-6 key kept
        self.assertIn("auffret2013surface", (d / "master.bib").read_text())
        self.assertTrue({n: ok for n, ok, _ in gate.step4(root)}["no unhandled ❌ (every 'needs_ruling' has a resolution)"])
        # review v0.7.1: a named key with another status (ok, retracted, check) is left alone
        recs = json.loads((d / "records.json").read_text())
        recs[0].update(status="retracted", notes="retracted 2020")
        (d / "records.json").write_text(json.dumps(recs))
        res = verify.recheck_titles(root, ["auffret2013surface"], self.fetchers())
        self.assertTrue(res["auffret2013surface"].startswith("unchanged: status is retracted"))
        self.assertEqual(json.loads((d / "records.json").read_text())[0]["status"], "retracted")


class TestLibraryDedupe(unittest.TestCase):  # review items 11 and 13
    def test_dedupe(self):
        a = {"title": "Segment anything in medical images", "first_author": "Jun Ma", "year": 2024, "doi": "10.1/j",
             "roles": ["seed:B"], "sources": ["seeds"]}
        pre = {"title": "Segment Anything in Medical Images", "first_author": "Ma", "year": 2023, "arxiv": "2304.12306",
               "doi": "10.1/J", "roles": ["track:A"], "sources": ["ranks"]}
        out = library.dedupe([a, pre])
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["arxiv"], out[0]["roles"]), ("2304.12306", ["seed:B", "track:A"]))
        same_title_other_year = {"title": "Segment anything in medical images", "first_author": "Jun Ma", "year": 2019}
        self.assertEqual(len(library.dedupe([dict(a), same_title_other_year])), 2)
        short1 = {"title": "Editorial", "first_author": "Smith", "year": 2020}
        self.assertEqual(len(library.dedupe([short1, dict(short1)])), 2)  # short titles never merge on title


class TestVerifyIdentifierChange(unittest.TestCase):  # review items 8 and 12
    def test_master_bib_gets_the_new_doi(self):
        root = state.create("verify id change test")
        rec = {"key": "x2020paper", "node": "W1", "title": "A paper whose DOI did not resolve", "first_author": "Ann X",
               "year": 2020, "doi": "10.1000/old", "authors": ["Ann X"], "roles": [], "sources": []}
        (root / "04_library" / "records.json").write_text(json.dumps([rec]))
        saved = (verify.audit_mod.run, verify.fc.check, verify.fc.crossref_search, verify.open_access)
        verify.audit_mod.run = lambda refs, raw: {"rows": [{"verdict": "not_found", "candidates": []}]}
        verify.fc.check = lambda e, fetchers=None: {"grade": "fix", "red": ["DOI does not resolve (404)"], "via": "crossref-doi",
                                                     "record": None, "issues": []}
        verify.fc.crossref_search = lambda t, a="": {"DOI": "10.1000/NEW", "title": [t]}
        verify.open_access = lambda recs, mode, raw: {}
        try:
            counts = verify.run(root, "openalex")
        finally:
            verify.audit_mod.run, verify.fc.check, verify.fc.crossref_search, verify.open_access = saved
        self.assertEqual(counts, {"ok_via_crossref": 1})
        bib = (root / "04_library" / "master.bib").read_text()
        self.assertIn("doi = {10.1000/new}", bib)
        self.assertNotIn("10.1000/old", bib)
        self.assertIn("replaced", json.loads((root / "04_library" / "records.json").read_text())[0]["notes"])


class TestVerifyRules(unittest.TestCase):
    def test_decide(self):
        self.assertEqual(verify.decide({"verdict": "matched"}, {"grade": "ok"})[0], "ok")
        self.assertEqual(verify.decide({"verdict": "matched"}, {"grade": "fix", "red": ["pages"]})[0], "fixed")
        self.assertEqual(verify.decide({"verdict": "matched"}, {"grade": "check", "yellow": ["year"]})[0], "check")
        self.assertEqual(verify.decide({"verdict": "mismatch"}, {})[0], "needs_ruling")
        self.assertEqual(verify.decide({"verdict": "matched", "retracted": True}, {"grade": "ok"})[0], "retracted")
        self.assertEqual(verify.decide({"verdict": "errored"}, {})[0], "not_found")

    def test_apply_fix(self):
        e = verify.apply_fix({"key": "k", "title": "x", "author": "Wrong, A", "pages": "1--2"},
                             {"title": "Right", "authors": [{"family": "Li", "given": "X"}], "pages": "203-211", "year": 2020})
        self.assertEqual((e["title"], e["author"], e["pages"], e["year"]), ("x", "Li, X", "203--211", "2020"))
        self.assertEqual(verify.decide({"verdict": "matched"}, {"grade": "fix", "red": ["title mismatch (sim=0.5)"]})[0], "check")

    def test_name_match(self):
        self.assertTrue(fc.name_match("Milletari, Fausto", "Milletarì"))
        self.assertTrue(fc.name_match("Walt, Stéfan van der", "van der Walt"))
        self.assertTrue(fc.name_match("González, Vélez", "Vélez González"))
        self.assertFalse(fc.name_match("Chen, Hao", "Li"))
        self.assertTrue(fc.name_match("Hoeher, Jan", "Höher"))
        self.assertEqual(fc.norm("CS<mml:math><mml:msup><mml:mi/><mml:mn>2</mml:mn></mml:msup></mml:math>-Net"), "cs2 net")


class TestGates34(unittest.TestCase):
    def test_step3_and_step4(self):
        root = state.create("gate 34 test")
        d = root / "03_network"
        rows = ["id,cluster,identifier,title,year,venue,tier,cited_by,internal_degree,seed"]
        for c in range(1, 6):
            for i in range(5):
                rows.append(f"W{c}{i},{c},DOI: 10.1/{c}{i},T,2020,V,none,1,0.1,0")
        (d / "clusters.csv").write_text("\n".join(rows) + "\n")
        names = {str(c): {"name": f"C{c}", "role": "main" if c < 3 else "branch", "lineage": f"L{c}" if c < 3 else None,
                          "representatives": [f"W{c}0"]} for c in range(1, 6)}
        (d / "cluster_names.json").write_text(json.dumps(names))
        res = {n: ok for n, ok, _ in gate.step3(root)}
        self.assertTrue(res["every cluster has a name"])
        self.assertTrue(res["every cluster has representative papers (members of that cluster)"])
        self.assertTrue(res["<= 3 main lineages"])
        self.assertFalse(res["lineage confirmed by you"])
        names["5"]["representatives"] = ["W10"]  # not a member of cluster 5
        (d / "cluster_names.json").write_text(json.dumps(names))
        self.assertFalse({n: ok for n, ok, _ in gate.step3(root)}["every cluster has representative papers (members of that cluster)"])
        lib = root / "04_library"
        (lib / "papers.csv").write_text("key,status,retracted\na,ok,no\nb,needs_ruling,no\nc,to_verify,no\n")
        (lib / "master.bib").write_text("@article{a,\n title={x}\n}\n")
        (lib / "audit_report.md").write_text("report")
        r4 = {n: ok for n, ok, _ in gate.step4(root)}
        self.assertFalse(r4["no unhandled ❌ (every 'needs_ruling' has a resolution)"])
        self.assertFalse(r4["'to verify' list shown to you"])
        (lib / "resolutions.csv").write_text("key,action,reason\nb,drop,fabricated\n")
        state.decide(root, "to_verify_reviewed", "yes")
        self.assertTrue(all(ok for _, ok, _ in gate.step4(root)))


if __name__ == "__main__":
    unittest.main()
