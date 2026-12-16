---
name: notebooklm
description: Agent-neutral, cross-platform NotebookLM project memory, multi-account discovery & user-driven binding, quota-saving 4-tier cache, multi-format ingestion, grounded claim verification, Studio artifact generation, and multi-agent knowledge bus (`nblm-memory`, `nblm-account`, `nblm`, `nblm-cdp`).
---

# NotebookLM Knowledge Hub & Cache (`cache_notebookLM`)

Repository: `https://github.com/hongphuoc6104/cache_notebookLM.git`  
Supported AI Agents: Antigravity, Claude Code, OpenAI Codex CLI (GPT), Gemini CLI, and any shell-capable agent across Linux, macOS, and Windows.  
Cross-OS CLIs: `nblm-memory` (project cache & bus), `nblm-account` (multi-account discovery & binding), `nblm` (profile-aware `notebooklm-py` wrapper), `nblm-cdp` (per-profile headless Chrome/Edge/Brave/Chromium CDP bridge).

## 1. Account Discovery & Mandatory User Selection (`nblm-account`)
Agents MUST discover available Google accounts and NEVER guess when more than one candidate exists:
- **Discover accounts**: `nblm-account discover --json` (or `nblm-memory account discover --json`) scans authenticated `notebooklm-py` profiles plus Chrome, Edge, Brave, and Chromium profiles across Linux, macOS, and Windows.
- **Exit code `3` = Ask the User**: When a project has no bound account and >1 candidate exists, `bootstrap` or `nblm-account` exits with code `3` and prints `{"needs_selection": true, "candidates": [...]}`.
  1. Immediately ask the user which account to use (use your host environment's interactive question tool—e.g. `ask_question` in Antigravity, `AskUserQuestion` in Claude Code, or a direct numbered question in chat—and ask whether to bind per-project or globally).
  2. If the chosen candidate is an unimported browser profile, import it first: `nblm-account add --from-browser <id> [--name <profile>]` (or `nblm-account login <profile>`).
  3. Bind per-project (`nblm-account use <profile> --project` or `nblm-memory bootstrap --account <profile>`) or globally (`nblm-account default <profile>`).
  4. Verify active profile health with `nblm-account status --json`.
- **Resolution precedence**: `NBLM_PROFILE` env → nearest `.notebooklm.json` (`"account": {"profile": "..."}`) → `~/.notebooklm/accounts.json` default → `"default"`.
- **Privacy invariant**: Emails live ONLY in `~/.notebooklm/accounts.json`; project `.notebooklm.json` stores only the profile alias.

## 2. Mandatory Project Bootstrap
Every project workspace MUST be bootstrapped before substantive work:
- Run `nblm-memory bootstrap --project "<Name>" [--account <profile>]` (or `--memory <id> --docs <id>` for existing notebooks, or ready-made `scripts/bootstrap_project.*`).
- What `bootstrap` configures:
  1. Binds the chosen account profile in `.notebooklm.json`, clones/updates `.nblm/toolkit`, and updates `.gitignore`.
  2. Creates/binds two separated notebooks: **`memory`** (`CHAT PLAN ISSUE BUG DECISION EXP DOC CODE NOTE INDEX`) and **`docs`** (`REF` primary evidence only, kept clean for authoritative citations).
  3. Groups notebooks into an Account Collection (`--collection`) and sets grounded Notebook Personas (`nblm configure`).
  4. Builds `.nblm/brief.md` (auto-injected by `SessionStart` hooks where supported, or read directly at session start).

## 3. 4-Tier Quota & Token Optimization (Read Order)
Always stop at the cheapest tier that answers the question:
- **Tier 0 (0 RPC)**: Read `.nblm/brief.md` first (already in context if injected by `SessionStart` hook; otherwise open `.nblm/brief.md` directly). Do NOT call `open` or `recall` if `brief.md` suffices.
- **Tier 1 (0 RPC)**: Search local `.nblm/archive/` and cached AI Source Guides (`.nblm/guides/`):
  - `nblm-memory recall "<query>" [--kind K]`
  - `nblm-memory recall "<query>" --scope docs --local` (populate guides via `nblm-memory cache-guides`)
  - Repeated `ask` / `verify` calls hit `.nblm/query_cache.json` (TTL 24h, auto-invalidated on writes).
- **Tier 2 (0 LLM Chat Quota)**: Remote indexed passage search:
  - `nblm-memory recall "<query>" --scope docs --remote` (or `nblm source search "<q>" -n <id> -s <src_id> --json`).
- **Tier 3 (Grounded Generation)**:
  - `nblm-memory ask "<question>" --scope memory|docs [-s <src_id>] [--save-as-note]`
  - `nblm-memory verify "<claim>" --scope docs`

## 4. Everything-to-NotebookLM Ingestion & 300-Source Cap
Persist all text-convertible knowledge and reference media (secrets/tokens/cookies are auto-redacted before archive/upload):
- **Structured memory**: `nblm-memory save KIND "Title" --text "..." | --file path [--status S] [--tags a,b] [--agent role]`
  - Log kinds (`CHAT PLAN ISSUE BUG DECISION EXP NOTE`) append dated `Update` blocks and rotate `(part N)` past 350k chars.
  - Snapshot kinds (`DOC CODE REF`) replace remote sources and version-archive prior snapshots locally.
- **Universal file/URL/Drive/YouTube ingest**: `nblm-memory ingest <target> [--scope auto|memory|docs] [--title "..."]`
  - Auto-converts `.docx`, `.pptx`, `.xlsx`, `.odt`, `.csv`, `.tsv`, `.json`/`.jsonl`, `.html`, `.ipynb`, and `.gitignore`-filtered directories into Markdown; natively uploads `.pdf`, `.mp3/.wav/.m4a`, Web/YouTube/Google Drive URLs.
- **Session & repo sync**:
  - `nblm-memory log --topic "..." --text "..."` (refreshes `.nblm/brief.md`)
  - `nblm-memory sync-chat` · `nblm-memory sync-artifacts` · `nblm-memory snapshot-repo`
- **300-Source Cap & Multi-Profile Quota**:
  - Check active profile, 300-source slot counts, and compute quota: `nblm-memory quota`.
  - Consolidate closed items: `nblm-memory compact` (dry-run) → `nblm-memory compact --apply`.
  - Offline/rate-limited writes auto-queue to `.nblm/outbox.jsonl`; replay via `nblm-memory flush`.

## 5. Verification ("Chứng thực"), Auth & Official Studio/Research
- **Claim Auditing**: `nblm-memory verify "<claim>" --scope docs|memory|all` returns `SUPPORTED | PARTIALLY_SUPPORTED | CONTRADICTED | UNFOUNDED` with `[N]` source titles, IDs, and verbatim quotes.
- **Auth & Headless CDP**: `nblm-account sync <profile>` (or `nblm-memory auth check|sync|login|profiles|doctor`). `nblm` auto-retries once via `sync_auth` on expired sessions. Never print cookies or `storage_state.json`; always run `nblm-cdp stop` after headless Chrome usage.
- **Research**: `nblm-memory research "<query>" --mode fast|deep --from web|drive --action discover|import-cited|import-all`
- **Studio**: `nblm-memory studio <report|mind-map|audio|video|cinematic-video|slide-deck|infographic|flashcards|quiz|data-table> [--prompt "..."] [--out dir] [--wait]` (`mind-map --out` exports JSON + Mermaid `.md`; `data-table` exports Markdown + CSV; `studio export` exports to Google Docs/Sheets).

## Reference Playbooks (Read on Demand)
- Accounts, multi-profile quota, cross-OS & multi-AI setup: [references/accounts_and_platforms.md](./references/accounts_and_platforms.md)
- Full CLI reference: [references/cli_reference.md](./references/cli_reference.md)
- Official NotebookLM feature playbook: [references/official_features_playbook.md](./references/official_features_playbook.md)
- Multi-agent communication bus protocol: [references/multi_agent_protocol.md](./references/multi_agent_protocol.md)
