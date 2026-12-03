---
name: lit-zotero
description: Step 6 of the lit-workflow literature pipeline - write the screened papers into the user's Zotero via the Web API, only inside the lit-workflow collection (sub-collections per project and tier), deduplicated against a DOI/arXiv/PMID index built by script, after the user confirms the push plan; read back and check counts; move-to-trash only. Use when the user runs /lit-workflow:lit-zotero, or resumes a project at step 6.
argument-hint: "<project> | resume <project>"
---

# lit-zotero: write to Zotero (step 6)

You are the coordinator (Opus). Scripts do every Zotero call; the user confirms the plan before anything is written.

- CLI: `"${CLAUDE_PLUGIN_ROOT}/bin/litwf"` (write the path literally). Below written as `litwf`. `P` = project.
- Entry condition: `litwf gate P --step 5` passes.

## Hard rules
1. Writes go only into the collection set in `config/limits.toml` `[zotero]` (default `lit-workflow`; found by name, or created on the first confirmed push, unless `collection_key` is set), under `<project>/core|related|background`. Existing library items found in the index only get our collection and tags added; nothing else in the library is modified.
2. Deduplicate only with `06_zotero/library_index.json` (built by `litwf zotero-index`). Never use Zotero search to check for duplicates: it does not search DOIs and silently falls back to fuzzy matches.
3. Nothing is written before the user confirms `push_plan.csv`; the push command refuses a plan whose fingerprint was not confirmed.
4. Deletion is move-to-trash only (`litwf zotero-trash`), and only for items this project created (recorded in `06_zotero/created.json` after every batch) that carry no other lit-workflow project tag and sit in no other collection. Every other item is only unlinked: this project's sub-collections and exactly the tags its plan added are removed. Never delete permanently.
5. In conversation, Zotero MCP write tools (`zotero_*` add / update / delete / batch) are used only inside the lit-workflow collection, and only after asking the user each time. Reading with the MCP (notes, annotations) is fine.
6. The Zotero key is read only by the scripts; never print it. Record decisions; commit at the end. Nothing is pushed to git.

## Stages
1. `litwf zotero-index P` (first run pulls the whole library; later runs are incremental with `--since`; `--full` rebuilds).
2. `litwf zotero-plan P` → `06_zotero/push_plan.csv` (create / update per paper, tier, tags `lit-workflow:<project>`, `tier:*`, `venue:*`, `seed:*`) and `export.ris` (fallback). It prints the plan fingerprint.
3. Show the user the plan: counts per action and tier, the target collection path, and the first rows; ask to confirm. On yes: `litwf decide P push_plan_confirmed <fingerprint>`. On edits: change `05_screen/decisions.csv` and rerun step 2.
4. `litwf zotero-push P`: creates the sub-collections if missing, writes items in batches of ≤ 50 with a `Zotero-Write-Token`, one note per item (reason, rules, identifiers, verification status), patches existing items, then reads back each sub-collection and compares counts; Zotero keys go into `04_library/papers.csv`; failures into `push_failed.csv` + `push_failed.ris` for manual import.
5. If the read-back is short or a push was interrupted: just run `zotero-plan` again (it refreshes the index; items already created show as `update`), confirm the new fingerprint, push again. A push never creates an item twice: items recorded in `created.json` or found in the refreshed index are skipped or only updated. If Zotero is unreachable: `litwf degraded P zotero "RIS export only"` and give the user `06_zotero/export.ris`.
6. `litwf gate P --step 6`, `litwf commit P "S6: Zotero written"`, `litwf stage P S7.0 --step 7`.

Report: items created / updated / failed, the collection path, read-back counts, next step `/lit-workflow:lit-reading`.
