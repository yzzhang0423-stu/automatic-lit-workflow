# Changelog

## 0.8.1 (2026-12-03)
- Repository and marketplace renamed to `automatic-lit-workflow` (install: `/plugin marketplace add yzzhang0423-stu/automatic-lit-workflow`, then `/plugin install lit-workflow@automatic-lit-workflow`). The plugin name and its commands are unchanged.

## 0.8.0 (2026-12-03): first public release
- Portable setup: no machine-specific paths. Projects default to `~/lit-workflow-projects` (`LITWF_PROJECTS`); the launcher picks `LITWF_PYTHON`, `~/.config/lit-workflow/venv`, or `python3`; `requirements.txt` added.
- Gemini: the official Gemini CLI is supported (`[gemini] backend`, `cli_model`, `LITWF_GEMINI_CMD`); the agy-ask backend is kept. `deep` runs as `critique` with the official CLI.
- Zotero: the top-level collection is found by name or created on the first confirmed push (`collection_key` optional); `zotero-mcp` is found on PATH or via `LITWF_ZOTERO_MCP`.
- Skills no longer depend on locally installed third-party skills; any literature-search MCP present is used.
- Marketplace manifest at the repository root; MIT licence; English and Chinese READMEs.

## 0.7.2 (2026-12-03)
- S5 extraction: a field may cite up to 3 verbatim quotes. The rule travels in each batch file (`quote_rules`) and in the spawn prompt.
- The value-support check accepts names from the paper's abstract, and acronyms the paper defines (when the quote carries the defining words), as context. Numbers and protocol categories still need the quotes.
- Merge reads full texts from the project's own folder after a project is copied.
- On the trial copy, values flagged for review dropped from 99 to 37.

## 0.7.1 (2026-12-02): independent review fixes
- Translated titles are accepted only when one record states the link.
- Identifiers that an audit marked wrong are not "known" to the gap gate.
- Stricter and fairer S5 value checks: every number, notes, units, number words, acronyms.
- Gate 7 and `reading-plan` read the current outline disagreements.
- The G2 skip is re-checked by the gate.
- `verify --recheck-titles` touches only `needs_ruling` rows.
- Extract-review rulings are keyed by their quote.
- arXiv breaker: a success clears it; added `doctor --reset-breaker`.
- arXiv queries are sanitized for OpenAlex filters.

## 0.7.0 (2026-12-02): full-trial feedback
- S5 checks that each value is supported by its quote.
- New `litwf reading-plan`; step-7 outline comparison counts only top-N or group differences.
- On-topic most-cited lists in `clusters_summary`.
- `litwf commit` refuses on a failing gate unless `--wip`.
- G2 model and skip are configurable; `gemini-dispose --add <ids>`.
- Seed grammar: C may be a dataset or resource paper; B accepts inference/analysis code.
- Translated-title recognition; the gap gate checks identifiers.

## 0.6.1 (2026-12-02): first full end-to-end run, all seven gates passed (17 fixes)
- Hard checks: repos supplied with `--repo`, data-repository DOIs, trainer files, anchors.
- Field extraction uses the protocol's own fields, never names from the agent definition.
- Louvain leftovers are attached to clusters; Track C biomedical filter; OpenAlex future years corrected.
- arXiv refusal falls back to OpenAlex counts; new `refs-list`; '.' resolves from project subfolders.
- On-topic library; abstracts fetched before screening; Zotero push prints counts only.
- Parseable Gemini additions; gate 7 continuation lines.

## 0.6.0 (2026-12-02): open issues from the P3–P5 build

## 0.5.1 (2026-12-01): review fixes for P3–P5 (15 issues; offline tests block HTTP)

## 0.5.0 (2026-12-01): P5, steps 5–7
Screening, Zotero, reading plan.

## 0.4.0 (2026-12-01): P4, steps 3–4
Citation network and verification.

## 0.3.0 (2026-12-01): P3, step 2
Seed papers.

## 0.2.x (2026-12-01): P1–P2
Health check, scoping, CLI, source clients, audit, gates; P2 trial fixes; user anchor check before step 2.
