---
name: lit-reading
description: Step 7 of the lit-workflow literature pipeline - Claude and Gemini each write an independent outline of the selected papers (thematic groups, one-line position per paper, reading order with reasons), a script compares them, disagreements are resolved with the user, and the result is a reading plan with a notes folder and an idea log; then the user reads and discusses every 3-5 papers. Use when the user runs /lit-workflow:lit-reading, or resumes a project at step 7.
argument-hint: "<project> | resume <project>"
---

# lit-reading: outlines → reading plan (step 7)

You are the coordinator (Opus). You and Gemini outline independently; the script compares; the user rules on large differences and then reads.

- CLI: `"${CLAUDE_PLUGIN_ROOT}/bin/litwf"` (write the path literally). Below written as `litwf`. `P` = project.
- Templates: `${CLAUDE_SKILL_DIR}/templates/`.
- Entry condition: `litwf gate P --step 6` passes (or the Zotero fallback is recorded).

## Hard rules
1. Papers are referred to by their P-number from `07_reading/pack.md`. Any new paper either outline suggests goes through `litwf refs` + `litwf audit` (claims mode for Gemini) before it is mentioned, and is added to the library only by rerunning steps 4–5 for it.
2. Gemini does no support analysis: its one-line positions are leads. Positions in the reading plan come from the abstracts and the gap table.
3. Write your outline **before** reading Gemini's, so the two stay independent.
4. Ordering criteria, in this order: directness to the gap; foundational work of a main lineage or the strongest baseline; reproducibility; venue tier; recency.
5. Writing Claude's discussion notes back into Zotero notes needs the user's yes each time (MCP write, lit-workflow collection only).
6. Record decisions; commit at the end. Nothing is pushed. All files in English; talk to the user in their language.

## Stages
1. `litwf reading-pack P` → `07_reading/pack.md` (core + related papers as P1..Pn), `gemini_prompt.md`, `notes/`, `idea_log.md`.
2. Write `07_reading/outline_claude.md` from `templates/outline.md` (all papers, the required table format), using the abstracts, `05_screen/gap_table.md` and `03_network/lineage.md`.
3. `litwf gemini critique --project P --prompt-file 07_reading/gemini_prompt.md --out 07_reading/outline_gemini.md` (background, a few minutes). If Gemini added `## Suggested additions`, run `litwf gemini-claims` + `litwf audit` on them and list the passing ones for the user as candidates (not in the plan yet).
4. `litwf reading-compare P` → `07_reading/disagreements.md` with a resolution table. A disagreement is a paper in the top N of one outline but not of the other (`compare_top_n` in `config/limits.toml`, default 15), a paper put in a different group (groups are matched by their largest overlap, so one outline splitting the other's group is not a disagreement), or a paper missing from one outline. Order shifts below the top N are not disagreements. Fill `Take` in every row: `claude`, `gemini`, `mean` (mean of the two ranks) or `#<n>` (an explicit place), and a one-line `Reason` that says whose decision it is. Take the agreeing view directly; for a real disagreement show both reasons to the user side by side and record their ruling.
5. `litwf reading-plan P` → `07_reading/reading_plan.md` (+ `reading_plan.json`): groups with Claude's group names, the reading order (agreed papers at the mean of their two ranks, disagreements as resolved), the reason for each place, open full text yes/no, Gemini's audited additions as candidates (not in the plan), the note template and the discussion rhythm. It refuses while a row has no `Take`, and never overwrites a plan you wrote by hand (it writes `reading_plan_new.md` then). Do not write the plan with your own scripts; to change it, edit the outlines or the resolutions and rerun.
6. Show the plan; on yes `litwf decide P reading_plan_confirmed "yes"`, `litwf gate P --step 7` until it passes, then `litwf commit P "S7: reading plan"` (commit checks the gate itself).
7. Reading phase (ongoing): the user reads in order and writes one note per paper in `07_reading/notes/` or in Zotero; every 3–5 papers discuss with the user (read their Zotero notes and highlights with the Zotero MCP), update the gap, reorder the rest, and add an entry to `idea_log.md`. If a discussion shows a hole in the literature, go back to step 2 or 3 for a targeted search.

Report: groups, the first five papers to read and why, disagreements and how they were resolved, Gemini tokens (`litwf status P`).
