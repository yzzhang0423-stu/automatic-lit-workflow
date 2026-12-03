# automatic-lit-workflow

**English** | [简体中文](README.zh-CN.md)

**automatic-lit-workflow** is a Claude Code plugin (installed as `lit-workflow`, commands `/lit-workflow:*`) that runs a full literature review, from a one-line research direction to a verified reading plan. The pipeline follows citation graphs, uses open data sources only, and asks you to sign off at every step.

It was built for **biomedicine × AI** topics, such as medical-imaging methods tied to a clinical question, but the steps work for any field that OpenAlex and Semantic Scholar cover.

## How it works

- **Claude (your main session) coordinates.** It runs the steps, reads the evidence and makes proposals. You make the decisions.
- **Subagents do the narrow work.** Four Sonnet researchers scan a direction from separate angles. Haiku subagents screen abstracts, extract fields with verbatim quotes and check facts. They read only cached batch files and have hard tool budgets.
- **Scripts make every API call** (`bin/litwf`). Each call is rate-limited, cached, retried and costed, and every number in a report can be traced to a source.
- **Gemini cross-checks.** It does an independent blind review at set checkpoints. Every identifier it returns is audited before it can be used.
- **You approve every exit.** Each step ends in a scripted gate (`litwf gate`). Choices that are yours to make (the direction, anchors, seeds, borderline papers, the Zotero push) are recorded in the project state, and the pipeline does not move on without them.

## The pipeline (steps 0–7)

| Step | Command | What happens | You decide |
|---|---|---|---|
| 0 | `/lit-workflow:lit-setup` | Checks every source, key, token, quota and MCP registration, and reports the fallback for each failure | Fix keys if needed |
| 1 | `/lit-workflow:lit-scoping <your research direction>` | Clarifies the question → 4 parallel researchers → real papers with growth metrics → citation audit → key-fact checks → direction map → focused sweep → Gemini review → review protocol with 5–10 audited anchor papers | Pick the direction; check each anchor against its original text |
| 2 | `/lit-workflow:lit-seeds <project>` | Resolves anchors → snowball citation graph (OpenAlex + Semantic Scholar edges, iCite) → three ranking tracks → Haiku abstract screening → field extraction backed by quotes, with Gemini blind review G1 → hard checks (code and data links opened) → four-route prior-work check, with Gemini G2 → full texts → 2–3 audited seed papers | Spot-check 10 % of the screening; confirm the seeds |
| 3 | `/lit-workflow:lit-network <project>` | Expands from the seeds (up to 3000 nodes) → Louvain clusters on bibliographic coupling + co-citation → up to 3 main lineages with a timeline → static `network.html` map | Name the clusters; confirm `lineage.md` |
| 4 | `/lit-workflow:lit-verify <project>` | Master table (≤ 250 papers) → preprint→published mapping → citation audit (Scholar Sidekick), field check against Crossref/arXiv, open-access lookup → `audit_report.md` and a corrected `master.bib` | Rule on suspect entries |
| 5 | `/lit-workflow:lit-screen <project>` | Sorts every paper into core / related / background / exclude by six fast-research rules → gap table for 10–20 core papers | Rule on borderline papers |
| 6 | `/lit-workflow:lit-zotero <project>` | Indexes your Zotero library by DOI/arXiv/PMID → push plan → writes into `lit-workflow/<project>/core\|related\|background` with notes → reads back to confirm | Confirm the plan's fingerprint |
| 7 | `/lit-workflow:lit-reading <project>` | Claude and Gemini write outlines independently → a script compares them → reading plan, notes folder, idea log | Rule on where the outlines differ |
| – | `/lit-workflow:lit-status [project]` | Projects, current stage, decisions waiting for you, fallbacks in use, spend | – |

Every project is a local git repository (`litwf commit`; nothing is ever pushed) with one folder per step:

```
<project>/00_protocol  01_scoping  02_seeds  03_network  04_library  05_screen  06_zotero  07_reading
```

### Integrity rules built in

- **Citation checks confirm identity only.** The identifier exists, is not retracted, and is the paper named. They never judge what a paper claims.
- **You verify the anchors.** Step 2 cannot start until every anchor in `00_protocol/anchor_check.md` is marked `verified` by you against its original text.
- **Every extracted value carries a quote.** Field values in step 2 must be supported by up to three verbatim sentences from the source, and numbers and categories must appear in those quotes.
- **Gemini's identifiers are never trusted as given.** Free-text answers had 10–25 % wrong identifiers in testing (under 1 % with the required reference table), so every identifier goes through the claims-mode audit.
- **Zotero writes are fenced.** The plugin writes only inside its own collection, after you confirm the plan. Deduplication uses its own index, never Zotero's fuzzy search. Deleting means moving to the trash, and only for items this pipeline created.

## Installation

### 1. Add the marketplace and install

In Claude Code:

```text
/plugin marketplace add yzzhang0423-stu/automatic-lit-workflow
/plugin install lit-workflow@automatic-lit-workflow
```

Start a new session. `claude plugin details lit-workflow@automatic-lit-workflow` should list 9 skills and 4 agents. The plugin files are installed under `~/.claude/plugins/cache/automatic-lit-workflow/lit-workflow/<version>/` (called `<plugin dir>` below).

### 2. Python environment

You need Python ≥ 3.11 with `httpx` and `numpy`. The `litwf` launcher first uses `$LITWF_PYTHON`, then a venv at `~/.config/lit-workflow/venv`, then `python3`. The simplest setup:

```bash
python3 -m venv ~/.config/lit-workflow/venv
```

```bash
~/.config/lit-workflow/venv/bin/pip install httpx numpy
```

### 3. Keys

Create `~/.config/lit-workflow/keys.env` from the template and make it private:

```bash
mkdir -p ~/.config/lit-workflow && curl -fsSL https://raw.githubusercontent.com/yzzhang0423-stu/automatic-lit-workflow/main/config/keys.env.example -o ~/.config/lit-workflow/keys.env && chmod 600 ~/.config/lit-workflow/keys.env
```

Then fill in the keys:

| Key | Needed for | Where to get it |
|---|---|---|
| `OPENALEX_API_KEY` | Steps 2–4 (required) | Free key from your account at [openalex.org](https://openalex.org) (about 1 USD of queries per day; a typical project uses about 0.25 USD) |
| `ASTA_API_KEY` | Semantic Scholar REST and the Asta MCP (strongly recommended) | [Semantic Scholar API key form](https://www.semanticscholar.org/product/api) (Ai2; non-commercial research use) |
| `ZOTERO_API_KEY`, `ZOTERO_USER_ID` | Step 6 | [zotero.org/settings/keys](https://www.zotero.org/settings/keys) (personal library, read + write; your user ID is shown on the same page) |
| `NCBI_API_KEY` | PubMed (optional; raises the rate limit) | [NCBI account settings](https://www.ncbi.nlm.nih.gov/account/settings/) |
| `S2_API_KEY` | Optional; not needed when `ASTA_API_KEY` is set | Same form as above |
| `CONTACT_EMAIL` | Optional; Crossref/NCBI "polite pool" | Your own address |

Keys are read only by `scripts/litwf/common/config.py`. They are never printed or written to a project, and never go into the chat.

Optional credentials:
- **Scholar Sidekick** (citation audit) works without a key. A free key raises the rate limit: save it to `~/.config/scholar-sidekick/api_key`.
- **OpenReview**: run `litwf openreview-login` yourself in a terminal. It asks for your password and stores a token valid for about one day. The password never passes through Claude.

### 4. MCP servers (recommended)

`/lit-workflow:lit-setup` offers to do this for you. By hand:

```bash
"<plugin dir>/bin/litwf" register-mcp           # dry run: shows what it would add
"<plugin dir>/bin/litwf" register-mcp --apply   # writes ~/.claude.json after a timestamped backup
```

This registers **Asta**, **Scholar Sidekick** and, if [`zotero-mcp`](https://github.com/54yyyu/zotero-mcp) is on your PATH (or `LITWF_ZOTERO_MCP` points to it), **Zotero**.

### 5. Gemini cross-check (optional but recommended)

Install the official [Gemini CLI](https://github.com/google-gemini/gemini-cli) so that `gemini` is on your PATH and signed in. The plugin finds it automatically. Settings live in `config/limits.toml` `[gemini]`:

- `backend = "auto"`: `gemini-cli` for the official CLI. `agy-ask` is for an Antigravity wrapper that takes `-n -m <model> <prompt>`, and only that backend has the long `deep` research mode.
- `cli_model = ""`: the model for the official CLI. Leave it empty to use the CLI's default.
- `LITWF_GEMINI_CMD=/path/to/cmd` overrides the command.

Without Gemini the pipeline still runs. The review steps are skipped and recorded as a fallback.

### 6. Health check and first project

```text
/lit-workflow:lit-setup
/lit-workflow:lit-scoping <describe your research direction or background>
```

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `LITWF_PROJECTS` | `~/lit-workflow-projects` | Where projects are created |
| `LITWF_HOME` | `~/.config/lit-workflow` | Keys, tokens, cache, optional venv |
| `LITWF_PYTHON` | (see above) | Python interpreter for `litwf` |
| `LITWF_GEMINI_CMD` | `agy-ask` or `gemini` on PATH | Gemini command |
| `LITWF_ZOTERO_MCP` | `zotero-mcp` on PATH | Zotero MCP binary for `register-mcp` |

Tunable limits live in `config/`: `limits.toml` (graph size, screening batch sizes, core-set size, the Zotero collection name, budget), `sources.toml` (rates, auth, fallbacks) and `venue_tiers.toml`.

## CLI reference

The skills call `bin/litwf` for you. You can also run it directly:

```text
litwf doctor [--reset-breaker]          health check
litwf register-mcp [--apply]            register asta / zotero / scholar-sidekick MCP servers
litwf init "<project name>"             create a project
litwf status [project]                  where a project stands
litwf gate <project> --step 1-7         exit gates
litwf stage|decide|pending|degraded     stage, your decisions, open questions, fallbacks
litwf commit <project> "<msg>" [--wip]  git-commit the workspace (refuses on a failing gate unless --wip)
step 1  metrics, refs, refs-list, ids, audit, gemini-claims, gemini deep|critique
step 2  seed-anchors, snowball, rank, screen-batches|merge|agree, fulltext, extract-batches|merge,
        hard-checks, shortlist, precedent, gemini-dispose, seeds-final
step 3  expand, cluster, render-network
step 4  library, verify, field-check <file.bib>
step 5  screen-sheet, screen-check
step 6  zotero-index, zotero-plan, zotero-push, zotero-trash
step 7  reading-pack, reading-compare, reading-plan
misc    peek <file>, tokens, openreview-login
```

Run `litwf <command> -h` for the options of any command.

## Repository layout

```
.claude-plugin/   plugin.json, marketplace.json
skills/           9 skills (one per step + status), with templates
agents/           scoping-researcher (Sonnet); abstract-screener, field-extractor, fact-checker (Haiku)
bin/litwf         CLI launcher
config/           sources.toml, limits.toml, venue_tiers.toml, keys.env.example
scripts/litwf/    common/ (config, fetch, state, ledger, ids), sources/, setup/, scoping/, seeds/,
                  network/, verify/, screen/, zotero/, reading/, gate.py, gemini.py, status.py
tests/            offline unit tests and fixtures
```

## Tests

```bash
PYTHONPATH=scripts ~/.config/lit-workflow/venv/bin/python -m unittest discover -s tests/unit
```

The tests run offline: the test harness blocks every HTTP call.

## Data-source terms

- **Ai2 Asta / Semantic Scholar**: non-commercial research use only; at most 10 requests per second per endpoint.
- **OpenAlex**: CC0 data. The free key carries a daily budget, and the scripts pause before it runs out.
- **arXiv**: one request every 3 seconds. After an HTTP 403 the run stops calling arXiv and falls back to OpenAlex / Semantic Scholar.
- **OpenReview**: no bypassing of challenge pages; authenticated reads only, with a token you obtain yourself.
- Please follow each provider's terms when you run the pipeline.

## Status and caveats

- Version 0.8.0 is the first public release. The pipeline has passed all seven gates in a complete end-to-end run on a real biomedical-imaging × AI topic.
- Step 2 heuristics (the biomedical-domain filter, seed grammar, value-support checks) are tuned for biomedicine × AI and may need adjusting in `config/limits.toml` for other fields.
- An LLM-driven pipeline still needs you: the gates make sure that you, not the model, decide what counts as evidence.

## License

[MIT](LICENSE)
