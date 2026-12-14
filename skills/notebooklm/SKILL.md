---
name: notebooklm
description: Universal NotebookLM project memory, quota-saving 4-tier cache, multi-format ingestion, grounded claim verification, Studio artifact generation, and multi-agent knowledge bus (`nblm-memory`, `nblm`, `nblm-cdp`).
---

# NotebookLM Knowledge Hub & Cache (`cache_notebookLM`)

Repository: `https://github.com/hongphuoc6104/cache_notebookLM.git`  
CLI tools (`~/.local/bin`): `nblm-memory` (v3 project cache & bus), `nblm` (`notebooklm-py`), `nblm-cdp` (headless Chrome CDP bridge).

## 1. Mandatory Project Bootstrap
Every project workspace on this machine MUST be bootstrapped before substantive work:
- Run `nblm-memory bootstrap --project "<Name>"` (or `--memory <id> --docs <id>` to bind existing notebooks).
- What it sets up automatically:
  1. Clones/updates `cache_notebookLM` into `.nblm/toolkit` and updates `.gitignore`.
  2. Creates/binds two notebooks in `.notebooklm.json`: **`memory`** (`CHAT PLAN ISSUE BUG DECISION EXP DOC CODE NOTE INDEX`) and **`docs`** (`REF` references only, kept clean for grounded citation).
  3. Organizes notebooks into an Account Collection (`--collection "Antigravity Projects"`) and configures grounded Notebook Personas (`nblm configure`).
  4. Initializes `.nblm/brief.md` (auto-injected at every `SessionStart`).

## 2. 4-Tier Quota & Token Optimization (Read Order)
Always follow the cheapest tier that answers the question:
- **Tier 0 (0 RPC)**: Read the `SessionStart`-injected `.nblm/brief.md` first. Do NOT call `open` or `recall` if `brief.md` already suffices.
- **Tier 1 (0 RPC)**: Search local `.nblm/archive/` and cached AI Source Guides (`.nblm/guides/`):
  - `nblm-memory recall "<query>" [--kind K]` (searches local archive)
  - `nblm-memory recall "<query>" --scope docs --local` (searches cached Source Guides; populate via `nblm-memory cache-guides`)
  - Repeated `ask` / `verify` calls automatically hit `.nblm/query_cache.json` (TTL 24h, invalidated on writes).
- **Tier 2 (0 LLM Chat Quota)**: Search indexed passages remotely without spending chat turns:
  - `nblm-memory recall "<query>" --scope docs --remote` (or `nblm source search "<q>" -n <id> -s <src_id> --json`).
- **Tier 3 (Grounded Generation)**:
  - `nblm-memory ask "<question>" --scope memory|docs [-s <src_id>] [--save-as-note]`
  - `nblm-memory verify "<claim>" --scope docs`

## 3. Everything-to-NotebookLM Ingestion
Persist all text-convertible knowledge and reference media into NotebookLM (auto-redacts secrets/tokens/keys/cookies before writing):
- **Structured memory**: `nblm-memory save KIND "Title" --text "..." | --file path [--status S] [--tags a,b] [--agent role]`
  - Log kinds (`CHAT PLAN ISSUE BUG DECISION EXP NOTE`): append dated `Update` block; rotate `(part N)` past 350k chars.
  - Snapshot kinds (`DOC CODE REF`): replace remote source & archive old version in `.nblm/archive/<KIND>/versions/`.
- **Universal file/URL/Drive/YouTube ingest**: `nblm-memory ingest <target> [--scope auto|memory|docs] [--title "..."]`
  - Auto-converts `.docx`, `.pptx`, `.xlsx`, `.odt`, `.csv`, `.tsv`, `.json`/`.jsonl` (schema+samples if >150KB), `.html`, `.ipynb`, and `.gitignore`-filtered directories into clean Markdown.
  - Uploads `.pdf`, `.mp3/.wav/.m4a`, YouTube URLs, Google Drive URLs, and Web URLs natively.
- **Chat logs, transcripts, artifacts & repo context**:
  - `nblm-memory log --topic "..." --text "..."` — session summary to `[CHAT] YYYY-MM` (refreshes `.nblm/brief.md`).
  - `nblm-memory sync-chat` — incremental delta sync of `transcript.jsonl` to `[CHAT] Transcripts YYYY-MM`.
  - `nblm-memory sync-artifacts` — hash-deduped sync of brain `plan`/`walkthrough`/`report` `.md` files.
  - `nblm-memory snapshot-repo` — captures file tree, README/AGENTS, manifests & recent commits as `[DOC] Project Architecture & Context`.
- **50-Source Cap & Resilience**:
  - Check limits & live account compute quota: `nblm-memory quota`.
  - Consolidate closed items before hitting 50 sources: `nblm-memory compact` (dry-run) → `nblm-memory compact --apply`.
  - Offline/rate-limited writes auto-queue to `.nblm/outbox.jsonl`; replay via `nblm-memory flush`.

## 4. Verification ("Chứng thực") & Auth
- **Claim Auditing**: `nblm-memory verify "<claim>" --scope docs|memory|all` returns `SUPPORTED | PARTIALLY_SUPPORTED | CONTRADICTED | UNFOUNDED` with exact `[N]` source titles, IDs, and quoted text.
- **Auth Recovery**: `nblm-memory auth check|sync|login|profiles|doctor`. Never print cookies or `storage_state.json`. Always run `nblm-cdp stop` after headless Chrome usage.

## 5. Official Features: Studio & Deep Research
- **Research**: `nblm-memory research "<query>" --mode fast|deep --from web|drive --action discover|import-cited|import-all`
- **Studio**: `nblm-memory studio <report|mind-map|audio|video|slide-deck|infographic|flashcards|quiz|data-table> [--prompt "..."] [--out dir] [--wait]`
  - `mind-map --out dir` auto-downloads JSON AND converts it to a Mermaid diagram `.md` file!
  - `data-table` auto-generates clean Markdown + CSV tables via grounded `ask`.
  - Manage: `studio list`, `studio suggestions`, `studio export <id> --title "..." --export-type docs|sheets`, `refresh-sources [--clean]`.

## Reference Playbooks (Read on Demand)
- Full CLI reference: [references/cli_reference.md](./references/cli_reference.md)
- Official NotebookLM feature playbook: [references/official_features_playbook.md](./references/official_features_playbook.md)
- Multi-agent communication bus protocol: [references/multi_agent_protocol.md](./references/multi_agent_protocol.md)
