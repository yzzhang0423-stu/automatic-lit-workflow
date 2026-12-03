"""The single network exit for every script: rate limiting, retries, cache, spend ledger.

Usage:
    from litwf.common.fetch import get_json
    data = get_json("openalex", "/works", {"search": "x", "per_page": 1})

Credentials are injected here from sources.toml; callers never handle keys.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from . import config

RETRY_STATUS = {429, 500, 502, 503, 504}


class SourceUnavailable(RuntimeError):
    """A source is missing its credential or failed after retries."""


class BudgetPause(RuntimeError):
    """A paid source is close to its daily budget; stop and ask the user."""


class _Bucket:
    def __init__(self, rate: float):
        self.interval = 1.0 / rate if rate > 0 else 0.0
        self.next_at = 0.0
        self.lock = threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = self.next_at - now
            self.next_at = max(now, self.next_at) + self.interval
        if delay > 0:
            time.sleep(delay)


_buckets: dict[str, _Bucket] = {}
_bucket_lock = threading.Lock()
_client = httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": config.USER_AGENT})
_spend: dict[str, float] = {}
_last_remaining: dict[str, float] = {}


def _bucket(source: str) -> _Bucket:
    """Rate bucket of a source; sources with the same `bucket` key share one (arxiv + arxiv_html)."""
    cfg = config.sources()[source]
    name = cfg.get("bucket", source)
    with _bucket_lock:
        if name not in _buckets:
            rate = cfg.get("rate", 1)
            if cfg.get("auth", {}).get("optional") and not config.credential(source):
                rate = cfg.get("rate_without_key", rate)
            _buckets[name] = _Bucket(rate)
        return _buckets[name]


_tripped: set[str] = set()


def _breaker_file():
    return config.CACHE_DIR / "breaker.json"


def _breaker_state() -> dict[str, float]:
    try:
        return json.loads(_breaker_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _breaker(source: str, status: int | None = None) -> None:
    """Circuit breaker (sources with `breaker_on = [403, ...]`): after the first such status, every later request to
    the same bucket fails at once, so callers use their fallbacks instead of hammering the server. The trip is also
    stored in the cache folder and holds for `breaker_cooldown_s` across processes (each litwf command is a new
    process; without this every command sent one more request to a server that is refusing us). The file is global
    to the user, not per project: ~/.config/lit-workflow/cache/breaker.json. A successful response from the bucket
    clears its trip; `litwf doctor --reset-breaker` clears all trips by hand."""
    cfg = config.sources()[source]
    name = cfg.get("bucket", source)
    if status is None:
        if name in _tripped:
            raise SourceUnavailable(f"{source}: circuit open after an earlier refusal (HTTP 403) in this run")
        t = _breaker_state().get(name)
        cool = cfg.get("breaker_cooldown_s", 0)
        if t and cool and time.time() - t < cool:
            _tripped.add(name)
            raise SourceUnavailable(f"{source}: circuit open after a refusal (HTTP 403) "
                                    f"{int((time.time() - t) / 60)} min ago (cooldown {cool // 60} min)")
        return
    if status < 400:
        _tripped.discard(name)
        st = _breaker_state()
        if name in st:  # the server answers again: forget the earlier refusal
            st.pop(name)
            _write_breaker(st)
        return
    if status in cfg.get("breaker_on", []):
        _tripped.add(name)
        if cfg.get("breaker_cooldown_s"):
            st = _breaker_state()
            st[name] = time.time()
            _write_breaker(st)


def _write_breaker(st: dict) -> None:
    try:
        config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _breaker_file().write_text(json.dumps(st), encoding="utf-8")
    except OSError:
        pass


def reset_breaker() -> list[str]:
    """Clear every stored and in-process trip; returns the buckets that were tripped."""
    names = sorted(set(_breaker_state()) | _tripped)
    _tripped.clear()
    try:
        _breaker_file().unlink()
    except OSError:
        pass
    return names


def tripped() -> set[str]:
    return set(_tripped)


# ---------------------------------------------------------------- cache
_db_lock = threading.Lock()


def _db() -> sqlite3.Connection:
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.CACHE_DIR / "http_cache.db", check_same_thread=False)
    con.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, t REAL, body TEXT)")
    return con


_con: sqlite3.Connection | None = None


def _cache_get(k: str, ttl: float) -> str | None:
    global _con
    with _db_lock:
        _con = _con or _db()
        row = _con.execute("SELECT t, body FROM cache WHERE k=?", (k,)).fetchone()
    if row and time.time() - row[0] < ttl:
        return row[1]
    return None


def _cache_put(k: str, body: str) -> None:
    global _con
    with _db_lock:
        _con = _con or _db()
        _con.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?)", (k, time.time(), body))
        _con.commit()


def _cache_key(method: str, url: str, params: dict | None, body: Any) -> str:
    raw = json.dumps([method, url, sorted((params or {}).items()), body], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


# ---------------------------------------------------------------- auth
def _auth(source: str, params: dict, headers: dict) -> None:
    cfg = config.sources()[source]
    auth = cfg.get("auth")
    params.update(cfg.get("extra_params", {}))
    if not auth:
        return
    cred = config.credential(source)
    if not cred:
        if auth.get("optional"):
            return
        raise SourceUnavailable(f"{source}: no credential configured")
    mode = auth["mode"]
    if mode == "query":
        params[auth["param"]] = cred
    elif mode == "header":
        headers[auth["header"]] = cred
    elif mode == "bearer":
        headers["Authorization"] = f"Bearer {cred}"
    elif mode == "mailto":
        params["mailto"] = cred


def _retry_after(r: httpx.Response, attempt: int, base: float = 1.0) -> float:
    ra = r.headers.get("retry-after")
    if ra:
        try:
            return min(float(ra), 60)
        except ValueError:
            try:
                return max(0.0, min(parsedate_to_datetime(ra).timestamp() - time.time(), 60))
            except (TypeError, ValueError):
                pass
    return min(base * 2 ** attempt, 60)


def request(source: str, path: str, params: dict | None = None, *, method: str = "GET",
            json_body: Any = None, headers: dict | None = None, ttl: float = 7 * 86400,
            retries: int | None = None, base: str | None = None) -> str:
    """Send one request. Returns the response text (from cache or network).

    Retries and backoff come from sources.toml (`retries`, `backoff_s`) unless given.
    """
    cfg = config.sources()[source]
    retries = cfg.get("retries", 3) if retries is None else retries
    backoff = float(cfg.get("backoff_s", 1.0))
    url = (base or cfg["base"]).rstrip("/") + "/" + path.lstrip("/") if path else (base or cfg["base"])
    params = dict(params or {})
    headers = dict(headers or {})
    key = _cache_key(method, url, params, json_body) if ttl > 0 else None
    if key:
        hit = _cache_get(key, ttl)
        if hit is not None:
            return hit
    _breaker(source)
    _auth(source, params, headers)
    last = None
    for attempt in range(retries + 1):
        _bucket(source).wait()
        try:
            r = _client.request(method, url, params=params, headers=headers, json=json_body)
        except httpx.HTTPError as ex:
            last = f"{type(ex).__name__}"
            time.sleep(min(backoff * 2 ** attempt, 60))
            continue
        _account(source, r)
        _breaker(source, r.status_code)
        if r.status_code in RETRY_STATUS and attempt < retries:
            last = f"HTTP {r.status_code}"
            time.sleep(_retry_after(r, attempt, backoff))
            continue
        if r.status_code >= 400:
            raise SourceUnavailable(f"HTTP {r.status_code} {' '.join(config.redact(r.text[:200]).split())}")
        if key:
            _cache_put(key, r.text)
        return r.text
    raise SourceUnavailable(f"failed after {retries + 1} attempts ({last})")


def call(source: str, path: str, params: dict | None = None, *, method: str = "GET", json_body: Any = None,
         headers: dict | None = None, retries: int | None = None, base: str | None = None,
         ok_status: tuple[int, ...] = ()) -> tuple[int, dict, str]:
    """Uncached request that returns (status, headers, text). For writes and header-driven APIs (Zotero).

    Rate limit, retry and credentials as in `request`. Statuses >= 400 raise unless listed in `ok_status`.
    """
    cfg = config.sources()[source]
    retries = cfg.get("retries", 3) if retries is None else retries
    backoff = float(cfg.get("backoff_s", 1.0))
    url = (base or cfg["base"]).rstrip("/") + "/" + path.lstrip("/") if path else (base or cfg["base"])
    params = dict(params or {})
    headers = dict(headers or {})
    _breaker(source)
    _auth(source, params, headers)
    last = None
    for attempt in range(retries + 1):
        _bucket(source).wait()
        try:
            r = _client.request(method, url, params=params, headers=headers, json=json_body)
        except httpx.HTTPError as ex:
            last = f"{type(ex).__name__}"
            time.sleep(min(backoff * 2 ** attempt, 60))
            continue
        _account(source, r)
        _breaker(source, r.status_code)
        if r.status_code in RETRY_STATUS and attempt < retries:
            last = f"HTTP {r.status_code}"
            time.sleep(_retry_after(r, attempt, backoff))
            continue
        if r.status_code >= 400 and r.status_code not in ok_status:
            raise SourceUnavailable(f"HTTP {r.status_code} {' '.join(config.redact(r.text[:200]).split())}")
        return r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.text
    raise SourceUnavailable(f"failed after {retries + 1} attempts ({last})")


def get_json(source: str, path: str, params: dict | None = None, **kw) -> Any:
    return json.loads(request(source, path, params, **kw))


def post_json(source: str, path: str, body: Any, params: dict | None = None, **kw) -> Any:
    return json.loads(request(source, path, params, method="POST", json_body=body, **kw))


# ---------------------------------------------------------------- spend
def _account(source: str, r: httpx.Response) -> None:
    cfg = config.sources()[source]
    ch, rh = cfg.get("cost_header"), cfg.get("remaining_header")
    if ch and r.headers.get(ch):
        _spend[source] = _spend.get(source, 0.0) + float(r.headers[ch])
    if rh and r.headers.get(rh):
        rem = float(r.headers[rh])
        _last_remaining[source] = rem
        if rem < cfg.get("pause_below_usd", 0):
            raise BudgetPause(f"{source}: only ${rem:.3f} left today; stop and ask the user")


def spend() -> dict[str, float]:
    """USD spent per source in this process (cache hits cost nothing)."""
    return dict(_spend)


def remaining() -> dict[str, float]:
    return dict(_last_remaining)
