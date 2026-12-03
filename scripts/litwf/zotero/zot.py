"""Step 6: Zotero via the Web API (writes) with our own identifier index (Zotero search does not find DOIs).

    litwf zotero-index <project> [--full]      06_zotero/library_index.json (DOI / arXiv / PMID -> item key);
                                               incremental with ?since=<library version> after the first pull
    litwf zotero-plan <project>                06_zotero/push_plan.csv from 05_screen/decisions.csv (not 'exclude');
                                               prints the plan fingerprint the user confirms
    litwf zotero-push <project>                only after `litwf decide <p> push_plan_confirmed <fingerprint>`;
                                               creates <collection>/<project>/{core,related,background} under the
                                               top collection from limits.toml, writes <= 50 items per request with a
                                               Zotero-Write-Token, one note per item, then reads back and checks counts
    litwf zotero-trash <project> --keys K... | --all-project
                                               items CREATED by this project -> trash (deleted=1); items that existed
                                               before only lose our collections and tags; untagged items are refused

Rules: writes only inside the configured collection; existing items (found in the index) only get our collection
and tags added, nothing else changes; deletion is move-to-trash only; RIS export is always written as a fallback.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import uuid
from pathlib import Path

from ..common import config, fetch, ledger, state
from ..verify import library as lib

H = {"Zotero-API-Version": "3"}
TIER_COLL = ("core", "related", "background")


def _uid() -> str:
    uid = config.keys().get("ZOTERO_USER_ID")
    if not uid:
        raise fetch.SourceUnavailable("ZOTERO_USER_ID missing in keys.env")
    return uid


def _get(path: str, params: dict | None = None) -> tuple[dict, list | dict]:
    st, hd, txt = fetch.call("zotero_web", f"/users/{_uid()}{path}", params, headers=H)
    return hd, (json.loads(txt) if txt.strip() else [])


def _get_all(path: str, params: dict | None = None, page: int = 100) -> tuple[dict, list]:
    """All pages of a Zotero list endpoint (`start` loop); returns the last headers and every item."""
    out: list = []
    start, hd = 0, {}
    while True:
        hd, items = _get(path, {**(params or {}), "limit": page, "start": start})
        items = items or []
        out += items
        start += len(items)
        total = int(hd.get("total-results", 0) or 0)
        if len(items) < page or (total and start >= total):
            break
    return hd, out


# ---------------------------------------------------------------- index

ARXIV_RE = re.compile(r"(?:arxiv[:\s]*|arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5})", re.I)
PMID_RE = re.compile(r"PMID[:\s]*(\d{5,9})", re.I)
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)


def index_entry(item: dict) -> dict | None:
    d = item.get("data", item)
    if d.get("itemType") in ("attachment", "note", "annotation"):
        return None
    extra = d.get("extra") or ""
    doi = (d.get("DOI") or "").strip().lower() or (DOI_RE.search(extra).group(1).lower() if DOI_RE.search(extra) else None)
    arx = ARXIV_RE.search(extra + " " + (d.get("url") or "") + " " + (d.get("archiveID") or ""))
    if doi and doi.startswith("10.48550/arxiv."):
        arx_v = doi.split("arxiv.", 1)[1]
    else:
        arx_v = arx.group(1) if arx else None
    pm = PMID_RE.search(extra)
    return {"title": d.get("title"), "doi": doi, "arxiv": arx_v, "pmid": pm.group(1) if pm else None,
            "collections": d.get("collections", []), "tags": [t["tag"] for t in d.get("tags", [])],
            "deleted": bool(d.get("deleted")), "version": item.get("version") or d.get("version")}


def build_index(root: Path, full: bool = False) -> dict:
    p = root / "06_zotero" / "library_index.json"
    idx = json.loads(p.read_text(encoding="utf-8")) if p.exists() and not full else {"version": 0, "items": {}}
    since = idx.get("version", 0)
    params = {"format": "json", "includeTrashed": 1}
    if since:
        params["since"] = since
    hd, items = _get_all("/items", params)
    newest = max(since, int(hd.get("last-modified-version", 0) or 0))
    for it in items:
        e = index_entry(it)
        if e:
            idx["items"][it["key"]] = e
    if since:
        _, gone = _get("/deleted", {"since": since})
        for k in (gone or {}).get("items", []):
            idx["items"].pop(k, None)
    idx["version"] = newest
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(idx, ensure_ascii=False, indent=0), encoding="utf-8")
    return idx


def lookup(idx: dict, r: dict) -> str | None:
    """Item key of an existing, non-trashed item with the same DOI / arXiv / PMID."""
    for k, e in idx["items"].items():
        if e.get("deleted"):
            continue
        if (r.get("doi") and e.get("doi") == r["doi"].lower()) or (r.get("arxiv") and e.get("arxiv") == r["arxiv"]) or \
                (r.get("pmid") and e.get("pmid") == str(r["pmid"])):
            return k
    return None


def zotero_index(args) -> int:
    root = state.project_dir(args.project)
    idx = build_index(root, args.full)
    n = len(idx["items"])
    with_id = sum(1 for e in idx["items"].values() if e["doi"] or e["arxiv"] or e["pmid"])
    ledger.log(root, "S6 library index", [f"{n} items ({with_id} with an identifier), library version {idx['version']}"])
    print(f"{n} items indexed ({with_id} with DOI/arXiv/PMID), library version {idx['version']}")
    return 0


# ---------------------------------------------------------------- plan


def to_item(r: dict, tier: str) -> dict:
    cr = r.get("crossref") or {}
    authors = cr.get("authors") or [{"family": a.split()[-1] if a.split() else a,
                                     "given": " ".join(a.split()[:-1])} for a in (r.get("authors") or [])]
    creators = [{"creatorType": "author", "lastName": a.get("family", ""), "firstName": a.get("given", "")}
                for a in authors[:100] if a.get("family")] or \
        ([{"creatorType": "author", "name": r.get("first_author") or ""}] if r.get("first_author") else [])
    typ = (cr.get("type") or r.get("type") or "").lower()
    venue = r.get("venue") or cr.get("container") or ""
    if r.get("arxiv") and not r.get("doi"):
        it = {"itemType": "preprint", "repository": "arXiv", "archiveID": f"arXiv:{r['arxiv']}",
              "url": f"https://arxiv.org/abs/{r['arxiv']}"}
    elif "proceedings" in typ or "conference" in typ:
        it = {"itemType": "conferencePaper", "proceedingsTitle": venue}
    else:
        it = {"itemType": "journalArticle", "publicationTitle": venue}
    it.update(title=r["title"], creators=creators, date=str(r.get("year") or ""))
    for k_out, k_in in (("volume", "volume"), ("issue", "issue"), ("pages", "pages")):
        if cr.get(k_in):
            it[k_out] = str(cr[k_in])
    if r.get("doi") and it["itemType"] != "preprint":
        it["DOI"] = r["doi"]
    extra = [f"arXiv: {r['arxiv']}"] if r.get("arxiv") else []
    if r.get("pmid"):
        extra.append(f"PMID: {r['pmid']}")
    it["extra"] = "\n".join(extra)
    return it


def tags_for(row: dict, rec: dict, project: str) -> list[str]:
    t = [f"lit-workflow:{project}", f"tier:{row['tier']}"]
    if (row.get("tier_venue") or "none") != "none":
        t.append(f"venue:{row['tier_venue']}")
    for role in (row.get("roles") or "").split("|"):
        if role.startswith("seed:"):
            t.append("seed:" + role.split(":", 1)[1].split()[0])
    return t


def note_html(row: dict, rec: dict) -> str:
    ids = ", ".join(f"{k.upper()}: {rec[k]}" for k in ("doi", "arxiv", "pmid") if rec.get(k))
    return (f"<p><b>lit-workflow</b> ({row['tier']})</p><p>Reason: {row['reason']}</p><p>Rules: {row['rules']}</p>"
            f"<p>Identifiers: {ids}</p><p>Verification: {rec.get('status', '')}</p>")


def plan_rows(root: Path, idx: dict) -> list[dict]:
    with open(root / "05_screen" / "decisions.csv", encoding="utf-8") as f:
        dec = [r for r in csv.DictReader(f)]
    recs = {r["key"]: r for r in json.loads((root / "04_library" / "records.json").read_text(encoding="utf-8"))}
    created = created_map(root)
    rows = []
    for r in dec:
        tier = ((r.get("user_decision") or "").strip().lower() if (r.get("user_decision") or "").strip().lower()
                in TIER_COLL + ("exclude",) else (r.get("tier") or "").strip().lower())
        if tier in TIER_COLL and r["key"] in recs:
            rows.append((TIER_COLL.index(tier), r, tier))
    out, seen = [], {}
    for _, r, tier in sorted(rows, key=lambda x: x[0]):  # core first: a duplicate keeps its highest tier
        rec = recs[r["key"]]
        ident = [f"{k}:{str(rec[k]).lower()}" for k in ("doi", "arxiv", "pmid") if rec.get(k)]
        dup = next((seen[i] for i in ident if i in seen), None)
        if dup:
            print(f"NOTE {r['key']} has the same identifier as {dup}: not pushed twice")
            continue
        for i in ident:
            seen[i] = r["key"]
        existing = created.get(r["key"]) or lookup(idx, rec)
        out.append({"key": r["key"], "title": rec["title"], "tier": tier, "action": "update" if existing else "create",
                    "zotero_key": existing or "", "doi": rec.get("doi") or "", "arxiv": rec.get("arxiv") or "",
                    "pmid": rec.get("pmid") or "", "tags": "|".join(tags_for({**r, "tier": tier}, rec, root.name))})
    order = {r["key"]: i for i, r in enumerate(dec)}
    return sorted(out, key=lambda x: order[x["key"]])


def fingerprint(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:10]


def zotero_plan(args) -> int:
    root = state.project_dir(args.project)
    idx = build_index(root)  # always refresh (incremental `since`): a stale index would plan duplicates
    rows = plan_rows(root, idx)
    p = root / "06_zotero" / "push_plan.csv"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["key", "title", "tier", "action", "zotero_key", "doi", "arxiv", "pmid", "tags"])
        w.writeheader()
        w.writerows(rows)
    export_ris(root, [r["key"] for r in rows])
    fp = fingerprint(p)
    cnt = {a: sum(r["action"] == a for r in rows) for a in ("create", "update")}
    by_tier = {t: sum(r["tier"] == t for r in rows) for t in TIER_COLL}
    ledger.log(root, "S6 push plan", [f"{len(rows)} items {json.dumps(cnt)} {json.dumps(by_tier)}, fingerprint {fp}"])
    print(f"{len(rows)} items: {json.dumps(cnt)}, by tier {json.dumps(by_tier)} -> 06_zotero/push_plan.csv")
    lim = config.limits()["zotero"]
    print(f"Target: Zotero collection '{lim['collection']}' ({lim.get('collection_key') or 'found or created by name'})"
          f" / {root.name} / core|related|background")
    print(f"Plan fingerprint: {fp}. After the user confirms: litwf decide <p> push_plan_confirmed {fp}")
    return 0


# ---------------------------------------------------------------- push


def top_collection() -> str:
    """Key of the top-level collection: `collection_key` from limits.toml when set, else the top-level collection
    named `collection` (created when missing)."""
    lim = config.limits()["zotero"]
    if lim.get("collection_key"):
        return lim["collection_key"]
    _, cols = _get("/collections/top", {"limit": 100})
    for c in cols:
        if c.get("data", {}).get("name") == lim["collection"]:
            return c["key"]
    st, _, txt = fetch.call("zotero_web", f"/users/{_uid()}/collections", method="POST",
                            json_body=[{"name": lim["collection"]}],
                            headers={**H, "Zotero-Write-Token": uuid.uuid4().hex})
    v = (json.loads(txt).get("successful") or json.loads(txt).get("success") or {}).get("0")
    return v["key"] if isinstance(v, dict) else v


def ensure_collections(project: str) -> dict[str, str]:
    top = top_collection()

    def children(parent: str) -> dict[str, str]:
        _, cols = _get(f"/collections/{parent}/collections", {"limit": 100})
        return {c["data"]["name"]: c["key"] for c in cols}

    def create(name: str, parent: str) -> str:
        st, _, txt = fetch.call("zotero_web", f"/users/{_uid()}/collections", method="POST",
                                json_body=[{"name": name, "parentCollection": parent}],
                                headers={**H, "Zotero-Write-Token": uuid.uuid4().hex})
        res = json.loads(txt)
        ok = res.get("successful") or res.get("success") or {}
        v = ok.get("0")
        return v["key"] if isinstance(v, dict) else v

    proj = children(top).get(project) or create(project, top)
    kids = children(proj)
    out = {"project": proj}
    for t in TIER_COLL:
        out[t] = kids.get(t) or create(t, proj)
    return out


def push(root: Path) -> dict:
    p = root / "06_zotero" / "push_plan.csv"
    with open(p, encoding="utf-8") as f:
        plan = list(csv.DictReader(f))
    recs = {r["key"]: r for r in json.loads((root / "04_library" / "records.json").read_text(encoding="utf-8"))}
    with open(root / "05_screen" / "decisions.csv", encoding="utf-8") as f:
        dec = {r["key"]: r for r in csv.DictReader(f)}
    cols = ensure_collections(root.name)
    log_p = root / "06_zotero" / "push_log.jsonl"
    log = open(log_p, "a", encoding="utf-8")
    failed, done = [], {}
    created = created_map(root)
    idx = build_index(root)  # refresh: items created by an earlier, interrupted push must not be created again
    creates, new_created, late_updates = [], {}, []
    for r in plan:
        if r["action"] != "create":
            continue
        if created.get(r["key"]):  # created by an earlier push of this plan: never create twice
            done[r["key"]] = created[r["key"]]
            log.write(json.dumps({"t": state.now(), "op": "skip_created", "key": r["key"],
                                  "zotero": created[r["key"]]}) + "\n")
        elif lookup(idx, recs[r["key"]]):  # added to the library meanwhile: only add our collection and tags
            late_updates.append({**r, "action": "update", "zotero_key": lookup(idx, recs[r["key"]])})
        else:
            creates.append(r)
    batch = config.limits()["zotero"]["batch"]
    for i in range(0, len(creates), batch):
        chunk = creates[i:i + batch]
        items = []
        for r in chunk:
            it = to_item(recs[r["key"]], r["tier"])
            it["collections"] = [cols[r["tier"]]]
            it["tags"] = [{"tag": t} for t in r["tags"].split("|")]
            items.append(it)
        token = uuid.uuid4().hex
        try:
            st, _, txt = fetch.call("zotero_web", f"/users/{_uid()}/items", method="POST", json_body=items,
                                    headers={**H, "Zotero-Write-Token": token}, ok_status=(412,))
            try:
                res = json.loads(txt) if txt.strip() and st != 412 else {}
            except ValueError:
                res = {}
        except fetch.SourceUnavailable as ex:
            res, st = {"failed": {str(j): {"message": str(ex)[:120]} for j in range(len(chunk))}}, 0
        ok = res.get("successful") or {}
        if st == 412:  # the token was already used: an earlier (retried) attempt of this request was applied
            idx = build_index(root)
            for j, r in enumerate(chunk):
                k = lookup(idx, recs[r["key"]])
                if k:
                    ok[str(j)] = k
        for j, r in enumerate(chunk):
            v = ok.get(str(j))
            if v:
                done[r["key"]] = new_created[r["key"]] = v["key"] if isinstance(v, dict) else v
            else:
                failed.append({**r, "error": json.dumps((res.get("failed") or {}).get(str(j), {"http": st}))[:200]})
        save_created(root, {**created, **new_created})  # after every batch: never lose track of what we created
        log.write(json.dumps({"t": state.now(), "op": "create", "token": token, "http": st, "n": len(chunk),
                              "ok": len([1 for j in range(len(chunk)) if ok.get(str(j))])}) + "\n")
    # notes for items created in this push
    notes = []
    for k, zk in new_created.items():
        notes.append({"itemType": "note", "parentItem": zk, "note": note_html(dec.get(k, {"tier": "", "reason": "",
                                                                                         "rules": ""}), recs[k]),
                      "tags": [{"tag": f"lit-workflow:{root.name}"}]})
    for i in range(0, len(notes), batch):
        try:
            st, _, _ = fetch.call("zotero_web", f"/users/{_uid()}/items", method="POST", json_body=notes[i:i + batch],
                                  headers={**H, "Zotero-Write-Token": uuid.uuid4().hex})
            log.write(json.dumps({"t": state.now(), "op": "notes", "http": st, "n": len(notes[i:i + batch])}) + "\n")
        except fetch.SourceUnavailable as ex:
            log.write(json.dumps({"t": state.now(), "op": "notes", "error": str(ex)[:120]}) + "\n")
    # existing items: add our collection and tags only
    for r in [r for r in plan if r["action"] == "update"] + late_updates:
        try:
            _, item = _get(f"/items/{r['zotero_key']}")
            dd = item["data"]
            body = {"collections": sorted(set(dd.get("collections", [])) | {cols[r["tier"]]}),
                    "tags": dd.get("tags", []) + [{"tag": t} for t in r["tags"].split("|")
                                                  if t not in {x["tag"] for x in dd.get("tags", [])}]}
            fetch.call("zotero_web", f"/users/{_uid()}/items/{r['zotero_key']}", method="PATCH", json_body=body,
                       headers={**H, "If-Unmodified-Since-Version": str(item["version"])})
            done[r["key"]] = r["zotero_key"]
            log.write(json.dumps({"t": state.now(), "op": "update", "key": r["zotero_key"]}) + "\n")
        except (fetch.SourceUnavailable, KeyError) as ex:
            failed.append({**r, "error": str(ex)[:200]})
    log.close()
    with open(root / "06_zotero" / "push_failed.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["key", "title", "tier", "action", "zotero_key", "doi", "arxiv", "pmid", "tags",
                                          "error"])
        w.writeheader()
        w.writerows(failed)
    if failed:
        export_ris(root, [r["key"] for r in failed], name="push_failed.ris")
    readback = {}
    for t in TIER_COLL:
        _, items = _get_all(f"/collections/{cols[t]}/items/top", {"format": "json"})
        readback[t] = sorted(it["key"] for it in items if not it["data"].get("deleted"))
    tier_of = {r["key"]: r["tier"] for r in plan}
    pushed = {t: sorted(v for k, v in done.items() if tier_of.get(k) == t) for t in TIER_COLL}
    planned = {t: sum(r["tier"] == t for r in plan) for t in TIER_COLL}
    missing = {t: sorted(set(pushed[t]) - set(readback[t])) for t in TIER_COLL}
    res = {"fingerprint": fingerprint(p), "planned": planned, "pushed": pushed, "read_back": readback,
           "missing_in_read_back": missing, "written": len(done), "failed": len(failed), "collections": cols,
           "created": sorted(created_keys(root))}
    # record Zotero keys in papers.csv
    rows = lib.read_papers(root)
    for r in rows:
        if r["key"] in done:
            r["zotero_key"] = done[r["key"]]
    with open(root / "04_library" / "papers.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=lib.COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    (root / "06_zotero" / "push_result.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    return res


def zotero_push(args) -> int:
    root = state.project_dir(args.project)
    st = state.load(root)
    p = root / "06_zotero" / "push_plan.csv"
    if not p.exists():
        raise SystemExit("litwf: run `litwf zotero-plan` first")
    ok = state.decision(st, "push_plan_confirmed")
    if not ok or fingerprint(p) not in ok:
        raise SystemExit(f"litwf: the user has not confirmed this plan (fingerprint {fingerprint(p)}). Show "
                         "push_plan.csv, then record `litwf decide <p> push_plan_confirmed <fingerprint>`.")
    res = push(root)
    summ = summary(res)  # trial 2026-12-02: the full result (every item key) flooded stdout and the funnel log
    ledger.log(root, "S6 push", [json.dumps(summ)])
    print(json.dumps(summ) + "\n(full result: 06_zotero/push_result.json)")
    return 0


def summary(res: dict) -> dict:
    """Counts instead of item keys: planned, pushed and read back per tier, missing, written, failed, created."""
    n = lambda d: {t: len(v) for t, v in (d or {}).items()}  # noqa: E731
    return {"fingerprint": res.get("fingerprint"), "planned": res.get("planned"), "pushed": n(res.get("pushed")),
            "read_back": n(res.get("read_back")), "missing_in_read_back": res.get("missing_in_read_back"),
            "written": res.get("written"), "failed": res.get("failed"), "created": len(res.get("created") or []),
            "collections": res.get("collections")}


def created_map(root: Path) -> dict[str, str]:
    """{paper key: Zotero item key} of items this project created (06_zotero/created.json, written after every
    batch). Only these may ever go to the trash, and they are never created again."""
    p = root / "06_zotero" / "created.json"
    out = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    old = root / "06_zotero" / "push_result.json"  # results written before created.json existed
    if old.exists() and isinstance(json.loads(old.read_text(encoding="utf-8")).get("created"), list):
        for k in json.loads(old.read_text(encoding="utf-8"))["created"]:
            if k not in out.values():
                out[f"?{k}"] = k
    return out


def save_created(root: Path, m: dict[str, str]) -> None:
    p = root / "06_zotero" / "created.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(m, indent=1), encoding="utf-8")


def created_keys(root: Path) -> set[str]:
    return set(created_map(root).values())


def zotero_trash(args) -> int:
    """Items created by this project -> trash (with their child notes). Items that already existed in the library
    are never trashed: only our collections and project tags are removed from them ("unlinked")."""
    root = state.project_dir(args.project)
    tag = f"lit-workflow:{root.name}"
    created = created_keys(root)
    keys = list(args.keys or [])
    if args.all_project:
        _, items = _get_all("/items/top", {"tag": tag, "format": "json"})  # top level: child notes are not counted
        keys += [it["key"] for it in items if it["data"].get("itemType") != "note"]
    res_p = root / "06_zotero" / "push_result.json"
    cols = set(json.loads(res_p.read_text(encoding="utf-8")).get("collections", {}).values()) if res_p.exists() else set()
    our_tags = plan_tags(root)
    moved, unlinked, refused = [], [], []
    for k in dict.fromkeys(keys):
        _, item = _get(f"/items/{k}")
        d = item["data"]
        if tag not in [t["tag"] for t in d.get("tags", [])]:
            refused.append(k)
            continue
        hv = {**H, "If-Unmodified-Since-Version": str(item["version"])}
        if trash_allowed(k, d, created, tag, cols):
            fetch.call("zotero_web", f"/users/{_uid()}/items/{k}", method="PATCH", json_body={"deleted": 1}, headers=hv)
            moved.append(k)
        else:
            fetch.call("zotero_web", f"/users/{_uid()}/items/{k}", method="PATCH", json_body=unlink_body(d, cols,
                       our_tags.get(k, set()) | {tag}), headers=hv)
            unlinked.append(k)
    ledger.log(root, "S6 trash", [f"moved to trash (created by this project) {moved}; unlinked (pre-existing) "
                                  f"{unlinked}; refused (no project tag) {refused}"])
    print(json.dumps({"moved_to_trash": moved, "unlinked_preexisting": unlinked, "refused_no_project_tag": refused}))
    return 0


def trash_allowed(key: str, data: dict, created: set[str], tag: str, cols: set[str]) -> bool:
    """Trash only an item this project created that nobody else uses: no other lit-workflow project tag and no
    collection outside this project's sub-collections (another project or the user filed it too)."""
    if key not in created:
        return False
    others = [t["tag"] for t in data.get("tags", []) if t["tag"].startswith("lit-workflow:") and t["tag"] != tag]
    return not others and set(data.get("collections", [])) <= cols


def unlink_body(data: dict, cols: set[str], tags: set[str]) -> dict:
    """Remove only this project's collections and exactly the tags this project added."""
    return {"collections": [c for c in data.get("collections", []) if c not in cols],
            "tags": [t for t in data.get("tags", []) if t["tag"] not in tags]}


def plan_tags(root: Path) -> dict[str, set[str]]:
    """{Zotero item key: tags this project's plan added}."""
    p = root / "06_zotero" / "push_plan.csv"
    if not p.exists():
        return {}
    created = created_map(root)
    with open(p, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    out = {}
    for r in rows:
        k = r.get("zotero_key") or created.get(r["key"])
        if k:
            out[k] = set((r.get("tags") or "").split("|")) - {""}
    return out


# ---------------------------------------------------------------- RIS


def ris(rec: dict) -> str:
    cr = rec.get("crossref") or {}
    typ = "UNPB" if rec.get("arxiv") and not rec.get("doi") else (
        "CONF" if "proceedings" in (cr.get("type") or "") else "JOUR")
    lines = [f"TY  - {typ}", f"TI  - {rec['title']}"]
    names = [f"{a['family']}, {a.get('given', '')}".strip(", ") for a in cr.get("authors") or []] or rec.get("authors") or []
    lines += [f"AU  - {n}" for n in names]
    for tag, v in (("PY", rec.get("year")), ("JO", rec.get("venue") or cr.get("container")), ("VL", cr.get("volume")),
                   ("IS", cr.get("issue")), ("SP", cr.get("pages")), ("DO", rec.get("doi"))):
        if v:
            lines.append(f"{tag}  - {v}")
    if rec.get("arxiv"):
        lines.append(f"UR  - https://arxiv.org/abs/{rec['arxiv']}")
    if rec.get("pmid"):
        lines.append(f"AN  - PMID:{rec['pmid']}")
    return "\n".join(lines + ["ER  - "])


def export_ris(root: Path, keys: list[str], name: str = "export.ris") -> None:
    recs = {r["key"]: r for r in json.loads((root / "04_library" / "records.json").read_text(encoding="utf-8"))}
    (root / "06_zotero" / name).write_text("\n\n".join(ris(recs[k]) for k in keys if k in recs) + "\n", encoding="utf-8")
