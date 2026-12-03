"""OpenReview login. The USER runs this in a terminal; Claude must never run it or see the password.

Saves only the token (~1 day validity) to ~/.config/lit-workflow/openreview_token (mode 600).
"""
from __future__ import annotations

import getpass
import os

import httpx

from ..common import config


def main(args) -> int:
    uid = input("OpenReview login email: ").strip()
    pw = getpass.getpass("OpenReview password (hidden): ")
    r = httpx.post(config.sources()["openreview"]["base"] + "/login", json={"id": uid, "password": pw},
                   headers={"User-Agent": config.USER_AGENT}, timeout=30)
    del pw
    if r.status_code != 200:
        print(f"Login failed: HTTP {r.status_code} {r.json().get('message', '')[:120]}")
        return 1
    config.USER_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(config.OPENREVIEW_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(r.json()["token"])
    os.chmod(config.OPENREVIEW_TOKEN_FILE, 0o600)
    print(f"Logged in. Token saved to {config.OPENREVIEW_TOKEN_FILE} (mode 600). Tell Claude you are logged in.")
    return 0
