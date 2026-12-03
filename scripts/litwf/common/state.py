"""Project workspace and state.json."""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import config

STEP_DIRS = ["00_protocol", "01_scoping", "02_seeds", "03_network", "04_library", "05_screen",
             "06_zotero", "07_reading"]


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def slugify(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", name.strip().lower()).strip("-")
    return s[:48] or "project"


def project_dir(name: str) -> Path:
    """Resolve a project argument: absolute path, a path relative to the current
    directory that holds a project (e.g. "." inside the project), or a bare name
    under PROJECTS_ROOT."""
    p = Path(name).expanduser()
    if p.is_absolute():
        return p
    local = (Path.cwd() / p).resolve()
    named = config.PROJECTS_ROOT / name
    if local.is_dir() and not (named / "state.json").exists():
        for d in (local, *local.parents):  # "." also works from a project subfolder
            if (d / "state.json").exists():
                return d
    return named


def load(root: Path) -> dict:
    f = root / "state.json"
    if not f.exists():
        raise SystemExit(f"litwf: no project at {root} (no state.json). Pass the project "
                         f"name printed by `litwf init`, its absolute path, or `.` from inside it.")
    return json.loads(f.read_text(encoding="utf-8"))


def create(name: str) -> Path:
    root = project_dir(slugify(name) if not Path(name).is_absolute() else name)
    if (root / "state.json").exists():
        raise FileExistsError(f"project already exists: {root}")
    for d in STEP_DIRS:
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "01_scoping" / "research_notes").mkdir(exist_ok=True)
    (root / "01_scoping" / "reports").mkdir(exist_ok=True)
    st = {"project": root.name, "created": now(), "step": 1, "stage": "S1.0", "round": 0,
          "decisions": [], "pending": [], "spend": {}, "tokens": {}, "degraded": [], "history": []}
    save(root, st)
    (root / "funnel_log.md").write_text(f"# Funnel log: {root.name}\n\n", encoding="utf-8")
    (root / ".gitignore").write_text("*.db\ncache/\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=False)
    return root


def save(root: Path, st: dict) -> None:
    tmp = root / "state.json.tmp"
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(root / "state.json")


def set_stage(root: Path, stage: str, step: int | None = None) -> dict:
    st = load(root)
    st["history"].append({"t": now(), "from": st["stage"], "to": stage})
    st["stage"] = stage
    if step is not None:
        st["step"] = step
    save(root, st)
    return st


def decide(root: Path, key: str, value: str) -> dict:
    """Record one of the user's decisions (with time)."""
    st = load(root)
    st["decisions"].append({"t": now(), "key": key, "value": value})
    st["pending"] = [p for p in st["pending"] if p.get("key") != key]
    save(root, st)
    return st


def add_pending(root: Path, key: str, question: str) -> dict:
    st = load(root)
    st["pending"] = [p for p in st["pending"] if p.get("key") != key]
    st["pending"].append({"t": now(), "key": key, "question": question})
    save(root, st)
    return st


def add_degraded(root: Path, source: str, effect: str) -> dict:
    st = load(root)
    if not any(d["source"] == source for d in st["degraded"]):
        st["degraded"].append({"t": now(), "source": source, "effect": effect})
    save(root, st)
    return st


def add_spend(root: Path, spent: dict[str, float]) -> dict:
    st = load(root)
    for k, v in spent.items():
        st["spend"][k] = round(st["spend"].get(k, 0.0) + v, 6)
    save(root, st)
    return st


def add_tokens(root: Path, label: str, n: int) -> dict:
    """Record model tokens (Claude subagents, Gemini) under state['tokens'][label]."""
    st = load(root)
    tok = st.setdefault("tokens", {})
    tok[label] = tok.get(label, 0) + int(n)
    save(root, st)
    return st


def decision(st: dict, key: str) -> str | None:
    vals = [d["value"] for d in st["decisions"] if d["key"] == key]
    return vals[-1] if vals else None


def commit(root: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=root, check=False)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, check=False,
                   capture_output=True)
