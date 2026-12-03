"""Health check of every source, credential and dependency. Never prints secret values.

    litwf doctor            # Markdown table
    litwf doctor --json     # machine-readable
"""
from __future__ import annotations

import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

from ..common import config, fetch
from ..sources import accounts, scholarly
from ..sources.mcp_http import MCPSession

OK, WARN, FAIL = "ok", "warn", "fail"
MEDSAM_DOI = "10.1038/s41467-024-44824-z"


def _timed(fn):
    t = time.time()
    try:
        status, detail = fn()
    except fetch.BudgetPause as ex:
        status, detail = WARN, str(ex)
    except Exception as ex:  # noqa: BLE001 - doctor must never crash
        status, detail = FAIL, config.redact(f"{type(ex).__name__}: {ex}")[:200]
    return status, detail, round(time.time() - t, 1)


def check_files():
    rows = []
    for label, p in (("keys.env", config.KEYS_FILE), ("openreview_token", config.OPENREVIEW_TOKEN_FILE),
                     ("sidekick api_key", config.SIDEKICK_KEY_FILE)):
        mode = config.file_mode_ok(p)
        if mode is None:
            rows.append((label, WARN if "openreview" in label else FAIL, "missing", 0))
        else:
            rows.append((label, OK if mode else FAIL, "mode 600" if mode else "readable by others: chmod 600", 0))
    k = config.keys()
    for name, required in (("OPENALEX_API_KEY", True), ("ASTA_API_KEY", True), ("ZOTERO_API_KEY", True),
                           ("ZOTERO_USER_ID", True), ("NCBI_API_KEY", False), ("CONTACT_EMAIL", False)):
        if name in k:
            rows.append((name, OK, f"set (length {len(k[name])})", 0))
        else:
            rows.append((name, FAIL if required else WARN, "not set", 0))
    return rows


def c_openalex():
    w = fetch.get_json("openalex", f"/works/doi:{MEDSAM_DOI}", {"select": "id,cited_by_count"}, ttl=0)
    rem = fetch.remaining().get("openalex")
    return OK, f"cited_by={w['cited_by_count']}; ${rem:.3f} left today" if rem is not None else "ok"


def c_s2():
    p = fetch.get_json("s2", f"/paper/DOI:{MEDSAM_DOI}", {"fields": "citationCount"}, ttl=0)
    return OK, f"Asta key accepted; citationCount={p.get('citationCount')}"


def c_asta():
    s = MCPSession("asta", timeout=60)
    try:
        n = len(s.tools())
        hits = s.call("search_papers_by_relevance", {"keyword": "medical image segmentation", "limit": 1})
    finally:
        s.close()
    return OK, f"{s.server_info.get('name', 'asta')} {s.server_info.get('version', '')}; {n} tools; search ok ({len(hits)})"


def c_pubmed():
    n = scholarly.pubmed_count("MedSAM")
    keyed = "NCBI_API_KEY" in config.keys()
    return (OK if keyed else WARN), f"count={n}; {'key: 8 req/s' if keyed else 'no key: 2.5 req/s'}"


def c_arxiv():
    r = scholarly.arxiv_search("segment anything medical", max_results=1)
    return OK, f"{len(r)} result"


def c_crossref():
    m = fetch.get_json("crossref", f"/works/{MEDSAM_DOI}", ttl=0)["message"]
    return OK, (m.get("title") or [""])[0][:40]


def c_icite():
    d = fetch.get_json("icite", "/pubs", {"pmids": "38253604"}, ttl=0).get("data", [])
    return OK, f"RCR={d[0].get('relative_citation_ratio') if d else None}"


def c_opencitations():
    d = fetch.get_json("opencitations", f"/citation-count/{MEDSAM_DOI}", ttl=0)
    return OK, f"count={d[0].get('count') if d else None}"


def c_github():
    if not config.credential("github"):
        return WARN, "gh not logged in: anonymous 60 req/h"
    d = fetch.get_json("github", "/rate_limit", ttl=0)
    return OK, f"remaining {d['resources']['core']['remaining']}/h"


def c_openreview():
    exp = accounts.openreview_token_expiry()
    if exp is None:
        return WARN, "no token: run `litwf openreview-login` yourself; fallback: proceedings pages + arXiv"
    if exp < time.time():
        return WARN, f"token expired {datetime.fromtimestamp(exp):%Y-%m-%d %H:%M}: run `litwf openreview-login` yourself"
    fetch.get_json("openreview", "/notes/search", {"term": "segmentation", "limit": 1}, ttl=0)
    return OK, f"token valid until {datetime.fromtimestamp(exp):%Y-%m-%d %H:%M}"


def c_sidekick():
    s = MCPSession("sidekick", timeout=60)
    try:
        n = len(s.tools())
    finally:
        s.close()
    return OK, f"{s.server_info.get('name', 'sidekick')} {s.server_info.get('version', '')}; {n} tools"


def c_zotero():
    name = config.limits()["zotero"]["collection"]
    if not (config.keys().get("ZOTERO_API_KEY") and config.keys().get("ZOTERO_USER_ID")):
        return FAIL, "ZOTERO_API_KEY / ZOTERO_USER_ID missing in keys.env"
    web = accounts.zotero_collection(name)
    local = accounts.zotero_collection(name, local=True)
    if not web:
        return WARN, f"collection '{name}' not found via Web API: step 6 creates it on the first confirmed push"
    return (OK if local else WARN), f"web {web}; local {'ok' if local else 'unavailable (Zotero closed or local API off)'}"


def c_gemini():
    p = config.GEMINI_CMD
    if not p or not (Path(p).exists() and os.access(p, os.X_OK)):
        return FAIL, "no Gemini CLI: install `gemini` (or agy-ask) on PATH, or set LITWF_GEMINI_CMD"
    from .. import gemini
    return OK, f"{p} (backend {gemini.backend()}; not called: costs quota)"


def c_python():
    import httpx  # noqa: F401
    import numpy  # noqa: F401
    return OK, f"{config.PYTHON}"


def c_mcp_registry():
    p = Path.home() / ".claude.json"
    servers = json.loads(p.read_text()).get("mcpServers", {}) if p.exists() else {}
    want = ["scholar-sidekick", "asta", "zotero"]
    missing = [w for w in want if w not in servers]
    if missing:
        return WARN, f"missing in ~/.claude.json: {missing}; run `litwf register-mcp --apply`"
    return OK, "scholar-sidekick, asta, zotero registered"


def c_git():
    return (OK, "git present") if shutil.which("git") else (FAIL, "git not found")


CHECKS = [
    ("OpenAlex REST", "openalex", c_openalex, "S2 REST, then OpenCitations; counts approximate"),
    ("Semantic Scholar REST", "s2", c_s2, "Asta MCP for single papers"),
    ("Asta MCP", "asta", c_asta, "skip full-text snippet search"),
    ("PubMed E-utilities", "pubmed", c_pubmed, "slower without key"),
    ("arXiv API", "arxiv", c_arxiv, "-"),
    ("Crossref", "crossref", c_crossref, "-"),
    ("NIH iCite", "icite", c_icite, "OpenAlex"),
    ("OpenCitations", "opencitations", c_opencitations, "-"),
    ("GitHub", "github", c_github, "anonymous"),
    ("OpenReview", "openreview", c_openreview, "proceedings pages + arXiv"),
    ("Scholar Sidekick", "sidekick", c_sidekick, "field checks only; mark 'retraction not checked'"),
    ("Zotero", "zotero_web", c_zotero, "export RIS for manual import"),
    ("Gemini CLI", "gemini", c_gemini, "skip Gemini review, note it"),
    ("Python env", "python", c_python, "-"),
    ("User MCP registry", "mcp", c_mcp_registry, "-"),
    ("git", "git", c_git, "-"),
]


def run(only: list[str] | None = None) -> dict:
    rows = [{"check": n, "status": s, "detail": d, "sec": t, "fallback": "-"} for n, s, d, t in check_files()]
    for name, key, fn, fb in CHECKS:
        if only and key not in only:
            continue
        s, d, t = _timed(fn)
        rows.append({"check": name, "key": key, "status": s, "detail": d, "sec": t,
                     "fallback": fb if s != OK else "-"})
    degraded = [r for r in rows if r["status"] != OK]
    return {"time": datetime.now().isoformat(timespec="seconds"), "rows": rows,
            "summary": {s: sum(r["status"] == s for r in rows) for s in (OK, WARN, FAIL)},
            "degraded": degraded, "spend": fetch.spend()}


def to_markdown(rep: dict) -> str:
    icon = {OK: "✅", WARN: "⚠️", FAIL: "❌"}
    lines = [f"# lit-workflow health check ({rep['time']})", "",
             f"ok {rep['summary']['ok']} · warn {rep['summary']['warn']} · fail {rep['summary']['fail']}", "",
             "| Check | Status | Detail | s | Fallback |", "|---|---|---|---|---|"]
    for r in rep["rows"]:
        lines.append(f"| {r['check']} | {icon[r['status']]} | {r['detail'].replace('|', '/')} | {r['sec']} | {r['fallback']} |")
    return "\n".join(lines)


def main(args) -> int:
    if getattr(args, "reset_breaker", False):
        from ..common import fetch
        names = fetch.reset_breaker()
        print(json.dumps({"breaker_reset": names}))
        return 0
    rep = run(args.only.split(",") if args.only else None)
    print(json.dumps(rep, ensure_ascii=False, indent=1) if args.json else to_markdown(rep))
    return 1 if rep["summary"]["fail"] else 0
