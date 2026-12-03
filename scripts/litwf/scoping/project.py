"""Project lifecycle commands used by the skills: init, stage, decide, pending, degraded, commit."""
from __future__ import annotations

from ..common import ledger, state


def init(args) -> int:
    root = state.create(args.name)
    ledger.log(root, "S1.0 init", [f"project created at {root}"])
    state.commit(root, "S1.0: create project")
    print(root)
    return 0


def stage(args) -> int:
    root = state.project_dir(args.project)
    st = state.set_stage(root, args.stage, args.step)
    print(f"{st['project']}: step {st['step']} stage {st['stage']}")
    return 0


def decide(args) -> int:
    root = state.project_dir(args.project)
    state.decide(root, args.key, args.value)
    ledger.log(root, f"decision {args.key}", [args.value])
    print(f"recorded {args.key}")
    return 0


def pending(args) -> int:
    root = state.project_dir(args.project)
    state.add_pending(root, args.key, args.question)
    print(f"pending {args.key}")
    return 0


def degraded(args) -> int:
    root = state.project_dir(args.project)
    state.add_degraded(root, args.source, args.effect)
    ledger.log(root, "fallback", [f"{args.source}: {args.effect}"])
    print(f"degraded {args.source}")
    return 0


def gate_failures(root) -> tuple[str, list[str]]:
    """(scope, failing checks) of the current step's exit gate. Step 2 is checked only up to its current stage
    (S2.<n> -> stages S0..S<n>), so the commits the skill asks for after S2, S5 and S7 are not blocked by later
    stages."""
    from .. import gate
    st = state.load(root)
    step, stage = int(st.get("step") or 1), str(st.get("stage") or "")
    fn = gate.STEPS.get(step)
    if fn is None:
        return f"step {step}", []
    if step == 2 and stage.startswith("S2."):
        sub = stage.split(".", 1)[1]
        checks, scope = (fn(root, f"S{sub}"), f"step 2 up to S{sub}") if sub.isdigit() else (fn(root), "step 2")
    else:
        checks, scope = fn(root), f"step {step}"
    return scope, [f"{n} ({d})" if d else n for n, ok, d in checks if not ok]


def commit(args) -> int:
    root = state.project_dir(args.project)
    scope, failing = gate_failures(root)
    if failing:
        print(f"WARNING: the gate for {scope} fails ({len(failing)} check(s)):")
        for f in failing:
            print(f"  FAIL  {f}")
        if not getattr(args, "wip", False):
            print("Not committed. Fix the checks (`litwf gate`), or commit work in progress explicitly with --wip "
                  "(the message gets a '[gate failing]' suffix).")
            return 1
        ledger.log(root, "commit with failing gate", [f"{args.message}: {scope}, {len(failing)} failing"])
        state.commit(root, f"{args.message} [gate failing]")
        print("committed (--wip, gate failing)")
        return 0
    state.commit(root, args.message)
    print(f"committed (gate for {scope} passes)")
    return 0


def tokens(args) -> int:
    root = state.project_dir(args.project)
    st = state.add_tokens(root, args.label, args.n)
    ledger.log(root, "tokens", [f"{args.label}: {args.n}"])
    print(f"tokens total {sum(st['tokens'].values())}")
    return 0
