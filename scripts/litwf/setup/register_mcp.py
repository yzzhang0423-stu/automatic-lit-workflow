"""Register the keyed MCP servers (asta, zotero, scholar-sidekick) in ~/.claude.json.

Dry run by default; `--apply` writes after a timestamped backup and keeps mode 600.
Idempotent: existing entries are left alone unless `--force`.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path

from ..common import config

CLAUDE_JSON = Path.home() / ".claude.json"
# zotero-mcp (https://github.com/54yyyu/zotero-mcp): $LITWF_ZOTERO_MCP, else found on PATH
ZOTERO_BIN = Path(os.environ.get("LITWF_ZOTERO_MCP") or shutil.which("zotero-mcp") or "zotero-mcp")


def wanted() -> dict:
    k = config.keys()
    out = {}
    if k.get("ASTA_API_KEY"):
        out["asta"] = {"type": "http", "url": config.sources()["asta"]["base"],
                       "headers": {"x-api-key": k["ASTA_API_KEY"]}}
    sk = config.credential("sidekick")
    if sk:
        out["scholar-sidekick"] = {"type": "http", "url": config.sources()["sidekick"]["base"],
                                   "headers": {"Authorization": f"Bearer {sk}"}}
    if k.get("ZOTERO_API_KEY") and k.get("ZOTERO_USER_ID") and ZOTERO_BIN.exists():
        out["zotero"] = {"type": "stdio", "command": str(ZOTERO_BIN), "args": ["serve", "--transport", "stdio"],
                         "env": {"ZOTERO_LOCAL": "true", "ZOTERO_API_KEY": k["ZOTERO_API_KEY"],
                                 "ZOTERO_LIBRARY_ID": k["ZOTERO_USER_ID"], "ZOTERO_LIBRARY_TYPE": "user",
                                 "ZOTERO_NO_CLAUDE": "true"}}
    return out


def main(args) -> int:
    data = json.loads(CLAUDE_JSON.read_text()) if CLAUDE_JSON.exists() else {}
    servers = data.setdefault("mcpServers", {})
    changes = [n for n in wanted() if args.force or n not in servers]
    if not changes:
        print("All MCP servers already registered: nothing to do.")
        return 0
    print(f"Would {'write' if args.apply else 'add (dry run)'}: {changes}")
    if not args.apply:
        print("Re-run with --apply to write ~/.claude.json (a backup is made first).")
        return 0
    backup = CLAUDE_JSON.with_name(f".claude.json.bak-{datetime.now():%Y%m%d%H%M%S}")
    if CLAUDE_JSON.exists():
        shutil.copy2(CLAUDE_JSON, backup)
        os.chmod(backup, 0o600)
    w = wanted()
    for n in changes:
        servers[n] = w[n]
    tmp = CLAUDE_JSON.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    tmp.replace(CLAUDE_JSON)
    print(f"Written. Backup: {backup}. New sessions load the servers (desktop sessions may hot-reload).")
    return 0
