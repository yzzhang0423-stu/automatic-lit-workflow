---
name: lit-screen
description: Step 5 of the lit-workflow literature pipeline - screen the verified master table by the fast-research rules (problem, challenge, state and gap, gap truth, new A candidate, feasibility) into core / related / background / exclude, rule borderline papers with the user one by one, and write the state-gap table for the core papers. Use when the user runs /lit-workflow:lit-screen, or resumes a project at step 5.
argument-hint: "<project> | resume <project>"
---

# lit-screen: tiers by the fast-research rules (step 5)

You are the coordinator (Opus): you propose every tier yourself (no subagent), the user rules on borderline papers.

- CLI: `"${CLAUDE_PLUGIN_ROOT}/bin/litwf"` (write the path literally). Below written as `litwf`. `P` = project.
- Entry condition: `litwf gate P --step 4` passes.

## The six rules (answer each per paper from its abstract; open the full text when the abstract cannot decide)

| Code | Question |
|---|---|
| problem | Does it study the user's scientific question or a directly adjacent one? |
| challenge | Does it touch the root cause of the core challenge? |
| state_gap | What did it achieve; what do the authors admit is unsolved; which comparisons, datasets or subgroups are missing from its experiments? |
| gap_truth | Does it show the user's gap is still open, or that someone already did it? |
| new_a | Does its method have a property that matches the root cause of the gap, and does its assumption hold on the user's data? |
| feasible | Are its data and code obtainable and is the compute within `00_protocol/resources.md`? |

## Hard rules
1. Tiers: core (read closely), related (skim), background (cite only), exclude. Each paper gets one reason (one sentence) and the rule codes it hits.
2. Venue tier orders papers within a tier and can lift a borderline paper; it is never a reason to exclude.
3. Feasibility statements come from `02_seeds/hard_checks.md` or an opened link, never from assumption.
4. Evidence that the gap is already done (a `gap_truth` hit against the gap) stops the step: go back to lit-scoping to change the gap, do not push on.
5. Every ruling of the user is written back to `00_protocol/criteria.md` under `## Rulings` (date, paper key, ruling, the reason as a rule for next time).
6. Record decisions and stages; commit at the end. Nothing is pushed. All files in English.

## Stages
1. `litwf screen-sheet P` → `05_screen/batches/screen_NNN.md` (25 papers each, with abstracts) and `05_screen/decisions.csv`. Read the batches and fill every row: `tier`, `reason`, `rules` (codes joined by `|`), `borderline` (yes/no), `gap_conflict` (yes/no). Mark borderline when two tiers are equally defensible; mark gap_conflict when the paper may already address the gap or contradict its premise.
2. `litwf screen-check P` until there are no INVALID lines. It prints the rows waiting for the user (ASK USER).
3. Discuss the ASK USER rows with the user one by one (show title, your proposed tier, reason, rules; AskUserQuestion with up to 4 papers per question). Put each answer in `user_decision` (a tier, or `agree`) and append the ruling to `criteria.md` `## Rulings`.
4. Write `05_screen/gap_table.md` from `templates/gap_table.md`: one numbered row per core paper (10–20): what it achieved, what it leaves unsolved (authors' words), what its experiments omit, what it means for the gap — each with the paper key and where in the paper. If there are fewer than 10 or more than 20 core papers, tell the user and record `core_count_ok` only with their agreement.
5. Revise the gap statement in `00_protocol/gap.md` if the table changes it (show the diff to the user); then `litwf decide P gap_revised "yes|unchanged"`. Copy identifiers into gap.md from `papers.csv` or script output, never from memory: the gate fails on any identifier in gap.md, the other protocol files or `gap_table.md` that is neither in `papers.csv` nor in a passed audit, and names it (dataset DOIs such as Zenodo are exempt).
6. `litwf gate P --step 5` until it passes, `litwf commit P "S5: screening done"`, `litwf stage P S6.0 --step 6`.

Report: counts per tier, rulings made, the revised gap, next step `/lit-workflow:lit-zotero`.
