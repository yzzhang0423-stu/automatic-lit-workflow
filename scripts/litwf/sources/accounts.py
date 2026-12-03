"""Account-level helpers: OpenReview token expiry, Zotero collection lookup."""
from __future__ import annotations

import base64
import json
import time

import httpx

from ..common import config, fetch


def openreview_token_expiry() -> float | None:
    """Unix time the saved OpenReview token expires, or None if there is no token."""
    tok = config.credential("openreview")
    if not tok or tok.count(".") < 2:
        return None
    p = tok.split(".")[1]
    p += "=" * (-len(p) % 4)
    try:
        return float(json.loads(base64.urlsafe_b64decode(p)).get("exp", 0))
    except (ValueError, json.JSONDecodeError):
        return None


def openreview_valid() -> bool:
    exp = openreview_token_expiry()
    return bool(exp and exp > time.time() + 300)


def zotero_collection(name: str, local: bool = False) -> str | None:
    """Key of a top-level Zotero collection by exact name (local API or Web API)."""
    if local:
        try:
            r = httpx.get(config.sources()["zotero_local"]["base"] + "/collections/top", params={"limit": 100}, timeout=10)
        except httpx.HTTPError:
            return None
        cols = r.json() if r.status_code == 200 else []
    else:
        uid = config.keys().get("ZOTERO_USER_ID")
        if not uid:
            return None
        cols = fetch.get_json("zotero_web", f"/users/{uid}/collections/top", {"limit": 100},
                              headers={"Zotero-API-Version": "3"}, ttl=0)
    hits = [c["key"] for c in cols if c.get("data", {}).get("name") == name]
    return hits[0] if hits else None
