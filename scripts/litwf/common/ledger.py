"""funnel_log.md: per-step counts, fallbacks and spend, appended in plain Markdown."""
from __future__ import annotations

from pathlib import Path

from . import state


def log(root: Path, step: str, lines: list[str]) -> None:
    with open(root / "funnel_log.md", "a", encoding="utf-8") as f:
        f.write(f"\n## {step} ({state.now()})\n\n")
        for ln in lines:
            f.write(f"- {ln}\n")


def record_spend(root: Path, step: str, spent: dict[str, float]) -> None:
    from . import fetch  # local import: fetch imports config only
    for name in sorted(fetch.tripped()):
        st = state.load(root)
        if not any(d["source"] == name for d in st["degraded"]):
            state.add_degraded(root, name, "server refused requests (HTTP 403): circuit breaker opened, fallbacks used "
                                           "for the rest of the run; retest later with a single request")
            log(root, step, [f"fallback: {name} refused (HTTP 403); circuit breaker opened"])
    if not spent:
        return
    state.add_spend(root, spent)
    log(root, step, [f"spend {k}: ${v:.4f}" for k, v in sorted(spent.items())])
