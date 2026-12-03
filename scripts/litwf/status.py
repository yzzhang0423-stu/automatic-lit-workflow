"""Show project status: step, stage, pending decisions, fallbacks, spend."""
from __future__ import annotations

import json

from .common import config, state


def list_projects() -> list[str]:
    root = config.PROJECTS_ROOT
    return sorted(p.name for p in root.iterdir() if (p / "state.json").exists()) if root.exists() else []


def main(args) -> int:
    if not args.project:
        names = list_projects()
        print(f"Projects in {config.PROJECTS_ROOT}:" if names else f"No projects yet in {config.PROJECTS_ROOT}.")
        for n in names:
            st = state.load(config.PROJECTS_ROOT / n)
            print(f"- {n}: step {st['step']}, stage {st['stage']}, pending {len(st['pending'])}")
        return 0
    root = state.project_dir(args.project)
    st = state.load(root)
    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=1))
        return 0
    print(f"# {st['project']}\n\nstep {st['step']} · stage {st['stage']} · round {st['round']} · created {st['created']}\n")
    print("## Waiting for you" if st["pending"] else "## Waiting for you\n\n(nothing)")
    for p in st["pending"]:
        print(f"- [{p['key']}] {p['question']}")
    print("\n## Decisions")
    for d in st["decisions"][-10:]:
        print(f"- {d['t']} {d['key']}: {d['value']}")
    if st["degraded"]:
        print("\n## Fallbacks in use")
        for d in st["degraded"]:
            print(f"- {d['source']}: {d['effect']}")
    print("\n## Spend (USD)\n" + (", ".join(f"{k} {v:.4f} USD" for k, v in st["spend"].items()) or "none"))
    tok = st.get("tokens", {})
    if tok:
        print("\n## Model tokens\n" + "\n".join(f"- {k}: {v:,}" for k, v in tok.items())
              + f"\n- total: {sum(tok.values()):,}")
    return 0
