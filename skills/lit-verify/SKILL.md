---
name: lit-verify
description: Step 4 of the lit-workflow literature pipeline - merge seeds, extracted papers and cluster representatives into a master table, swap preprints for published versions, and verify every entry in four script stages (Scholar Sidekick audit with retractions, field check against Crossref/arXiv, open access, merged report), with venue tiers; the user rules on suspect entries. Use when the user runs /lit-workflow:lit-verify, or resumes a project at step 4.
argument-hint: "<project> | resume <project>"
---

# lit-verify: master table and verification (step 4)

You are the coordinator (Opus). Scripts build and check the table; you read the report and bring the suspect entries to the user.

- CLI: `"${CLAUDE_PLUGIN_ROOT}/bin/litwf"` (write the path literally). Below written as `litwf`. `P` = project name, absolute path, or `.` inside it.
- Entry condition: `litwf gate P --step 3` passes.

## Hard rules
1. Entries come only from the graph and from Crossref / PubMed / arXiv / S2 records fetched by scripts. Never type a field by hand; corrections come from the authoritative record.
2. **Citation checks confirm identity only** (exists, not retracted, is the paper named, fields correct). They do not check what a paper says.
3. A paper is never called fabricated because of `not_found` or an upstream error: it is retried, then searched by title in Crossref, then listed as "to verify".
4. Venue tiers only order papers; they never exclude one.
5. Sidekick responses are large: only the scripts call it; read the report, not the raw files.
6. Record decisions and stages; commit at the end. Nothing is pushed. All files in English.

## Stages

| Stage | Do | Stop for the user? |
|---|---|---|
| S4.1 Library | `litwf library P` → `04_library/records.json`, `papers.csv`, `master.bib`. Selection: the anchors, seeds and backups, shortlist, extracted papers, prior-work closest papers, valid Gemini papers, top 20 of each rank table (the step-3 tables), per cluster your representatives from `cluster_names.json` plus, except for background clusters, the 15 most cited and 5 newest papers that contain a `terms.json` phrase; at most 250 (limits.toml). Duplicates merged by DOI / arXiv / PMID / title. arXiv-only papers are swapped for the published version when S2 or a Crossref title search finds one with the same title and first author (the arXiv id is kept). | no |
| S4.2 Optional tier sweep | If the gap touches clinical or biological claims, check that no Nature / Cell / Science family paper on the gap is missing: use the OpenAlex tools (or any journal-scoped citation skill you have installed); add any find with `litwf refs` + `litwf audit`, then rerun `litwf library P` | no |
| S4.3 Verify | `litwf verify P` (background; about 1 s per paper for the field check, 2 s per paper for open access; `--oa openalex` skips Sidekick open access when time matters). Four stages: Sidekick audit (verdict, retraction, correction, concern), field check (first author, author order and missing authors, pages, volume, year; graded red/yellow), open access, merge. Writes `audit_report.md`, updates `papers.csv` (status, retracted, notes, oa_url) and rewrites `master.bib` with Crossref corrections applied and `needs_ruling` entries removed. | no |
| S4.4 Rulings | Read `04_library/audit_report.md`. A title mismatch that is only a translation (a non-English paper indexed under its English title, the DOI registered under the original title) is recognised by `litwf verify` from PubMed VernacularTitle / bracketed ArticleTitle, Crossref original-title and OpenAlex language, and graded `check`, not a ruling; for a project verified before v0.7, `litwf verify P --recheck-titles` re-examines the open title-mismatch rows without rerunning everything. Show the user, side by side: entries that need a ruling (suspected fabrication or an unresolvable ambiguous identifier), retracted papers, and the "to verify" list. For each ruling write a row in `04_library/resolutions.csv` (`key,action,reason`; action `keep`, `drop` or `replace:<identifier>`; a replacement goes through `litwf refs` + `litwf audit`). After the user has seen the "to verify" list: `litwf decide P to_verify_reviewed "yes"`. | **yes, if any** |
| S4.5 Gate | `litwf gate P --step 4` until it passes, `litwf commit P "S4: library verified"`, `litwf stage P S5.0 --step 5` | no |

Report: papers in the table, status counts, retractions, preprints swapped, open-access share, spend, next step `/lit-workflow:lit-screen`.
