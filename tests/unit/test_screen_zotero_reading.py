"""Offline tests for steps 5-7 (lit-screen, lit-zotero, lit-reading). No Zotero or network calls."""
import csv
import json
import re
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
from litwf.reading import plan  # noqa: E402
from litwf.screen import sheet  # noqa: E402
from litwf.zotero import zot  # noqa: E402

REC = {"key": "ma2024segment", "title": "Segment anything in medical images", "first_author": "Jun Ma", "year": 2024,
       "authors": ["Jun Ma", "Yuting He"], "venue": "Nature Communications", "doi": "10.1038/s41467-024-44824-z",
       "pmid": "38253604", "arxiv": "2304.12306", "status": "ok",
       "crossref": {"authors": [{"family": "Ma", "given": "Jun"}], "volume": "15", "issue": "1", "pages": "654",
                    "type": "journal-article", "container": "Nature Communications"}}


def project_with_library(name: str) -> Path:
    root = state.create(name)
    (root / "04_library" / "records.json").write_text(json.dumps([REC, dict(REC, key="other2020x", title="Other paper",
                                                                           doi="10.1000/x", pmid="", arxiv="")]))
    with open(root / "05_screen" / "decisions.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=sheet.COLS)
        w.writeheader()
        w.writerow({"key": "ma2024segment", "title": REC["title"], "tier_venue": "Tier1", "roles": "seed:B|track:B",
                    "tier": "core", "reason": "baseline", "rules": "problem|feasible", "borderline": "no",
                    "gap_conflict": "no", "user_decision": ""})
        w.writerow({"key": "other2020x", "title": "Other paper", "tier_venue": "none", "roles": "",
                    "tier": "exclude", "reason": "off topic", "rules": "", "borderline": "yes", "gap_conflict": "no",
                    "user_decision": ""})
    return root


class TestScreen(unittest.TestCase):
    def test_check_rows(self):
        rows = [{"key": "a", "tier": "core", "reason": "x", "rules": "problem|new_a", "borderline": "no", "gap_conflict": "no"},
                {"key": "b", "tier": "maybe", "reason": "", "rules": "", "borderline": "no", "gap_conflict": "no"},
                {"key": "c", "tier": "related", "reason": "y", "rules": "foo", "borderline": "yes", "gap_conflict": "no"},
                {"key": "d", "tier": "exclude", "reason": "z", "rules": "", "borderline": "no", "gap_conflict": "yes",
                 "user_decision": "agree"}]
        rep = sheet.check_rows(rows)
        self.assertEqual(rep["counts"]["core"], 1)
        self.assertEqual(rep["counts"]["exclude"], 1)
        self.assertEqual(dict(rep["invalid"])["b"], ["tier", "reason"])
        self.assertIn("unknown rule", dict(rep["invalid"])["c"])
        self.assertEqual(rep["awaiting_user"], ["c"])


    def test_sheet_fetches_missing_abstracts(self):
        """Trial 2026-12-02: screen-sheet showed '(no abstract in cache)' for 91 of 171 papers."""
        from litwf.seeds.graphdb import Graph
        root = state.create("sheet abstract test")
        g = Graph(root / "02_seeds" / "cache" / "graph.db")
        nid = g.upsert({"ids": {"doi": REC["doi"]}, "title": REC["title"], "year": 2024, "first_author": "Jun Ma"})
        g.commit()
        g.close()
        (root / "04_library" / "records.json").write_text(json.dumps([dict(REC, node=nid)]))
        with open(root / "04_library" / "papers.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["key", "title", "year", "venue", "tier", "cluster", "roles", "status"])
            w.writeheader()
            w.writerow({"key": REC["key"], "title": REC["title"], "year": 2024, "status": "ok"})
        seen = []

        def fake_fill(graph, nids):
            seen.extend(nids)
            graph.mark(nids[0], abstract="We present MedSAM.")
            return 1
        saved = sheet.fill_abstracts
        sheet.fill_abstracts = fake_fill
        try:
            sheet.sheet(type("A", (), {"project": str(root)})())
        finally:
            sheet.fill_abstracts = saved
        self.assertEqual(seen, [nid])
        self.assertIn("We present MedSAM.", (root / "05_screen" / "batches" / "screen_001.md").read_text())


class TestZotero(unittest.TestCase):
    def test_push_summary_has_counts_not_keys(self):
        res = {"fingerprint": "f", "planned": {"core": 2}, "pushed": {"core": ["A", "B"]},
               "read_back": {"core": ["A", "B"]}, "missing_in_read_back": {"core": []}, "written": 2, "failed": 0,
               "created": ["A", "B"], "collections": {"core": "C1"}}
        s = zot.summary(res)
        self.assertEqual((s["pushed"], s["read_back"], s["created"]), ({"core": 2}, {"core": 2}, 2))
        self.assertNotIn("A", json.dumps(s))

    def test_index_entry(self):
        e = zot.index_entry({"key": "K", "version": 3, "data": {"itemType": "journalArticle", "title": "T", "DOI": "10.1/ABC",
                                                               "extra": "PMID: 123456\narXiv: 2304.12306", "collections": ["C"],
                                                               "tags": [{"tag": "x"}]}})
        self.assertEqual((e["doi"], e["pmid"], e["arxiv"], e["tags"]), ("10.1/abc", "123456", "2304.12306", ["x"]))
        self.assertIsNone(zot.index_entry({"data": {"itemType": "note"}}))
        p = zot.index_entry({"data": {"itemType": "preprint", "title": "P", "DOI": "10.48550/arXiv.2401.00001"}})
        self.assertEqual(p["arxiv"], "2401.00001")

    def test_lookup_ignores_trash(self):
        idx = {"items": {"A": {"doi": "10.1038/s41467-024-44824-z", "deleted": True},
                         "B": {"doi": None, "pmid": "38253604", "deleted": False}}}
        self.assertEqual(zot.lookup(idx, REC), "B")
        self.assertIsNone(zot.lookup({"items": {}}, REC))

    def test_to_item_and_ris(self):
        it = zot.to_item(REC, "core")
        self.assertEqual((it["itemType"], it["DOI"], it["volume"], it["creators"][0]["lastName"]),
                         ("journalArticle", REC["doi"], "15", "Ma"))
        self.assertIn("PMID: 38253604", it["extra"])
        pre = zot.to_item({"title": "X", "arxiv": "2401.00001", "authors": ["A B"], "year": 2024}, "related")
        self.assertEqual((pre["itemType"], pre["archiveID"]), ("preprint", "arXiv:2401.00001"))
        r = zot.ris(REC)
        self.assertTrue(r.startswith("TY  - JOUR"))
        self.assertIn("DO  - 10.1038/s41467-024-44824-z", r)

    def test_plan_and_push_guard(self):
        root = project_with_library("zotero plan test")
        fz = FakeZotero()
        fz.add({"itemType": "journalArticle", "title": "SAM", "DOI": "10.1038/s41467-024-44824-z"}, key="Z1")
        with fz:
            # a stale index file must not be used: plan refreshes it (item Z1 exists only on the server)
            (root / "06_zotero" / "library_index.json").write_text(json.dumps({"version": 0, "items": {}}))
            zot.zotero_plan(type("A", (), {"project": str(root)}))
        rows = read_csv(root / "06_zotero" / "push_plan.csv")
        self.assertEqual(len(rows), 1)  # exclude is not pushed
        self.assertEqual((rows[0]["action"], rows[0]["zotero_key"]), ("update", "Z1"))
        self.assertIn("seed:B", rows[0]["tags"])
        self.assertIn("lit-workflow:zotero-plan-test", rows[0]["tags"])
        self.assertTrue((root / "06_zotero" / "export.ris").exists())
        with self.assertRaises(SystemExit):  # not confirmed
            zot.zotero_push(type("A", (), {"project": str(root)}))
        state.decide(root, "push_plan_confirmed", "wrongfp")
        with self.assertRaises(SystemExit):  # fingerprint mismatch
            zot.zotero_push(type("A", (), {"project": str(root)}))


def read_csv(p: Path) -> list[dict]:
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


class FakeZotero:
    """In-memory Zotero Web API behind fetch.call (paths after /users/<uid>): items, collections, Write-Token,
    pagination (start/limit, Total-Results), since, tag and collection filters, PATCH, 412 replays."""

    def __init__(self):
        self.items, self.cols, self.tokens, self.version = {}, {"TOPCOL01": {"name": "lit-workflow", "parent": None}}, set(), 1
        self.n = 0
        self.fail_next_post_with_412 = False  # apply the write, but answer 412 (a retried request)

    def _key(self, p="I"):
        self.n += 1
        return f"{p}{self.n:07d}"

    def add(self, data, key=None):
        key = key or self._key()
        self.version += 1
        self.items[key] = {"key": key, "version": self.version, "data": {"tags": [], "collections": [], **data, "key": key}}
        return key

    def __enter__(self):
        from litwf.common import fetch
        self._saved = (fetch.call, zot._uid)
        fetch.call = self.call
        zot._uid = lambda: "1"
        return self

    def __exit__(self, *a):
        from litwf.common import fetch
        fetch.call, zot._uid = self._saved

    def _page(self, lst, params):
        start, limit = int(params.get("start", 0)), int(params.get("limit", 25))
        return 200, {"total-results": str(len(lst)), "last-modified-version": str(self.version)}, json.dumps(lst[start:start + limit])

    def call(self, source, path, params=None, *, method="GET", json_body=None, headers=None, ok_status=(), **kw):
        params = params or {}
        path = path.split("/users/1", 1)[1]
        parts = path.strip("/").split("/")
        if method == "GET":
            if parts == ["items"] or parts == ["items", "top"]:
                lst = [i for i in self.items.values() if int(params.get("since", 0)) < i["version"]]
                if parts[-1] == "top":
                    lst = [i for i in lst if "parentItem" not in i["data"] and not i["data"].get("deleted")]
                if params.get("tag"):
                    lst = [i for i in lst if params["tag"] in [t["tag"] for t in i["data"]["tags"]]]
                return self._page(lst, params)
            if parts[0] == "items":
                return 200, {}, json.dumps(self.items[parts[1]])
            if parts == ["deleted"]:
                return 200, {}, json.dumps({"items": []})
            if parts == ["collections", "top"]:
                tops = [{"key": k, "data": {"name": c["name"]}} for k, c in self.cols.items() if c["parent"] is None]
                return self._page(tops, params)
            if parts[0] == "collections" and parts[2] == "collections":
                kids = [{"key": k, "data": {"name": c["name"]}} for k, c in self.cols.items() if c["parent"] == parts[1]]
                return self._page(kids, params)
            if parts[0] == "collections" and parts[2:] == ["items", "top"]:
                lst = [i for i in self.items.values() if parts[1] in i["data"]["collections"] and "parentItem" not in i["data"]]
                return self._page(lst, params)
        if method == "POST":
            tok = (headers or {}).get("Zotero-Write-Token")
            if tok in self.tokens:
                return 412, {}, "Write token already used"
            self.tokens.add(tok)
            ok = {}
            for j, body in enumerate(json_body):
                if parts == ["collections"]:
                    k = self._key("C")
                    self.cols[k] = {"name": body["name"], "parent": body.get("parentCollection")}
                else:
                    k = self.add(body)
                ok[str(j)] = k
            if self.fail_next_post_with_412 and parts == ["items"] and json_body[0].get("itemType") != "note":
                self.fail_next_post_with_412 = False
                return 412, {}, "Write token already used"
            return 200, {}, json.dumps({"successful": {j: {"key": k} for j, k in ok.items()}, "failed": {}})
        if method == "PATCH":
            it = self.items[parts[1]]
            it["data"].update(json_body)
            self.version += 1
            it["version"] = self.version
            return 204, {}, ""
        raise AssertionError(f"unexpected {method} {path}")


class TestZoteroReviewFixes(unittest.TestCase):
    def setUp(self):
        self.root = project_with_library("zotero fixes " + self._testMethodName.replace("_", " "))
        with open(self.root / "05_screen" / "decisions.csv", newline="") as f:
            rows = list(csv.DictReader(f))
        rows[1]["tier"], rows[1]["borderline"] = "related", "no"
        with open(self.root / "05_screen" / "decisions.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)

    def _plan_confirm(self, fz):
        zot.zotero_plan(type("A", (), {"project": str(self.root)}))
        state.decide(self.root, "push_plan_confirmed", zot.fingerprint(self.root / "06_zotero" / "push_plan.csv"))

    def test_rerun_does_not_create_twice(self):  # review item 1
        fz = FakeZotero()
        with fz:
            self._plan_confirm(fz)
            zot.push(self.root)
            n = len([i for i in fz.items.values() if "parentItem" not in i["data"]])
            res = zot.push(self.root)  # same confirmed plan, rows still say "create"
        self.assertEqual(n, 2)
        self.assertEqual(len([i for i in fz.items.values() if "parentItem" not in i["data"]]), 2)
        self.assertEqual(res["written"], 2)
        self.assertEqual(set(json.loads((self.root / "06_zotero" / "created.json").read_text())), {"ma2024segment", "other2020x"})

    def test_412_replay_is_treated_as_applied(self):  # review item 2
        fz = FakeZotero()
        fz.fail_next_post_with_412 = True
        with fz:
            self._plan_confirm(fz)
            res = zot.push(self.root)
        self.assertEqual(res["failed"], 0)
        self.assertEqual(len(zot.created_keys(self.root)), 2)
        self.assertEqual(sum(len(v) for v in res["pushed"].values()), 2)

    def test_pagination(self):  # review item 3
        fz = FakeZotero()
        for i in range(230):
            fz.add({"itemType": "journalArticle", "title": f"T{i}", "DOI": f"10.9/{i}"})
        with fz:
            idx = zot.build_index(self.root, full=True)
            self.assertEqual(len(idx["items"]), 230)
            col = "CX"
            fz.cols[col] = {"name": "x", "parent": None}
            for i in range(130):
                k = fz.add({"itemType": "journalArticle", "title": f"C{i}", "collections": [col],
                            "tags": [{"tag": "lit-workflow:p"}]})
                fz.add({"itemType": "note", "parentItem": k, "tags": [{"tag": "lit-workflow:p"}]})
            _, got = zot._get_all(f"/collections/{col}/items/top", {"format": "json"})
            self.assertEqual(len(got), 130)
            _, top = zot._get_all("/items/top", {"tag": "lit-workflow:p", "format": "json"})
            self.assertEqual(len(top), 130)  # child notes are not counted

    def test_trash_rules(self):  # review items 9 and 10
        cols = {"C1"}
        mine = {"tags": [{"tag": "lit-workflow:a"}, {"tag": "tier:core"}], "collections": ["C1"]}
        self.assertTrue(zot.trash_allowed("K", mine, {"K"}, "lit-workflow:a", cols))
        shared = {"tags": [{"tag": "lit-workflow:a"}, {"tag": "lit-workflow:b"}], "collections": ["C1", "C9"]}
        self.assertFalse(zot.trash_allowed("K", shared, {"K"}, "lit-workflow:a", cols))
        filed = {"tags": [{"tag": "lit-workflow:a"}], "collections": ["C1", "USER"]}
        self.assertFalse(zot.trash_allowed("K", filed, {"K"}, "lit-workflow:a", cols))
        self.assertFalse(zot.trash_allowed("K", mine, set(), "lit-workflow:a", cols))
        body = zot.unlink_body({"collections": ["C1", "USER"], "tags": [{"tag": "lit-workflow:a"}, {"tag": "tier:core"},
                                {"tag": "lit-workflow:b"}, {"tag": "tier:related"}, {"tag": "seed:own"}]},
                               cols, {"lit-workflow:a", "tier:core"})
        self.assertEqual(body["collections"], ["USER"])
        self.assertEqual([t["tag"] for t in body["tags"]], ["lit-workflow:b", "tier:related", "seed:own"])

    def test_trash_flow_unlinks_item_used_by_another_project(self):  # review item 9 end to end
        fz = FakeZotero()
        with fz:
            self._plan_confirm(fz)
            zot.push(self.root)
            k = json.loads((self.root / "06_zotero" / "created.json").read_text())["ma2024segment"]
            fz.items[k]["data"]["tags"].append({"tag": "lit-workflow:other-project"})
            zot.zotero_trash(type("A", (), {"project": str(self.root), "keys": [], "all_project": True}))
        self.assertFalse(fz.items[k]["data"].get("deleted"))
        self.assertEqual([t["tag"] for t in fz.items[k]["data"]["tags"]], ["lit-workflow:other-project"])
        other = json.loads((self.root / "06_zotero" / "created.json").read_text())["other2020x"]
        self.assertEqual(fz.items[other]["data"].get("deleted"), 1)

    def test_plan_dedupes_same_doi(self):  # review item 11
        recs = json.loads((self.root / "04_library" / "records.json").read_text())
        recs[1]["doi"] = recs[0]["doi"]  # preprint mapped to the journal DOI
        (self.root / "04_library" / "records.json").write_text(json.dumps(recs))
        with FakeZotero():
            zot.zotero_plan(type("A", (), {"project": str(self.root)}))
        rows = read_csv(self.root / "06_zotero" / "push_plan.csv")
        self.assertEqual([r["key"] for r in rows], ["ma2024segment"])


class TestReading(unittest.TestCase):
    def test_parse_and_compare(self):
        d = Path(tempfile.mkdtemp())
        (d / "a.md").write_text("| Order | Paper | Group | Position (one line) | Why |\n|---|---|---|---|---|\n"
                                "| 1 | **P2** | G1 | base | direct |\n| 2 | P1 | G1 | x | y |\n| 3 | P3 | G2 | z | w |\n")
        (d / "b.md").write_text("Intro\n\n| Order | Paper | Group | Position | Why this place |\n|---|---|---|---|---|\n"
                                "| 1 | P1 | A | x | y |\n| 9 | P2 | B | base | later |\n")
        a, b = plan.parse_outline(d / "a.md"), plan.parse_outline(d / "b.md")
        self.assertEqual(a["P2"]["order"], 1)
        dis = plan.compare(a, b, n=1)
        kinds = {x["paper"]: x["kind"] for x in dis}
        # P2 is first for Claude, second for Gemini: top-1 membership differs; G1 ~ A by overlap, so B is another group
        self.assertEqual(set(kinds), {"P1", "P2", "P3"})
        self.assertIn("top 1: Claude only", kinds["P2"])
        self.assertNotIn("group", kinds["P2"])  # Gemini's B holds only Claude-G1 papers: a split, not a disagreement
        self.assertIn("missing from Gemini", kinds["P3"])

    def test_compare_top_n_and_group_split(self):
        # trial 2026-12-02: 38 of 66 papers counted as disagreements by an order gap >= 5; most were small shifts
        def outline(rows):
            return {p: {"order": i, "group": g, "position": "", "why": f"why {p}"} for i, (p, g) in enumerate(rows, 1)}
        a = outline([("P1", "G1"), ("P2", "G1"), ("P3", "G2"), ("P4", "G2"), ("P5", "G1"), ("P6", "G3"), ("P7", "G3"),
                     ("P8", "G3")])
        # Gemini: P1/P2 swapped and P5 moved down, all on the same side of the top 3 -> no disagreement;
        # Gemini splits G1 into X and Y -> not a disagreement; P6 leaves its G3 peers (W) for Gemini's G2 group (Z)
        b = outline([("P2", "X"), ("P1", "X"), ("P3", "Z"), ("P4", "Z"), ("P6", "Z"), ("P7", "W"), ("P8", "W"),
                     ("P5", "Y")])
        dis = {x["paper"]: x["kind"] for x in plan.compare(a, b, n=3)}
        self.assertEqual(set(dis), {"P6"})
        self.assertIn("group", dis["P6"])
        a2 = outline([("P1", "G1"), ("P2", "G1"), ("P3", "G1"), ("P4", "G1")])
        b2 = outline([("P4", "G1"), ("P1", "G1"), ("P2", "G1"), ("P3", "G1")])
        self.assertEqual({x["paper"] for x in plan.compare(a2, b2, n=2)}, {"P2", "P4"})

    def test_reading_plan_from_resolutions(self):
        # replaces the coordinator's scratchpad outline.py / plan.py (trial 2026-12-02)
        root = project_with_library("reading plan build test")
        d = root / "07_reading"
        d.mkdir(exist_ok=True)
        (d / "notes").mkdir(exist_ok=True)
        (d / "pack_map.json").write_text(json.dumps({"P1": "ma2024segment", "P2": "b", "P3": "c", "P4": "d"}))
        hdr = "| Order | Paper | Group | Position (one line) | Why this place |\n|---|---|---|---|---|\n"
        (d / "outline_claude.md").write_text("## Groups\n- G1 Clinical: anchors: P1, P2\n- G2 Methods: P3, P4\n\n" + hdr +
                                             "| 1 | P1 | G1 | a | c-why1 |\n| 2 | P2 | G1 | b | c-why2 |\n"
                                             "| 3 | P3 | G2 | c | c-why3 |\n| 4 | P4 | G2 | d | c-why4 |\n")
        (d / "outline_gemini.md").write_text(hdr + "| 1 | P4 | M | d | g-why4 |\n| 2 | P1 | C | a | g-why1 |\n"
                                             "| 3 | P2 | C | b | g-why2 |\n| 4 | P3 | M | c | g-why3 |\n")
        args = type("A", (), {"project": str(root)})
        import litwf.common.config as cfg
        saved = cfg.limits
        cfg.limits = lambda: {**saved(), "reading": {"compare_top_n": 2}}
        try:
            plan.reading_compare(args)
            txt = (d / "disagreements.md").read_text()
            self.assertIn("| P4 |", txt)
            self.assertIn("| Take | Reason |", txt)
            self.assertEqual(plan.reading_plan(args), 1)  # unresolved: refuses
            self.assertFalse({n: ok for n, ok, _ in gate.step7(root)}["every outline disagreement resolved"])
            txt = re.sub(r"(\| P4 \|.*)\| \| \|$", r"\1| gemini | read the method first (user) |", txt, flags=re.M)
            txt = re.sub(r"(\| P2 \|.*)\| \| \|$", r"\1| claude | coordinator |", txt, flags=re.M)
            (d / "disagreements.md").write_text(txt)
            self.assertTrue({n: ok for n, ok, _ in gate.step7(root)}["every outline disagreement resolved"])
            self.assertEqual(plan.reading_plan(args), 0)
            rows = json.loads((d / "reading_plan.json").read_text())
            # review v0.7.1: the Gemini outline changes after the rulings; a new disagreement (P3 now in Gemini's top
            # 2) must not slip through as 'mean' just because disagreements.md is resolved
            g_saved = (d / "outline_gemini.md").read_text()
            (d / "outline_gemini.md").write_text(hdr + "| 1 | P4 | M | d | g-why4 |\n| 2 | P3 | M | c | g-why3 |\n"
                                                 "| 3 | P1 | C | a | g-why1 |\n| 4 | P2 | C | b | g-why2 |\n")
            self.assertFalse({n: ok for n, ok, _ in gate.step7(root)}["every outline disagreement resolved"])
            self.assertEqual(plan.reading_plan(args), 1)
            plan.reading_compare(args)
            new = (d / "disagreements_new.md").read_text()
            self.assertIn("| P3 |", new)
            self.assertFalse({n: ok for n, ok, _ in gate.step7(root)}["every outline disagreement resolved"])
            new = re.sub(r"(\| P3 \|.*)\| \| \|$", r"\1| mean | coordinator |", new, flags=re.M)
            new = re.sub(r"(\| P\d \|.*)\| \| \|$", r"\1| claude | coordinator |", new, flags=re.M)
            (d / "disagreements_new.md").write_text(new)
            self.assertTrue({n: ok for n, ok, _ in gate.step7(root)}["every outline disagreement resolved"])
            self.assertEqual(plan.reading_plan(args), 0)
            (d / "outline_gemini.md").write_text(g_saved)
            (d / "disagreements_new.md").unlink()
        finally:
            cfg.limits = saved
        self.assertEqual([r["paper"] for r in rows], ["P4", "P1", "P2", "P3"])
        self.assertEqual(rows[0]["group"], "G2")  # Gemini's group M maps back to Claude's G2
        self.assertIn("read the method first", rows[0]["why"])
        plan_md = (d / "reading_plan.md").read_text()
        self.assertIn("G1 Clinical: anchors: P1, P2", plan_md)
        self.assertIn("ma2024segment", plan_md)
        self.assertTrue({n: ok for n, ok, _ in gate.step7(root)}["reading plan orders every pack paper"])

    def test_legacy_resolutions(self):
        d = Path(tempfile.mkdtemp())
        (d / "dis.md").write_text("## Disagreements\n\n- P3 (order differs by 7): x\n  Resolution: Claude's place taken "
                                  "(final #7): reason\n- P8 (order): y\n  Resolution: Gemini's place taken\n"
                                  "- P9 (order): z Resolution: minor ordering difference; mean of the two ranks\n\n## Pattern\n")
        res = plan.resolutions(d / "dis.md")
        self.assertEqual(res["P3"]["take"], "place")
        self.assertEqual(res["P3"]["place"], 7)
        self.assertEqual((res["P8"]["take"], res["P9"]["take"]), ("gemini", "mean"))
        self.assertEqual(plan.listed(d / "dis.md"), {"P3", "P8", "P9"})

    def test_pack(self):
        root = project_with_library("reading pack test")
        plan.reading_pack(type("A", (), {"project": str(root)}))
        txt = (root / "07_reading" / "pack.md").read_text()
        self.assertIn("| P1 | core | Segment anything in medical images", txt)
        self.assertNotIn("Other paper", txt)
        self.assertEqual(json.loads((root / "07_reading" / "pack_map.json").read_text()), {"P1": "ma2024segment"})
        prompt = (root / "07_reading" / "gemini_prompt.md").read_text()
        self.assertIn("Order | Paper | Group", prompt)
        # trial 2026-12-02: additions came back as a list that gemini-claims cannot parse; the prompt asks for its table
        from litwf.scoping import audit
        hdr = "| # | Full title | First author | Year | DOI | PMID | arXiv |"
        self.assertIn(hdr, prompt)
        d = Path(tempfile.mkdtemp())
        (d / "ans.md").write_text("| Order | Paper | Group | Position | Why |\n|---|---|---|---|---|\n| 1 | P1 | G | x | y |\n\n"
                                  "## Suggested additions\n\n" + hdr + "\n|---|---|---|---|---|---|---|\n"
                                  "| 1 | nnU-Net: a self-configuring method | Fabian Isensee | 2021 | 10.1038/s41592-020-01008-z | | |\n")
        audit.gemini_claims(type("A", (), {"answer": str(d / "ans.md"), "out": str(d / "c.json"), "source": "S7"}))
        claims = json.loads((d / "c.json").read_text())
        self.assertEqual([(c["claimed_title"][:7], c.get("doi")) for c in claims],
                         [("nnU-Net", "10.1038/s41592-020-01008-z")])


class TestGates567(unittest.TestCase):
    def test_gates(self):
        root = project_with_library("gates 567 test")
        r5 = {n: ok for n, ok, _ in gate.step5(root)}
        self.assertTrue(r5["every paper has a tier, a reason and its rules"])
        self.assertFalse(r5["every borderline / gap-conflict paper ruled by you"])
        self.assertFalse(r5["gap_table.md with 10-20 core papers"])
        self.assertFalse(r5["decisions.csv covers the library (same keys)"])  # review item 5: no papers.csv
        with open(root / "04_library" / "papers.csv", "w", newline="") as f:
            f.write("key,status\nma2024segment,ok\nother2020x,ok\nthird,ok\n")
        self.assertFalse({n: ok for n, ok, _ in gate.step5(root)}["decisions.csv covers the library (same keys)"])
        with open(root / "04_library" / "papers.csv", "w", newline="") as f:
            f.write("key,status\nma2024segment,ok\nother2020x,ok\n")
        self.assertTrue({n: ok for n, ok, _ in gate.step5(root)}["decisions.csv covers the library (same keys)"])
        name = "every identifier in gap.md, the protocol and gap_table.md is in papers.csv or a passed audit"
        (root / "00_protocol" / "gap.md").write_text("Revised gap: nesting cost (DOI 10.1038/nn.3648).")
        det = {n: (ok, d) for n, ok, d in gate.step5(root)}[name]
        self.assertEqual((det[0], "doi:10.1038/nn.3648" in det[1]), (False, True))
        (root / "00_protocol" / "gap.md").write_text("Revised gap, no identifiers.")
        self.assertTrue({n: ok for n, ok, _ in gate.step5(root)}[name])
        # step 6 (review items 4 and 6)
        z = root / "06_zotero"
        z.mkdir(exist_ok=True)
        (z / "push_plan.csv").write_text("key,title,tier,action,zotero_key,doi,arxiv,pmid,tags\nma2024segment,T,core,create,,,,,x\n")
        fp = zot.fingerprint(z / "push_plan.csv")
        state.decide(root, "push_plan_confirmed", "0000000000")  # an older plan
        r6 = {n: ok for n, ok, _ in gate.step6(root)}
        self.assertFalse(r6["current push plan confirmed by you (fingerprint)"])
        state.decide(root, "push_plan_confirmed", fp)
        self.assertTrue({n: ok for n, ok, _ in gate.step6(root)}["current push plan confirmed by you (fingerprint)"])
        (z / "push_failed.csv").write_text("key\n")
        res = {"fingerprint": fp, "pushed": {"core": ["K1"]}, "read_back": {"core": ["OLD1"]}}
        (z / "push_result.json").write_text(json.dumps(res))  # same count, but the written key is not there
        self.assertFalse({n: ok for n, ok, _ in gate.step6(root)}["every written item read back in its sub-collection"])
        res["read_back"]["core"].append("K1")
        (z / "push_result.json").write_text(json.dumps(res))
        self.assertTrue({n: ok for n, ok, _ in gate.step6(root)}["every written item read back in its sub-collection"])
        d = root / "07_reading"
        d.mkdir(exist_ok=True)
        (d / "disagreements.md").write_text("## Disagreements\n\n- P2 (order): Claude 1 | Gemini 9 Resolution: keep 1\n"
                                            "- P3 (missing)\n")
        r7 = {n: ok for n, ok, _ in gate.step7(root)}
        self.assertFalse(r7["every outline disagreement resolved"])
        # a resolution on the bullet's indented continuation line counts
        (d / "disagreements.md").write_text("## Disagreements\n\n- P2 (order): Claude 1 | Gemini 9\n"
                                            "  Resolution: keep 1\n- P3 (missing)\n  Resolution: added\n")
        self.assertTrue({n: ok for n, ok, _ in gate.step7(root)}["every outline disagreement resolved"])


if __name__ == "__main__":
    unittest.main()
