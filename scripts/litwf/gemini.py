"""Gemini cross-check through a Gemini command-line tool. Calls are serial.

Backends (config.GEMINI_CMD; [gemini] backend in limits.toml, default "auto" = guessed from the command name):
  gemini-cli  the official Gemini CLI (`gemini -p <prompt> [-m <model>]`); model from [gemini] cli_model, empty =
              the CLI's default. No deep-research mode: `deep` runs as `critique`.
  agy-ask     an Antigravity wrapper taking `-n -m <model> <prompt>`; models from critique_model / g2_model.

    litwf gemini deep     --project P --prompt-file F --out 01_scoping/gemini/deep.md
    litwf gemini critique --project P --prompt-file F --out 01_scoping/gemini/critique.md

deep:     gemini-pro-orchestrator-neon + its own deep-research skill (4 subagents on `pro`; ~8 min,
          ~100k tokens; tested 2026-12-01: ~10 % wrong identifiers, mostly invented PMIDs).
critique: one gemini-4-neon-high answer. Used as the fallback when deep fails.
Every identifier Gemini returns must go through `litwf audit` before use.

    litwf gemini critique --project P --checkpoint G2 ...   step-2 G2 settings from [gemini] in limits.toml:
          g2_model (a cheaper model may be set there) and g2_skip_when_g1_empty (skip G2 when G1 added no
          paper and left nothing to web-check; writes 02_seeds/gemini/G2_skipped.json, accepted by the gate)
    --model M overrides the model of any call.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

from .common import config, ledger, state

MODELS = {"deep": "gemini-pro-orchestrator-neon", "critique": "gemini-4-neon-high"}
ONE_TURN = ("Answer completely in this single turn. Do not write a plan or plan artifact, do not ask for approval or "
            "confirmation, and do not ask follow-up questions: make reasonable assumptions and state them.\n\n")
STALL = re.compile(r"(approve the plan|confirm whether you approve|please confirm|before i (run|proceed)|"
                   r"implementation_plan\.md)", re.I)
DEEP_PREFIX = ("Use your `deep-research` skill. Spawn parallel research subagents as the skill describes; "
               "use the strongest model option available to them (\"pro\"). Do not use colab tools, do not run shell "
               "commands, do not write files: return everything in your final answer.\n\n")
RULES = ("\n\nHard rules:\n- Every paper you cite must carry an identifier (DOI, PMID or arXiv id) that you obtained "
         "from a search result in this session; never write one from memory. If you have none, write \"no identifier\".\n"
         "- Mark claims you could not confirm as \"unverified\".\n"
         "- End with a section \"Process report\": subagents spawned, model of each, searches used, wall time.")


def gemini_cfg() -> dict:
    return config.limits().get("gemini", {})


def g1_found_nothing(root: Path) -> tuple[bool, str]:
    """True when G1's dispositions added no paper and left nothing open: no 'to_add', no web-check, no recheck, no
    empty disposition. Read from dispositions_G1.csv when present (review v0.7.1: the overlap.json summary had no
    to_add count, so open to_add claims looked like 'nothing found'), else from overlap.json."""
    gd = root / "02_seeds" / "gemini"
    csv_p = gd / "dispositions_G1.csv"
    if csv_p.exists():
        import csv
        with open(csv_p, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        cnt = {k: sum(r["disposition"] == k for r in rows) for k in ("added", "to_add", "web-check")}
        open_ = sum(r["disposition"] == "" or r["disposition"].startswith("recheck") for r in rows)
        nothing = not (cnt["added"] or cnt["to_add"] or cnt["web-check"] or open_)
        return nothing, (f"G1: {len(rows)} claims, added {cnt['added']}, to_add {cnt['to_add']}, "
                         f"web-check {cnt['web-check']}, open {open_}")
    p = gd / "overlap.json"
    g1 = json.loads(p.read_text(encoding="utf-8")).get("G1") if p.exists() else None
    if not g1:
        return False, "no G1 dispositions yet"
    nothing = not g1.get("added") and not g1.get("web_check") and not g1.get("to_add")
    return nothing, f"G1: {g1.get('claims')} claims, added {g1.get('added')}, web-check {g1.get('web_check')}"


def g2_skip_valid(root: Path) -> tuple[bool, str]:
    """A recorded G2 skip still holds: the config still allows it and G1 still found nothing (a later
    `gemini-dispose --add` or a config change makes it stale)."""
    if not gemini_cfg().get("g2_skip_when_g1_empty", True):
        return False, "stale G2 skip: g2_skip_when_g1_empty is now false in config/limits.toml; run G2"
    nothing, why = g1_found_nothing(root)
    return (True, why) if nothing else (False, f"stale G2 skip: G1 no longer found nothing ({why}); run G2")


def skipped_g2(root: Path) -> dict | None:
    p = root / "02_seeds" / "gemini" / "G2_skipped.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def backend() -> str:
    b = gemini_cfg().get("backend", "auto")
    if b != "auto":
        return b
    return "agy-ask" if Path(config.GEMINI_CMD or "x").name.startswith("agy") else "gemini-cli"


def call(mode: str, prompt: str, timeout: int, model: str | None = None) -> tuple[int, str, str]:
    if not config.GEMINI_CMD:
        return 127, "", "no Gemini CLI found (install `gemini` or set LITWF_GEMINI_CMD)"
    text = ONE_TURN + (DEEP_PREFIX if mode == "deep" else "") + prompt + RULES
    if backend() == "agy-ask":
        cmd = [config.GEMINI_CMD, "-n", "-m", model or MODELS[mode], text]
    else:
        m = gemini_cfg().get("cli_model", "")
        cmd = [config.GEMINI_CMD, "-p", text] + (["-m", m] if m else [])
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"


def main(args) -> int:
    root = state.project_dir(args.project)
    out = Path(args.out) if Path(args.out).is_absolute() else root / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    mode = args.mode
    cfg = gemini_cfg()
    if mode == "deep" and backend() != "agy-ask":
        mode = "critique"  # the official CLI has no deep-research skill
    model = getattr(args, "model", None) or (cfg.get("critique_model") if mode == "critique" else None)
    if getattr(args, "checkpoint", None) == "G2":
        nothing, why = g1_found_nothing(root)
        if cfg.get("g2_skip_when_g1_empty") and nothing:
            rec = {"skipped": True, "reason": f"g2_skip_when_g1_empty = true and {why}", "t": state.now()}
            p = root / "02_seeds" / "gemini" / "G2_skipped.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(rec, indent=1), encoding="utf-8")
            ledger.log(root, "gemini G2 skipped", [rec["reason"]])
            print(json.dumps(rec))
            return 0
        model = getattr(args, "model", None) or cfg.get("g2_model") or model
    t = time.time()
    rc, stdout, stderr = call(mode, prompt, args.timeout, model)
    if rc == 0 and STALL.search(stdout[-1500:]):
        ledger.log(root, f"gemini {mode} stalled", ["asked for approval instead of answering; retrying once"])
        rc, stdout, stderr = call(mode, prompt + "\n\nThe plan is approved. Execute it now and give the final answer.",
                                  args.timeout, model)
        if rc == 0 and STALL.search(stdout[-1500:]):
            rc = 3
    if (rc != 0 or not stdout.strip()) and mode == "deep":
        ledger.log(root, "gemini deep failed", [stderr.strip()[-200:] or f"exit {rc}", "falling back to critique"])
        mode = "critique"
        model = getattr(args, "model", None) or cfg.get("critique_model")
        rc, stdout, stderr = call(mode, prompt, args.timeout, model)
    meta_line = next((ln for ln in stderr.splitlines() if ln.startswith("[agy-ask]")), "")
    meta = dict(re.findall(r"(\w+)=(\S+)", meta_line))
    used = (model or MODELS[mode]) if backend() == "agy-ask" else (cfg.get("cli_model") or "cli default")
    meta.update({"mode": mode, "model": used, "exit": rc, "wall_s": round(time.time() - t)})
    if rc != 0 or not stdout.strip():
        state.add_degraded(root, "gemini", f"Gemini CLI failed ({stderr.strip()[-120:]}); review skipped")
        print(json.dumps(meta))
        return 1
    out.write_text(stdout, encoding="utf-8")
    out.with_suffix(".meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    try:
        state.add_tokens(root, f"gemini {mode} ({used})", int(meta.get("tokens", 0)))
    except ValueError:
        pass
    ledger.log(root, f"gemini {mode}", [f"model {used}, tokens {meta.get('tokens')}, "
                                         f"{meta['wall_s']} s, output {out.relative_to(root)}"])
    print(json.dumps(meta))
    return 0
