"""Configuration and secrets.

Secrets are read only here and are never printed. Use `redact()` on any text that may echo a
request (error bodies, URLs) before showing or logging it.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tomllib
from functools import lru_cache
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = PLUGIN_ROOT / "config"
USER_DIR = Path(os.environ.get("LITWF_HOME", Path.home() / ".config" / "lit-workflow"))
KEYS_FILE = USER_DIR / "keys.env"
OPENREVIEW_TOKEN_FILE = USER_DIR / "openreview_token"
SIDEKICK_KEY_FILE = Path.home() / ".config" / "scholar-sidekick" / "api_key"
CACHE_DIR = USER_DIR / "cache"
PROJECTS_ROOT = Path(os.environ.get("LITWF_PROJECTS", Path.home() / "lit-workflow-projects"))
PYTHON = sys.executable  # chosen by bin/litwf: $LITWF_PYTHON, else ~/.config/lit-workflow/venv, else python3
# Gemini cross-check command. LITWF_GEMINI_CMD wins; otherwise `agy-ask` (Antigravity CLI wrapper) or the official
# `gemini` CLI found on PATH. See scripts/litwf/gemini.py and the README.
GEMINI_CMD = os.environ.get("LITWF_GEMINI_CMD") or shutil.which("agy-ask") or shutil.which("gemini") or ""
USER_AGENT = "lit-workflow/0.1"


@lru_cache(maxsize=None)
def toml(name: str) -> dict:
    with open(CONFIG_DIR / f"{name}.toml", "rb") as f:
        return tomllib.load(f)


def sources() -> dict:
    return toml("sources")


def limits() -> dict:
    return toml("limits")


@lru_cache(maxsize=1)
def keys() -> dict:
    out: dict[str, str] = {}
    if KEYS_FILE.exists():
        for ln in KEYS_FILE.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                v = v.strip().strip('"').strip("'")
                if v:
                    out[k.strip()] = v
    return out


def _read(path: Path) -> str | None:
    try:
        v = path.read_text(encoding="utf-8").strip()
        return v or None
    except OSError:
        return None


@lru_cache(maxsize=1)
def gh_token() -> str | None:
    try:
        r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


LOADERS = {
    "openreview_token": lambda: _read(OPENREVIEW_TOKEN_FILE),
    "sidekick_key": lambda: _read(SIDEKICK_KEY_FILE),
    "gh_token": gh_token,
}


def credential(source: str) -> str | None:
    """Return the credential for a source from sources.toml, or None."""
    auth = sources().get(source, {}).get("auth")
    if not auth:
        return None
    if "loader" in auth:
        return LOADERS[auth["loader"]]()
    k = keys()
    return k.get(auth.get("key", "")) or k.get(auth.get("alt_key", ""))


def secret_values() -> list[str]:
    vals = [v for v in keys().values() if len(v) >= 8]
    for loader in ("openreview_token", "sidekick_key"):
        v = LOADERS[loader]()
        if v:
            vals.append(v)
    return vals


def redact(text: object) -> str:
    s = str(text)
    for v in secret_values():
        s = s.replace(v, "***")
    return s


def file_mode_ok(path: Path) -> bool | None:
    """True if the file exists and is not readable by group/others."""
    if not path.exists():
        return None
    return (path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO)) == 0
