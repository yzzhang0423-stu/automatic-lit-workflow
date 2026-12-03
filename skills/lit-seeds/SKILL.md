---
name: lit-seeds
description: Step 2 of the lit-workflow literature pipeline - build 2-3 seed papers (A nearest neighbour, B strongest baseline with runnable code, C problem definition or dataset/resource) from the confirmed anchors. Snowball citation graph with three-track scoring, Haiku abstract screening and quote-backed field extraction, hard checks of code and data links, a four-route prior-work check, Gemini blind review (G1) and scoop recheck (G2), then the user confirms the seeds. Use when the user runs /lit-workflow:lit-seeds, or resumes a project at step 2.
argument-hint: "<project> | resume <project>"
---

# lit-seeds: anchors → seed papers (step 2, stages S0–S9)

You are the coordinator (Opus). Scripts make every API call and keep the graph; Haiku agents read abstracts and extract fields from cached text; Gemini reviews; the user decides at S0, at Gemini disagreements, and at S9.

- CLI: `"${CLAUDE_PLUGIN_ROOT}/bin/litwf"` (write the path literally in Bash). Below written as `litwf`. `P` = project name, absolute path, or `.` inside it.
- Templates: `${CLAUDE_SKILL_DIR}/templates/`.
- Entry condition: `litwf gate P --step 1` passes (protocol confirmed, every anchor verified by the user). `litwf seed-anchors` enforces the user checks and refuses to start otherwise; never work around it. If it refuses, stop and send the user back to lit-scoping S1.7.
- Keep the user informed with your task list: one item per stage.
- Every stage has an exit check: `litwf gate P --step 2 --stage S<n>`. Do not move to the next stage while a line of that stage fails. Move stages with `litwf stage P S2.<n>`.

## Hard rules

1. Papers come only from script output (`graph.db`, rank tables, `precedent_hits.csv`) or from audited claims. Never type a title, author, year or identifier yourself; node ids are copied from script output.
2. Every paper that enters a list you write (shortlist, precedent closest 5, seeds) goes through `litwf refs` + `litwf audit` (Gemini's papers in claims mode). **Citation checks confirm identity only** (exists, not retracted, is the paper named); they never show what a paper says.
3. Gemini does no support analysis. Its descriptions of papers are leads; you read the abstract or full text before a lead changes a decision.
4. "Code available" and "data available" are written only after `litwf hard-checks` opened the link.
5. Subagents never call APIs; Haiku agents read batch files only, with a hard tool budget (stated in their definitions).
6. Record decisions (`litwf decide`), fallbacks (`litwf degraded`), subagent tokens (`litwf tokens P "<stage> <agent> haiku" <n>`). Commit after S2, S5, S7 and S9 (`litwf commit`; it checks the step-2 gate up to the current stage, so set the stage first and commit only when that stage's checks pass). Nothing is pushed.
7. Asta / Semantic Scholar data are for non-commercial research only. OpenReview: never ask for the user's password; if the token expired, tell the user to run `litwf openreview-login` in their own terminal, or continue with the recorded fallback.
8. Venue tiers only break ties; they never exclude a paper.
9. All files in English; talk to the user in their language.

## Stages

| Stage | Do | Who | Stop for the user? |
|---|---|---|---|
| S0 Anchors | ≥ 3 resolved anchors, ≥ 1 bio | script + you | only if fewer than 3 resolve |
| S1–S2 Snowball + ranks | graph, three tracks, ranks_A/B/C | script | no |
| S3 Coarse screen | 0–3 per paper; you spot-check 10 % | abstract-screener (Haiku) ×N | no |
| S4 Terms | datasets, tasks, synonyms; loop back to S1 if ≥ 2 new anchors (max 2 rounds) | you | no |
| S5 Extraction + G1 | quote-backed fields for the top 30–40; Gemini blind review | field-extractor (Haiku), Gemini | G1 overlap < 30 % |
| S6 Hard checks | code / data links opened → ~8 papers | script + you | no |
| S7 Prior work + G2 | four routes, closest 5, conclusion; Gemini scoop recheck | script + you + Gemini | disagreement on the conclusion |
| S8 Full text | read open Methods/Results/Discussion | you | no |
| S9 Decide | seeds.md, audit, gate | you | **yes: confirm seeds** |

### S0 Anchors
`litwf seed-anchors P`. It resolves the protocol anchors into `02_seeds/cache/graph.db` and writes `02_seeds/anchors.md`. If fewer than 3 resolve or none is bio: run one keyword search round (any literature search tools available: OpenAlex, PubMed, Asta), pick candidates, audit them (`litwf refs` + `litwf audit`), ask the user, then `litwf seed-anchors P --add <ids> --side bio|ai --role A|B|C --why "<source>"`.

### S1–S2 Snowball and ranks
`litwf snowball P` (Bash `run_in_background`; 1–6 minutes, S2 is slow). It does a full first hop, a capped second hop for the top 20 of each track, merges versions, unions OpenAlex and S2 edges, adds iCite RCR, and writes `ranks_A.csv`, `ranks_B.csv`, `ranks_C.csv`, `reviews.csv`. Track C keeps only papers with a biomedical topic profile (OpenAlex topics in Health / Life Sciences, `c_bio_min_share` in limits.toml); generic high-RCR AI papers go to `ranks_C_not_bio.csv` — glance at it, and if a real problem-definition paper landed there, tell the user. OpenAlex sometimes gives the next year for papers already out: the scripts correct it from the publication date or another source; a `WARN ... future year` line lists the ones left, so do not trust their year. Read the JSON line: node count, cap hit, OpenAlex–S2 edge agreement, errors, spend (smoke test: about 0.001 USD). Look at the top 10 of each table and tell the user in three lines what each track found. Commit.

### S3 Coarse screening
1. `litwf screen-batches P` → `02_seeds/batches/screen_NNN.json` (≤ 20 papers each, abstracts filled from OpenAlex / S2 / PubMed).
2. Spawn one `abstract-screener` per batch (`subagent_type: "lit-workflow:abstract-screener"`), all in one message, each prompt = "Batch file: <absolute path>". Wait for all.
3. `litwf screen-merge P`: rerun batches it reports missing. It draws a 10 % sample into `02_seeds/spotcheck.csv`.
4. Score every spot-check row yourself from title + abstract (column `coordinator_score`), without looking at Haiku's score first if you can. `litwf screen-agree P`. Above 20 % disagreement: tighten the wording of `00_protocol/criteria.md` (record the change), delete the screen jsonl files and rerun S3 once. If it still disagrees, ask the user (`litwf decide P spotcheck_override "<reason>"`).

### S4 Terms and extra anchors
From the papers scored 3, write `02_seeds/terms.json` (template `templates/terms.json`): dataset names, task names, modality words, mechanism words, method synonyms, and 3–8 short arXiv queries. These feed S7. If the score-3 papers reveal ≥ 2 papers that should be anchors and `state.round` < 2: audit them, `litwf seed-anchors P --add ...`, then `litwf snowball P --round 2` and redo S3 for new candidates only (rerun screen-batches; existing scores are kept in screen.jsonl). Otherwise continue.

### S5 Field extraction and G1
1. `litwf fulltext P --extract-set` (open full text from Europe PMC or arXiv HTML into `02_seeds/fulltext/`), then `litwf extract-batches P` (top 35 by screen score, then track percentile; 6 per batch).
2. Spawn one `field-extractor` per batch (`lit-workflow:field-extractor`), prompt = "Batch file: <absolute path>\nFields (every key required): <the field list printed by extract-batches>\nQuotes: follow the batch file's quote_rules (a list of up to 3 verbatim sentences when a value draws on several)". The field list comes from the script (fixed fields + the rows of `00_protocol/fields.md`), never from the agent definition, so an outdated agent cannot drop fields. `litwf extract-merge P`: values without a quote are dropped; a row missing any field of its batch is rejected and listed under `incomplete`: rerun those batches, then merge again. Every value must be supported by its own quote(s) (one sentence, or up to 3 when the value draws on several; the batch file's `quote_rules` carry this to the agent, so an outdated agent definition does not matter): each quote must be in the source, and the value's numbers (with units), names (acronyms, method and dataset names, URLs) and protocol categories must occur in the quote (known expansions and acronym initials count; a name in the paper's own title or abstract counts, and so does an acronym the paper defines elsewhere when the quote carries its defining words; numbers and protocol categories must always be in the quotes). Values that fail are blanked in `extract.jsonl` and listed in `02_seeds/extract_review.csv` with the reason. Before ranking or shortlisting, rule every row: `accept` when the quote does support the value (e.g. a unit written differently), `reject` otherwise (a fact taken from elsewhere; fix it by hand only from a quote you can show). Rerun `litwf extract-merge P`; the gate at S5 fails while a row has no ruling.
3. **G1 blind review.** Write `02_seeds/gemini/g1_prompt.md` from `templates/g1_prompt.md` (question, criteria, the specific task / modality / datasets; never your candidates). `litwf gemini critique --project P --prompt-file 02_seeds/gemini/g1_prompt.md --out 02_seeds/gemini/g1.md` (background; `deep` only if the user asked for it: ~8 min, ~100k tokens; agy-ask backend only). Then:
   ```bash
   litwf gemini-claims P/02_seeds/gemini/g1.md --out P/02_seeds/gemini/claims_g1.json --source G1
   litwf audit P --input 02_seeds/gemini/claims_g1.json --out 02_seeds/gemini/audit_g1.json
   litwf gemini-dispose P --checkpoint G1 --audit 02_seeds/gemini/audit_g1.json --add
   ```
   `--add` puts valid papers missing from the graph into it and re-ranks. If it prints STOP (overlap < 30 %), ask the user whether to change anchors (back to S0) or continue, and record `gemini_overlap_ok`. `web-check` rows: search them; found → `litwf refs` + audit and add with `seed-anchors --add` only if they should be anchors; not found → note them as unverified in seeds.md. Commit.

### S6 Hard checks
`litwf hard-checks P` opens every code and data link of the extracted papers and the anchors (repo reachable, training and inference scripts, README names the paper, weights, data links reachable/restricted/broken) and writes `hard_checks.md`. When nothing was found but you know the paper's official repository (for example from the authors' page or a search), add it with `--repo <node>=<owner>/<name>` (repeatable) and rerun: it is opened and verified like a repository linked in the paper (README must name the paper). Without links the script also searches GitHub READMEs for the arXiv id, the DOI and then the exact title. Papers with Code is gone (merged into Hugging Face papers, which is already checked). Fill its Compute column against `00_protocol/resources.md`. Choose about 8 papers covering A, B and C. B needs runnable code: `code: train + inference`, or `code: inference/analysis` for an analysis tool or pretrained model without a training stage (the gate enforces this; if the user accepts a B seed without either, record `b_code_ok`). C may be a dataset or resource paper. After a plugin update, `litwf hard-checks P --reverdict` re-grades saved records without network, and record them: `litwf shortlist P --set A:<node> B:<node> C:<node> ...`.

### S7 Prior-work check and G2
1. `litwf precedent P` (background; Asta's first call can take a minute). Four routes: graph citers of the shortlist in the last 18 months, arXiv direct search, exact dataset names (titles/abstracts and full text via Asta `snippet_search`), venues (OpenReview, or the recorded fallback) and new GitHub repos. Output `precedent_hits.csv` and a `precedent_check.md` skeleton.
2. Read the top hits (abstracts; full text for any that look close). The anchors themselves are candidates too: an anchor can be the closest prior work (smoke test 2026-12-01: G2 caught an anchor that already related the metrics to the clinical classes). Fill **Closest 5** with what is the same and what differs from `00_protocol/gap.md`, then audit them: `litwf refs P --ids <ids> --out 02_seeds/refs_precedent.json` + `litwf audit P --input 02_seeds/refs_precedent.json --out 02_seeds/audit_precedent.json`.
3. **G2.** `templates/g2_prompt.md` (gap + your closest 5) → `litwf gemini critique --project P --checkpoint G2 --prompt-file 02_seeds/gemini/g2_prompt.md --out 02_seeds/gemini/g2.md`, then `gemini-claims` → `audit` (audit_g2.json) → `gemini-dispose --checkpoint G2`. Check the `to_add` rows and add only the papers closer than your closest 5, by claim number or identifier: `--add 3 10.1117/12.2670767` (the others become `not_added`). `--checkpoint G2` applies `[gemini]` in `config/limits.toml`: `g2_model` (default gemini-4-neon-high; set e.g. `gemini-3.8-flash-medium` for a cheaper G2) and `g2_skip_when_g1_empty` (default true: when G1 added no paper and left nothing to web-check, G2 is skipped, `02_seeds/gemini/G2_skipped.json` records why and the gate accepts it). Gemini tokens are recorded by `litwf gemini` itself; do not record them again with `litwf tokens`.
4. Write `Conclusion: no precedent seen | partial overlap | already done` with the reason. If you and Gemini disagree, show both reasons side by side and let the user decide. **Already done** → stop and send the user back to lit-scoping (S1.4) to change the gap. Commit.

### S8 Full-text reading
For each shortlisted paper with open full text (`02_seeds/fulltext/` or the PMC/arXiv page), read Methods, Results and Discussion yourself; note per track one recommended paper and one backup. Mark papers without open full text "full text not read".

### S9 Decide
1. `litwf seeds-final P --set A:<node>:<bio|ai> B:<node>:<bio|ai> [C:<node>:<bio|ai>] --backup ...` writes `seeds.json` and audits the seeds. Replace any FAIL. Role C is the problem definition or clinical value; a dataset or resource paper (e.g. the public dataset the study runs on) is a valid C and may be `ai`. At least one seed must be `bio`.
2. Write `02_seeds/seeds.md` from `templates/seeds.md`: each seed with role, side, why, code/data verification (from hard_checks.md), full text read or not, prior-work position; backups; how every Gemini recommendation was handled (dispositions files); open risks.
3. Show the user the seeds table and ask to confirm or change. Then `litwf decide P seeds_confirmed "yes"`, `litwf gate P --step 2` until it passes, `litwf commit P "S9: seeds confirmed"`, `litwf stage P S3.0 --step 3`.
4. Report: seeds, prior-work conclusion, G1 overlap, spend and tokens (`litwf status P`), fallbacks, next step `/lit-workflow:lit-network`.

## Resume
`litwf status P`, then `litwf gate P --step 2 --stage S9` shows the first failing stage; continue there.
