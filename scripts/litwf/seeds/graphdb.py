"""Citation graph store (SQLite, stdlib only): 02_seeds/cache/graph.db, 03_network/graph_expanded.db.

Nodes (`works`) merge across versions: records merge if any identifier (OpenAlex, DOI, PMID, PMCID, arXiv,
S2) is shared, otherwise if "normalised title + first-author surname + year +-1" is the same. So arXiv,
conference and journal versions become one node and their edges are united.

Stub nodes (stub=1) are references or citers we know only by an identifier; they count for co-citation and
coupling but not toward the node cap. Edges keep their source (openalex / s2 / icite / opencitations).
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import sqlite3
import unicodedata
from pathlib import Path

ID_KINDS = ("openalex", "doi", "pmid", "pmcid", "arxiv", "s2")
FIELDS = ("title", "year", "venue", "type", "cited_by", "first_author", "authors", "abstract", "rcr",
          "oa_url", "publisher_ids", "bio_share")

SCHEMA = """
CREATE TABLE IF NOT EXISTS works (
  id TEXT PRIMARY KEY, openalex TEXT, doi TEXT, pmid TEXT, pmcid TEXT, arxiv TEXT, s2 TEXT,
  title TEXT, year INTEGER, venue TEXT, type TEXT, cited_by INTEGER, first_author TEXT, authors TEXT,
  abstract TEXT, rcr REAL, oa_url TEXT, publisher_ids TEXT, bio_share REAL,
  stub INTEGER DEFAULT 1, refs_known INTEGER DEFAULT 0, citers_known INTEGER DEFAULT 0,
  hop INTEGER, anchor INTEGER DEFAULT 0, round INTEGER DEFAULT 1, origin TEXT, seq INTEGER
);
CREATE TABLE IF NOT EXISTS aliases (key TEXT PRIMARY KEY, id TEXT);
CREATE TABLE IF NOT EXISTS titlekeys (tkey TEXT, year INTEGER, id TEXT);
CREATE INDEX IF NOT EXISTS ix_tk ON titlekeys(tkey);
CREATE TABLE IF NOT EXISTS edges (citing TEXT, cited TEXT, source TEXT, PRIMARY KEY (citing, cited, source));
CREATE INDEX IF NOT EXISTS ix_cited ON edges(cited);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


def norm_title(t: str | None) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t.lower()).split())


def surname(name: str | None) -> str:
    name = (name or "").strip()
    if "," in name:
        name = name.split(",", 1)[0]
    else:
        parts = name.split()
        name = parts[-1] if parts else ""
    return norm_title(name).replace(" ", "")


def title_key(title: str | None, first_author: str | None) -> str | None:
    nt = norm_title(title)
    if len(nt) < 12:
        return None
    return f"{nt}|{surname(first_author)}"


def norm_id(kind: str, v) -> str | None:
    if v in (None, ""):
        return None
    v = str(v).strip()
    if kind == "openalex":
        v = v.rsplit("/", 1)[-1].upper()
        return v if re.fullmatch(r"W\d+", v) else None
    if kind == "doi":
        v = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", v, flags=re.I).lower()
        if v.startswith("10.48550/arxiv."):
            return None  # arXiv DOIs are stored as arxiv ids
        return v if v.startswith("10.") else None
    if kind == "pmid":
        v = re.sub(r"\D", "", v.rsplit("/", 1)[-1])
        return v or None
    if kind == "pmcid":
        v = v.rsplit("/", 1)[-1].upper()
        return v if v.startswith("PMC") else None
    if kind == "arxiv":
        v = re.sub(r"^(arxiv:|https?://arxiv\.org/(abs|pdf)/|10\.48550/arxiv\.)", "", v, flags=re.I)
        return re.sub(r"v\d+$", "", v.replace(".pdf", "")) or None
    if kind == "s2":
        return v.lower() if re.fullmatch(r"[0-9a-fA-F]{40}", v) else None
    return None


def rec_ids(rec: dict) -> dict[str, str]:
    """Normalised identifiers of a record; arXiv DOIs move to `arxiv`."""
    out = {}
    raw = rec.get("ids") or {}
    for k in ID_KINDS:
        v = norm_id(k, raw.get(k) or rec.get(k))
        if v:
            out[k] = v
    d = str(raw.get("doi") or rec.get("doi") or "").lower()
    if "10.48550/arxiv." in d and "arxiv" not in out:
        out["arxiv"] = d.split("arxiv.", 1)[1]
    return out


def _future_fix(cur, new) -> bool:
    """A stored future year (e.g. OpenAlex issue year 2027 for a 2026 paper) yields to a non-future year from
    another source that is at most one year earlier."""
    try:
        cur, new = int(cur), int(new)
    except (TypeError, ValueError):
        return False
    this = _dt.date.today().year
    return cur > this >= new >= cur - 1


class Graph:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(works)")}
        if "bio_share" not in cols:  # graphs built before v0.6.0
            self.con.execute("ALTER TABLE works ADD COLUMN bio_share REAL")
        self._seq = (self.con.execute("SELECT MAX(seq) FROM works").fetchone()[0] or 0)

    # ------------------------------------------------------------ meta
    def get_meta(self, k: str, default=None):
        row = self.con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, k: str, v) -> None:
        self.con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, json.dumps(v)))

    def commit(self) -> None:
        self.con.commit()

    def close(self) -> None:
        self.con.commit()
        self.con.close()

    # ------------------------------------------------------------ lookup
    def find(self, ids: dict[str, str]) -> list[str]:
        found = []
        for k, v in ids.items():
            row = self.con.execute("SELECT id FROM aliases WHERE key=?", (f"{k}:{v}",)).fetchone()
            if row and row[0] not in found:
                found.append(row[0])
        return found

    def find_title(self, title: str | None, first_author: str | None, year) -> str | None:
        tk = title_key(title, first_author)
        if not tk:
            return None
        nt, sn = tk.split("|", 1)
        if sn and len(nt) >= 30:
            rows = self.con.execute("SELECT id, year, tkey FROM titlekeys WHERE tkey=? OR tkey=?", (tk, nt + "|")).fetchall()
        elif len(nt) >= 30:  # no first author on this record: a long title + year is enough
            rows = self.con.execute("SELECT id, year, tkey FROM titlekeys WHERE tkey LIKE ?", (nt + "|%",)).fetchall()
        else:
            rows = self.con.execute("SELECT id, year, tkey FROM titlekeys WHERE tkey=?", (tk,)).fetchall()
        for row in rows:
            if year is None or row["year"] is None or abs(int(row["year"]) - int(year)) <= 1:
                return row["id"]
        return None

    def node(self, nid: str) -> sqlite3.Row | None:
        return self.con.execute("SELECT * FROM works WHERE id=?", (nid,)).fetchone()

    def resolve(self, kind: str, value: str) -> str | None:
        v = norm_id(kind, value)
        if not v:
            return None
        row = self.con.execute("SELECT id FROM aliases WHERE key=?", (f"{kind}:{v}",)).fetchone()
        return row[0] if row else None

    # ------------------------------------------------------------ write
    def _new_id(self, ids: dict[str, str]) -> str:
        for k in ("openalex", "s2", "doi", "pmid", "arxiv", "pmcid"):
            if k in ids:
                nid = ids[k] if k == "openalex" else f"{k}:{ids[k]}"
                if not self.node(nid):
                    return nid
        self._seq += 1
        return f"n:{self._seq}"

    def _merge_into(self, keep: str, drop: str) -> None:
        if keep == drop:
            return
        a, b = self.node(keep), self.node(drop)
        if a is None or b is None:
            return
        upd = {}
        for k in ID_KINDS + FIELDS:
            if a[k] in (None, "") and b[k] not in (None, ""):
                upd[k] = b[k]
        for k in ("anchor", "refs_known", "citers_known"):
            if (b[k] or 0) > (a[k] or 0):
                upd[k] = b[k]
        if not b["stub"]:
            upd["stub"] = 0
        if b["hop"] is not None and (a["hop"] is None or b["hop"] < a["hop"]):
            upd["hop"] = b["hop"]
        if upd:
            self.con.execute(f"UPDATE works SET {', '.join(f'{k}=?' for k in upd)} WHERE id=?", (*upd.values(), keep))
        for col, other in (("citing", "cited"), ("cited", "citing")):
            for row in self.con.execute(f"SELECT {other}, source FROM edges WHERE {col}=?", (drop,)).fetchall():
                o = keep if row[0] == drop else row[0]
                if o != keep:
                    pair = (keep, o) if col == "citing" else (o, keep)
                    self.con.execute("INSERT OR IGNORE INTO edges VALUES (?,?,?)", (*pair, row[1]))
            self.con.execute(f"DELETE FROM edges WHERE {col}=?", (drop,))
        self.con.execute("UPDATE aliases SET id=? WHERE id=?", (keep, drop))
        self.con.execute("UPDATE titlekeys SET id=? WHERE id=?", (keep, drop))
        self.con.execute("DELETE FROM works WHERE id=?", (drop,))

    def upsert(self, rec: dict, *, stub: bool | None = None, hop: int | None = None, origin: str = "",
               anchor: bool = False, round_: int = 1) -> str:
        """Insert or merge a record; returns the node id.

        rec: {"ids": {...} or flat ids, "title", "year", "venue", "type", "cited_by", "first_author", "authors"
              (list), "abstract", "rcr", "oa_url"}. stub defaults to "no title".
        """
        ids = rec_ids(rec)
        stub = (not rec.get("title")) if stub is None else stub
        hits = self.find(ids)
        if not hits and rec.get("title"):
            t = self.find_title(rec.get("title"), rec.get("first_author"), rec.get("year"))
            if t:
                hits = [t]
        if hits:
            nid = hits[0]
            for other in hits[1:]:
                self._merge_into(nid, other)
        else:
            nid = self._new_id(ids)
            self._seq += 1
            self.con.execute("INSERT INTO works (id, stub, hop, origin, round, seq) VALUES (?,?,?,?,?,?)",
                             (nid, 1, hop, origin, round_, self._seq))
        cur = self.node(nid)
        upd = {}
        for k, v in ids.items():
            if not cur[k]:
                upd[k] = v
        for k in FIELDS:
            v = rec.get(k)
            if k == "authors" and isinstance(v, list):
                v = json.dumps(v[:50], ensure_ascii=False)
            if v in (None, "", []):
                continue
            if cur[k] in (None, "") or (k in ("cited_by",) and (v or 0) > (cur[k] or 0)) or \
                    (k == "abstract" and len(str(v)) > len(cur[k] or "")) or \
                    (k == "year" and _future_fix(cur[k], v)):
                upd[k] = v
        if not stub and cur["stub"]:
            upd["stub"] = 0
        if hop is not None and (cur["hop"] is None or hop < cur["hop"]):
            upd["hop"] = hop
        if anchor and not cur["anchor"]:
            upd["anchor"] = 1
        if upd:
            self.con.execute(f"UPDATE works SET {', '.join(f'{k}=?' for k in upd)} WHERE id=?", (*upd.values(), nid))
        for k, v in ids.items():
            self.con.execute("INSERT OR IGNORE INTO aliases VALUES (?,?)", (f"{k}:{v}", nid))
        title = rec.get("title") or cur["title"]
        tk = title_key(title, rec.get("first_author") or cur["first_author"])
        if tk and not self.con.execute("SELECT 1 FROM titlekeys WHERE tkey=? AND id=?", (tk, nid)).fetchone():
            self.con.execute("INSERT INTO titlekeys VALUES (?,?,?)", (tk, rec.get("year") or cur["year"], nid))
        return nid

    def mark(self, nid: str, **cols) -> None:
        self.con.execute(f"UPDATE works SET {', '.join(f'{k}=?' for k in cols)} WHERE id=?", (*cols.values(), nid))

    def edge(self, citing: str, cited: str, source: str) -> None:
        if citing != cited:
            self.con.execute("INSERT OR IGNORE INTO edges VALUES (?,?,?)", (citing, cited, source))

    # ------------------------------------------------------------ read
    def n_nodes(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM works WHERE stub=0").fetchone()[0]

    def n_edges(self) -> int:
        return self.con.execute("SELECT COUNT(DISTINCT citing || '>' || cited) FROM edges").fetchone()[0]

    def future_years(self) -> list[tuple[str, int]]:
        """Non-stub papers whose year is still later than this year (flag them; no source gave a plausible year)."""
        this = _dt.date.today().year
        return [(r[0], r[1]) for r in self.con.execute(
            "SELECT id, year FROM works WHERE stub=0 AND year > ?", (this,)).fetchall()]

    def anchors(self) -> list[str]:
        return [r[0] for r in self.con.execute("SELECT id FROM works WHERE anchor=1 ORDER BY seq")]

    def works(self, where: str = "stub=0", params: tuple = ()) -> list[sqlite3.Row]:
        return self.con.execute(f"SELECT * FROM works WHERE {where}", params).fetchall()

    def refs(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for c, d in self.con.execute("SELECT DISTINCT citing, cited FROM edges"):
            out.setdefault(c, set()).add(d)
        return out

    def citers(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for c, d in self.con.execute("SELECT DISTINCT citing, cited FROM edges"):
            out.setdefault(d, set()).add(c)
        return out

    def edge_sources(self) -> dict[tuple[str, str], set[str]]:
        out: dict[tuple[str, str], set[str]] = {}
        for c, d, s in self.con.execute("SELECT citing, cited, source FROM edges"):
            out.setdefault((c, d), set()).add(s)
        return out

    def ident(self, row) -> str:
        """Best printable identifier of a node."""
        for k, p in (("doi", "DOI: "), ("pmid", "PMID: "), ("arxiv", "arXiv: "), ("openalex", "OpenAlex: ")):
            if row[k]:
                return p + row[k]
        return row["id"]
