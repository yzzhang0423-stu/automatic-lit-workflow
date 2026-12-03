"""Step 2 S3 (coarse screening) and S5 (field extraction): batch files for the Haiku agents, merge, checks.

Subagents never call APIs: they read the batch files written here (titles, abstracts, open full-text excerpts
from the cache) and write JSONL next to them.

    litwf screen-batches <project>            S3: union of ranks_A/B/C -> 02_seeds/batches/screen_NNN.json
    litwf screen-merge <project>              S3: merge screen_NNN.jsonl -> screen.jsonl + spotcheck.csv (10 %)
    litwf screen-agree <project>              S3: disagreement rate of the filled spotcheck.csv
    litwf extract-batches <project> [--top N] S5: top papers with score >= 2 -> batches/extract_NNN.json
    litwf extract-merge <project>             S5: merge extract_NNN.jsonl -> extract.jsonl (quote in source, value
                                              supported by its quote; failures -> extract_review.csv)
    litwf fulltext <project> --ids ...        open full text (Europe PMC XML / arXiv HTML) -> 02_seeds/fulltext/
"""
from __future__ import annotations

import csv
import html
import json
import random
import re
from pathlib import Path

from ..common import config, fetch, ledger, state
from . import providers as pv
from . import tracks
from .graphdb import Graph

FIELDS = ["task", "modality", "method", "dataset", "metric", "result", "code_link", "data_link", "limitations"]
# protocol field names (00_protocol/fields.md) that mean one of the fixed FIELDS
FIELD_ALIASES = {"metrics": "metric", "main_result": "result", "results": "result", "code_public": "code_link",
                 "code": "code_link", "data_public": "data_link", "data": "data_link", "datasets": "dataset",
                 "limitation": "limitations", "methods": "method", "tasks": "task"}


def protocol_fields(text: str) -> list[str]:
    """Extra extraction fields from the protocol's fields.md table: every row whose name is not one of
    the fixed FIELDS (or an alias of one), as a snake_case key, in table order."""
    out = []
    for ln in (text or "").splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")] if ln.strip().startswith("|") else []
        if len(cells) < 2 or not cells[0] or cells[0].lower() == "field" or set(cells[0]) <= set("-: "):
            continue
        key = re.sub(r"[^a-z0-9]+", "_", cells[0].lower()).strip("_")
        if key and key not in FIELDS and FIELD_ALIASES.get(key) not in FIELDS and key not in out:
            out.append(key)
    return out


def _seeds(root: Path) -> Path:
    return root / "02_seeds"


def _graph(root: Path) -> Graph:
    return Graph(_seeds(root) / "cache" / "graph.db")


def candidates(root: Path) -> list[dict]:
    """Union of the three rank tables, each paper with its best track and percentile."""
    best: dict[str, dict] = {}
    for t in ("A", "B", "C"):
        for r in tracks.read_ranks(_seeds(root), t):
            s = float(r["score"])
            cur = best.get(r["id"])
            if cur is None or s > cur["score"]:
                best[r["id"]] = {"id": r["id"], "track": t, "score": s, "tracks": (cur or {}).get("tracks", []) + [t]}
            else:
                cur["tracks"].append(t)
    return sorted(best.values(), key=lambda x: -x["score"])


def fill_abstracts(g: Graph, nids: list[str]) -> int:
    """Fetch missing abstracts: OpenAlex (inverted index), then S2 batch, then PubMed efetch."""
    need = [k for k in nids if not (g.node(k)["abstract"] or "").strip()]
    n = 0
    oa = [g.node(k)["openalex"] for k in need if g.node(k)["openalex"]]
    if oa and pv.available("openalex"):
        try:
            got = pv.oa_abstracts(oa)
            for k in need:
                w = g.node(k)["openalex"]
                if w in got:
                    g.mark(k, abstract=got[w])
                    n += 1
        except (fetch.SourceUnavailable, fetch.BudgetPause):
            pass
    need = [k for k in need if not (g.node(k)["abstract"] or "").strip()]
    keys = {pv.s2_key({c: g.node(k)[c] for c in ("s2", "doi", "arxiv", "pmid")}): k for k in need}
    keys.pop(None, None)
    if keys and pv.available("s2"):
        try:
            res = fetch.post_json("s2", "/paper/batch", {"ids": list(keys)}, {"fields": "externalIds,abstract"})
            for key, p in zip(list(keys), res):
                if p and p.get("abstract"):
                    g.mark(keys[key], abstract=p["abstract"])
                    n += 1
        except fetch.SourceUnavailable:
            pass
    need = [k for k in need if not (g.node(k)["abstract"] or "").strip() and g.node(k)["pmid"]]
    if need:
        try:
            txt = fetch.request("pubmed", "/efetch.fcgi", {"db": "pubmed", "id": ",".join(g.node(k)["pmid"] for k in need),
                                                           "rettype": "abstract", "retmode": "xml"})
            for art in re.findall(r"<PubmedArticle>.*?</PubmedArticle>", txt, re.S):
                pm = re.search(r"<PMID[^>]*>(\d+)</PMID>", art)
                ab = " ".join(re.sub(r"<[^>]+>", "", x) for x in re.findall(r"<AbstractText[^>]*>(.*?)</AbstractText>", art, re.S))
                k = next((k for k in need if pm and g.node(k)["pmid"] == pm.group(1)), None)
                if k and ab.strip():
                    g.mark(k, abstract=html.unescape(ab.strip()))
                    n += 1
        except fetch.SourceUnavailable:
            pass
    g.commit()
    return n


def paper_card(g: Graph, k: str, extra: dict | None = None) -> dict:
    r = g.node(k)
    card = {"id": k, "identifier": g.ident(r), "title": r["title"], "year": r["year"], "venue": r["venue"],
            "type": r["type"], "abstract": (r["abstract"] or "")[:3000] or "(no abstract available)"}
    card.update(extra or {})
    return card


def _protocol(root: Path, name: str) -> str:
    p = root / "00_protocol" / name
    return p.read_text(encoding="utf-8") if p.exists() else ""


def screen_batches(args) -> int:
    root = state.project_dir(args.project)
    lim = config.limits()["seeds"]
    done = set(screen_scores(root))  # papers already screened keep their score (new candidates only)
    cand = [c for c in candidates(root) if c["id"] not in done]
    g = _graph(root)
    n_abs = fill_abstracts(g, [c["id"] for c in cand])
    bdir = _seeds(root) / "batches"
    bdir.mkdir(exist_ok=True)
    start = max([int(f.stem.split("_")[1]) for f in bdir.glob("screen_*.json")] or [0])
    size = lim["screen_batch"]
    files = []
    for i in range(0, len(cand), size):
        papers = [paper_card(g, c["id"], {"track": c["track"]}) for c in cand[i:i + size]]
        f = bdir / f"screen_{start + i // size + 1:03d}.json"
        f.write_text(json.dumps({"criteria": _protocol(root, "criteria.md"), "question": _protocol(root, "question.md"),
                                 "output": str(f.with_suffix(".jsonl")), "papers": papers}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
        files.append(f)
    g.close()
    no_abs = sum(1 for f in files for p in json.loads(f.read_text())["papers"] if p["abstract"].startswith("(no abstract"))
    ledger.log(root, "S3 screen batches", [f"{len(cand)} candidates in {len(files)} batches, abstracts fetched {n_abs}, "
                                           f"without abstract {no_abs}"])
    ledger.record_spend(root, "S3 screen batches", fetch.spend())
    print(f"{len(cand)} new candidates ({len(done)} already screened), {len(files)} batches of <= {size} "
          f"({no_abs} without abstract):")
    for f in files:
        print(f"  {f}")
    return 0


def _read_jsonl(p: Path) -> list[dict]:
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        ln = ln.strip().rstrip(",")
        if not ln or ln.startswith("```"):
            continue
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return out


def merge_screen(root: Path, seed: int = 7) -> dict:
    lim = config.limits()["seeds"]
    bdir = _seeds(root) / "batches"
    want, got, problems = {}, dict(screen_scores(root)), []
    for f in sorted(bdir.glob("screen_*.json")):
        for p in json.loads(f.read_text(encoding="utf-8"))["papers"]:
            want[p["id"]] = (f.name, p)
        out = f.with_suffix(".jsonl")
        if not out.exists():
            problems.append(f"{out.name} missing")
            continue
        for r in _read_jsonl(out):
            try:
                sc = int(r.get("score"))
            except (TypeError, ValueError):
                problems.append(f"{out.name}: bad score for {r.get('id')}")
                continue
            if r.get("id") in want and 0 <= sc <= 3 and str(r.get("reason", "")).strip():
                got[r["id"]] = {"id": r["id"], "score": sc, "reason": str(r["reason"]).strip()[:300]}
            else:
                problems.append(f"{out.name}: invalid row {str(r)[:80]}")
    missing = [k for k in want if k not in got]
    rows = [got[k] for k in want if k in got]
    with open(_seeds(root) / "screen.jsonl", "w", encoding="utf-8") as fo:
        for r in rows:
            fo.write(json.dumps(r, ensure_ascii=False) + "\n")
    rnd = random.Random(seed)
    k = max(1, round(len(rows) * lim["spotcheck_share"])) if rows else 0
    sp = _seeds(root) / "spotcheck.csv"
    old = {}
    if sp.exists():
        with open(sp, encoding="utf-8") as f:
            old = {r["id"]: r for r in csv.DictReader(f)}
    # keep an existing sample (and the coordinator's scores); top it up from papers not yet sampled
    sample = [r for r in rows if r["id"] in old]
    rest = [r for r in rows if r["id"] not in old]
    if len(sample) < k and rest:
        sample += rnd.sample(rest, min(k - len(sample), len(rest)))
    with open(sp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "title", "haiku_score", "haiku_reason", "coordinator_score", "note"])
        for r in sample:
            o = old.get(r["id"], {})
            w.writerow([r["id"], want[r["id"]][1]["title"], r["score"], r["reason"], o.get("coordinator_score", ""),
                        o.get("note", "")])
    dist = {s: sum(1 for r in rows if r["score"] == s) for s in range(4)}
    return {"screened": len(rows), "expected": len(want), "missing": missing, "problems": problems[:20],
            "scores": dist, "spotcheck": len(sample)}


def screen_merge(args) -> int:
    root = state.project_dir(args.project)
    rep = merge_screen(root)
    ledger.log(root, "S3 screen merged", [json.dumps({k: v for k, v in rep.items() if k != "problems"})])
    print(json.dumps(rep, ensure_ascii=False))
    if rep["missing"]:
        print(f"MISSING scores for {len(rep['missing'])} papers: rerun their batches.")
    print("Next: re-score every row of 02_seeds/spotcheck.csv yourself (column coordinator_score, 0-3), "
          "then `litwf screen-agree`.")
    return 0


def agreement(root: Path) -> dict:
    sp = _seeds(root) / "spotcheck.csv"
    if not sp.exists():
        return {"filled": 0, "total": 0, "disagreement": None}
    with open(sp, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    filled = [r for r in rows if str(r.get("coordinator_score", "")).strip() != ""]
    # disagreement = the two scores fall on different sides of "relevant" (>= 2), or differ by 2 or more
    dis = [r for r in filled if (int(r["haiku_score"]) >= 2) != (int(r["coordinator_score"]) >= 2)
           or abs(int(r["haiku_score"]) - int(r["coordinator_score"])) >= 2]
    return {"filled": len(filled), "total": len(rows),
            "disagreement": round(len(dis) / len(filled), 3) if filled else None,
            "disagreeing_ids": [r["id"] for r in dis]}


def screen_agree(args) -> int:
    root = state.project_dir(args.project)
    rep = agreement(root)
    lim = config.limits()["seeds"]["spotcheck_max_disagreement"]
    ledger.log(root, "S3 spot-check", [json.dumps(rep)])
    print(json.dumps(rep))
    if rep["disagreement"] is not None and rep["filled"] == rep["total"]:
        print("OK" if rep["disagreement"] <= lim else
              f"Disagreement above {lim:.0%}: tighten criteria.md (inclusion/exclusion wording) and rerun S3.")
    else:
        print("Fill coordinator_score for every row first.")
    return 0


def screen_scores(root: Path) -> dict[str, dict]:
    p = _seeds(root) / "screen.jsonl"
    return {r["id"]: r for r in _read_jsonl(p)} if p.exists() else {}


def extract_set(root: Path, top: int) -> list[dict]:
    sc = screen_scores(root)
    cand = [c for c in candidates(root) if sc.get(c["id"], {}).get("score", 0) >= 2]
    cand.sort(key=lambda c: (-sc[c["id"]]["score"], -c["score"]))
    return cand[:top]


def extract_batches(args) -> int:
    root = state.project_dir(args.project)
    lim = config.limits()["seeds"]
    sel = extract_set(root, args.top or lim["extract_top_n"])
    g = _graph(root)
    bdir = _seeds(root) / "batches"
    bdir.mkdir(exist_ok=True)
    for old in bdir.glob("extract_*.json"):
        old.unlink()
    ft = _seeds(root) / "fulltext"
    size = lim["extract_batch"]
    proto = _protocol(root, "fields.md")
    fields = FIELDS + protocol_fields(proto)  # fixed fields (used downstream) + the protocol's own fields
    files = []
    for i in range(0, len(sel), size):
        papers = []
        for c in sel[i:i + size]:
            txt = ft / f"{_safe(c['id'])}.txt"
            papers.append(paper_card(g, c["id"], {"track": c["track"],
                                                  "fulltext_file": str(txt) if txt.exists() else None}))
        f = bdir / f"extract_{i // size + 1:03d}.json"
        f.write_text(json.dumps({"fields": fields, "fields_protocol": proto, "quote_rules": QUOTE_RULES,
                                 "output": str(f.with_suffix(".jsonl")), "papers": papers}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
        files.append(f)
    g.close()
    print(f"{len(sel)} papers for extraction in {len(files)} batches of <= {size}; fields: {', '.join(fields)}")
    for f in files:
        print(f"  {f}")
    return 0


def _norm_ws(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).split())


REVIEW_FIELDS = ["id", "field", "value", "quote", "status", "reason", "ruling", "note"]
QUOTE_SEP = " [...] "
MAX_QUOTES = 3
QUOTE_RULES = (f"`quote` is one verbatim sentence or a list of up to {MAX_QUOTES} verbatim sentences (each at most 40 "
               "words, copied character for character from the abstract or the full-text file). Together the quotes "
               "must contain every number (with its unit), every name (acronym, method, dataset, device, URL) and "
               "every protocol category in `value`. When a value draws on several sentences, quote each of them; "
               "when a detail has no quotable sentence, leave it out of `value`. Never add facts the quotes do not "
               "state.")


def _local_fulltext(root: Path, stored: str | None) -> Path | None:
    """The full-text file of a batch paper inside THIS project. Batch files store absolute paths for the agents; when
    a project folder was copied or moved, the stored path points at the old folder, so the file of the same name
    in this project's 02_seeds/fulltext is used instead (never a file outside the project)."""
    if not stored:
        return None
    own = _seeds(root) / "fulltext" / Path(stored).name
    if own.exists():
        return own
    p = Path(stored)
    return p if p.exists() and root.resolve() in p.resolve().parents else None


def _quotes(v) -> list[str]:
    """The quote(s) of one extracted field: a string or a list of strings (trial follow-up: values that summarise
    several sentences were flagged because only one sentence could be quoted). Empty entries are dropped; more than
    MAX_QUOTES are cut, so a value cannot be backed by quoting the whole paper."""
    q = v.get("quote") if isinstance(v, dict) else v
    if q is None:
        q = v.get("quotes") if isinstance(v, dict) else None
    items = q if isinstance(q, list) else [q]
    out = [str(x).strip() for x in items if str(x or "").strip()]
    return list(dict.fromkeys(out))[:MAX_QUOTES]


def _review_key(r: dict) -> tuple[str, str, str, str]:
    """A ruling belongs to one value AND the quote it was judged against (review v0.7.1: an accept carried over to a
    rerun's different quote)."""
    return r["id"], r["field"], _norm_ws(r["value"]), _norm_ws(r.get("quote", ""))


def read_review(root: Path) -> list[dict]:
    p = _seeds(root) / "extract_review.csv"
    if not p.exists():
        return []
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _field_categories(fields_md: str, keys: list[str]) -> dict[str, list[str]]:
    """Option lists of the protocol's categorical fields, keyed by the batch's field names (aliases resolved)."""
    from .support import protocol_categories
    cats = protocol_categories(fields_md)
    out = {}
    for k, opts in cats.items():
        key = FIELD_ALIASES.get(k, k)
        if key in keys:
            out[key] = opts
    return out


def merge_extract(root: Path) -> dict:
    """Merge the batch outputs into extract.jsonl. Every value must be backed by its quote: the quote must be in the
    source text, and the value's numbers, units, names and categories must be in the quote (support.check).
    Values that fail go to 02_seeds/extract_review.csv and are blanked in extract.jsonl (kept as
    `unsupported_value`), so they never reach seed ranking or the hard checks, until the coordinator rules
    `accept` (value restored, status `accepted`) or `reject` in the review file and reruns the merge."""
    from . import support
    bdir = _seeds(root) / "batches"
    rows, problems, unquoted, not_found = [], [], 0, 0
    want, titles, incomplete, context = {}, {}, {}, {}
    prior = {_review_key(r): r for r in read_review(root)}
    review: list[dict] = []
    for f in sorted(bdir.glob("extract_*.json")):
        batch = json.loads(f.read_text(encoding="utf-8"))
        for p in batch["papers"]:
            src = p["abstract"]
            ftf = _local_fulltext(root, p.get("fulltext_file"))
            if ftf:
                src += "\n" + ftf.read_text(encoding="utf-8")
            want[p["id"]] = _norm_ws(src)
            titles[p["id"]] = p.get("title") or ""
            context[p["id"]] = (p.get("abstract") or "", support.source_definitions(src))
        out = f.with_suffix(".jsonl")
        if not out.exists():
            problems.append(f"{out.name} missing")
            continue
        keys = batch.get("fields") or FIELDS
        cats = _field_categories(batch.get("fields_protocol") or "", keys)
        for r in _read_jsonl(out):
            if r.get("id") not in want:
                problems.append(f"{out.name}: unknown id {r.get('id')}")
                continue
            lacking = [k for k in keys if k not in (r.get("fields") or {})]
            if lacking:  # an agent that ignored the batch's field list (e.g. an outdated definition): rerun the batch
                incomplete.setdefault(out.name, set()).update(lacking)
                continue
            fields = {}
            for k in keys:
                v = (r.get("fields") or {}).get(k) or {}
                val, qs = str(v.get("value") or "").strip(), _quotes(v)
                quote = QUOTE_SEP.join(qs)
                if val and not qs:
                    unquoted += 1
                    val = ""  # rule: no quote, no value
                if not val:
                    fields[k] = {"value": "", "quote": "", "status": "empty"}
                    continue
                reason = ""
                missing_q = [i + 1 for i, q in enumerate(qs) if _norm_ws(q)[:60] not in want[r["id"]]]
                if missing_q:
                    not_found += 1
                    v_status, reason = "quote_not_in_source", (
                        "quote not found in the abstract or full text" if len(qs) == 1 else
                        f"quote {', '.join(map(str, missing_q))} of {len(qs)} not found in the abstract or full text")
                elif k in ("code_link", "data_link") and not re.search(r"https?://|github\.com|zenodo\.org", val):
                    v_status = "not_a_url"  # a description such as "available on GitHub": no link to open
                else:
                    ok, why = support.check(k, val, "\n".join(qs), cats.get(k), titles[r["id"]], *context[r["id"]])
                    v_status, reason = ("ok", "") if ok else ("unsupported", why)
                if v_status in ("quote_not_in_source", "unsupported"):
                    item = {"id": r["id"], "field": k, "value": val, "quote": quote, "status": v_status,
                            "reason": reason, "ruling": "", "note": ""}
                    old = prior.get(_review_key(item))
                    if old:
                        item.update(ruling=(old.get("ruling") or "").strip().lower(), note=old.get("note") or "")
                    review.append(item)
                    if item["ruling"] == "accept":
                        fields[k] = {"value": val, "quote": quote, "status": "accepted", "reason": reason}
                    else:
                        fields[k] = {"value": "", "quote": quote, "status": v_status, "reason": reason,
                                     "unsupported_value": val, **({"ruling": "reject"} if item["ruling"] == "reject"
                                                                  else {})}
                    continue
                fields[k] = {"value": val, "quote": quote, "status": v_status}
            rows.append({"id": r["id"], "fields": fields})
    with open(_seeds(root) / "extract.jsonl", "w", encoding="utf-8") as fo:
        for r in rows:
            fo.write(json.dumps(r, ensure_ascii=False) + "\n")
    rp = _seeds(root) / "extract_review.csv"
    if review or rp.exists():
        with open(rp, "w", newline="", encoding="utf-8") as fo:
            w = csv.DictWriter(fo, fieldnames=REVIEW_FIELDS)
            w.writeheader()
            w.writerows(review)
    open_ = [x for x in review if x["ruling"] not in ("accept", "reject")]
    return {"extracted": len(rows), "expected": len(want), "missing": [k for k in want if k not in {r["id"] for r in rows}],
            "values_dropped_no_quote": unquoted, "quotes_not_found_in_source": not_found,
            "unsupported_values": sum(x["status"] == "unsupported" for x in review),
            "review_open": len(open_), "review_accepted": sum(x["ruling"] == "accept" for x in review),
            "review_rejected": sum(x["ruling"] == "reject" for x in review),
            "incomplete": {b: sorted(v) for b, v in incomplete.items()}, "problems": problems[:20]}


def review_open(root: Path) -> list[dict]:
    """Rows of extract_review.csv without an accept/reject ruling (checked by the step-2 gate at S5)."""
    return [r for r in read_review(root) if (r.get("ruling") or "").strip().lower() not in ("accept", "reject")]


def extract_merge(args) -> int:
    root = state.project_dir(args.project)
    rep = merge_extract(root)
    ledger.log(root, "S5 extract merged", [json.dumps({k: v for k, v in rep.items() if k != "problems"})])
    print(json.dumps(rep, ensure_ascii=False))
    if rep["incomplete"]:
        print("INCOMPLETE rows rejected (fields missing): rerun " + ", ".join(
            f"{b.replace('.jsonl', '.json')} (missing {', '.join(v)})" for b, v in rep["incomplete"].items()))
        return 1
    if rep["review_open"]:
        print(f"REVIEW: {rep['review_open']} values are not supported by their own quote (or the quote is not in the "
              "source). They are blanked in extract.jsonl and listed in 02_seeds/extract_review.csv with the reason. "
              "For each row write `accept` (the quote does support it) or `reject` in the ruling column, then rerun "
              "`litwf extract-merge`. Do not rank seeds on them before that.")
    return 0


# ---------------------------------------------------------------- open full text


def _safe(nid: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", nid)


LINK_RE = re.compile(r"<(a|ext-link|uri)\b[^>]*?(?:href|xlink:href)=\"([^\"]+)\"[^>]*>(.*?)</\1>", re.S | re.I)


def _keep_link(m: re.Match) -> str:
    url, text = m.group(2), m.group(3)
    if url.startswith("http") and url not in text and not re.search(r"arxiv\.org/abs|doi\.org|#", url):
        return f"{text} ({url})"
    return text


def strip_html(txt: str) -> str:
    txt = LINK_RE.sub(_keep_link, txt)  # keep link targets (code and data URLs often live only in href)
    txt = re.sub(r"<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", txt, flags=re.S | re.I)
    txt = re.sub(r"<(h[1-6])[^>]*>", "\n\n## ", txt, flags=re.I)
    txt = re.sub(r"<(p|div|li|tr|br|section)[^>]*>", "\n", txt, flags=re.I)
    txt = html.unescape(re.sub(r"<[^>]+>", " ", txt))
    return "\n".join(" ".join(ln.split()) for ln in txt.splitlines() if ln.strip())


def fetch_fulltext(row) -> tuple[str | None, str]:
    """Open full text of a node: Europe PMC XML (PMCID) or arXiv HTML. Returns (text, source)."""
    if row["pmcid"]:
        try:
            xml = fetch.request("europepmc", f"/{row['pmcid']}/fullTextXML", ttl=30 * 86400)
            body = xml.split("<body", 1)[-1] if "<body" in xml else xml
            return strip_html(re.sub(r"<(title)[^>]*>", "\n## ", body)), f"europepmc:{row['pmcid']}"
        except fetch.SourceUnavailable:
            pass
    if row["arxiv"]:
        try:
            txt = fetch.request("arxiv_html", f"/{row['arxiv']}", ttl=30 * 86400)
            if "<article" in txt or "ltx_" in txt:
                return strip_html(txt), f"arxiv_html:{row['arxiv']}"
        except fetch.SourceUnavailable:
            pass
    return None, "none"


def fulltext(args) -> int:
    root = state.project_dir(args.project)
    g = _graph(root)
    out_dir = _seeds(root) / "fulltext"
    out_dir.mkdir(exist_ok=True)
    nids = list(args.ids or [])
    if args.extract_set:
        nids += [c["id"] for c in extract_set(root, config.limits()["seeds"]["extract_top_n"])]
    report = []
    for k in dict.fromkeys(nids):
        row = g.node(k) or g.node(g.resolve("doi", k) or g.resolve("arxiv", k) or g.resolve("pmid", k) or "")
        if row is None:
            report.append((k, "not in graph"))
            continue
        txt, src = fetch_fulltext(row)
        if txt:
            (out_dir / f"{_safe(row['id'])}.txt").write_text(txt[:args.max_chars], encoding="utf-8")
        report.append((row["id"], f"{src} ({len(txt or '')} chars)" if txt else "no open full text"))
    g.close()
    ledger.log(root, "full text", [f"{k}: {v}" for k, v in report])
    for k, v in report:
        print(f"{k}: {v}")
    return 0
