"""Minimal MCP client over streamable HTTP (used for Asta and Scholar Sidekick from scripts).

One session per instance: create it once and reuse it for a whole batch.
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from ..common import config, fetch


class MCPError(RuntimeError):
    pass


class MCPSession:
    def __init__(self, source: str, timeout: float = 180):
        self.source = source
        cfg = config.sources()[source]
        self.url = cfg["base"]
        cred = config.credential(source)
        if not cred:
            raise fetch.SourceUnavailable(f"{source}: no credential configured")
        auth = cfg["auth"]
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                        "User-Agent": config.USER_AGENT}
        if auth["mode"] == "bearer":
            self.headers["Authorization"] = f"Bearer {cred}"
        else:
            self.headers[auth["header"]] = cred
        self.client = httpx.Client(timeout=timeout)
        self._id = 0
        self.server_info: dict = {}
        self._initialize()

    def _rpc(self, method: str, params: dict | None = None, notify: bool = False) -> Any:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notify:
            self._id += 1
            body["id"] = self._id
        if params is not None:
            body["params"] = params
        fetch._bucket(self.source).wait()
        r = self.client.post(self.url, json=body, headers=self.headers)
        if r.status_code >= 400:
            raise MCPError(f"{self.source}: HTTP {r.status_code} {config.redact(r.text[:200])}")
        if notify:
            return None
        txt = r.text
        if txt.startswith("event:") or txt.startswith("data:") or "\ndata:" in txt:
            txt = "\n".join(ln[5:].strip() for ln in txt.splitlines() if ln.startswith("data:"))
        if r.headers.get("mcp-session-id"):
            self.headers["Mcp-Session-Id"] = r.headers["mcp-session-id"]
        msg = json.loads(txt) if txt.strip() else {}
        if "error" in msg:
            raise MCPError(f"{self.source}: {config.redact(msg['error'])}")
        return msg.get("result")

    def _initialize(self) -> None:
        res = self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "lit-workflow", "version": "0.1"}})
        self.server_info = (res or {}).get("serverInfo", {})
        self._rpc("notifications/initialized", notify=True)

    def tools(self) -> list[str]:
        return [t["name"] for t in (self._rpc("tools/list", {}) or {}).get("tools", [])]

    def call(self, tool: str, args: dict) -> list[Any]:
        """Call a tool; return the parsed content items (JSON where possible)."""
        res = self._rpc("tools/call", {"name": tool, "arguments": args}) or {}
        items = []
        for c in res.get("content", []):
            t = c.get("text", "")
            try:
                items.append(json.loads(t))
            except (json.JSONDecodeError, TypeError):
                items.append(t)
        if res.get("isError"):
            raise MCPError(f"{self.source}/{tool}: {config.redact(items[:1])}")
        return items

    def close(self) -> None:
        self.client.close()
