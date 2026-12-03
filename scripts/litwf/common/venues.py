"""Venue priority tiers (config/venue_tiers.toml). Tiers only order papers; they never exclude one."""
from __future__ import annotations

import fnmatch
import re

from . import config

LABELS = {1: "Tier1", 2: "Tier2", 3: "Tier3", 4: "Conf", 9: "none"}


def tier(*venues: str | None) -> int:
    """1-3 journal tiers, 4 priority conference, 9 none. Several venue strings may be given (all are tried)."""
    cfg = config.toml("venue_tiers")
    j, c = cfg["journals"], cfg["conferences"]
    best = 9
    for v in venues:
        if not v:
            continue
        name = " ".join(str(v).split())
        low = name.lower()
        if any(fnmatch.fnmatch(low, p.lower()) for p in j.get("exclude", [])):
            continue
        for t, key in ((1, "tier1"), (2, "tier2"), (3, "tier3")):
            if any(fnmatch.fnmatch(low, p.lower()) for p in j.get(key, [])):
                best = min(best, t)
        for acr in c.get("priority", []):
            if re.search(rf"\b{re.escape(acr.lower())}\b", low) or \
                    any(n in low for n in c.get("names", {}).get(acr, [])):
                best = min(best, 4)
    return best


def label(*venues: str | None) -> str:
    return LABELS[tier(*venues)]
