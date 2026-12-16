# Multi-Account Selection, Quota Strategy, Cross-OS & Multi-AI Guide

Operational playbook for AI agents managing Google accounts, NotebookLM profile quotas, cross-OS installation (Linux, macOS, Windows), multi-AI agent integration (Antigravity, Claude Code, OpenAI Codex CLI, Gemini CLI), and troubleshooting.

## 1. Account-Selection Protocol for Agents (Mandatory)

Agents MUST NEVER guess which Google account to use when more than one candidate exists on the machine. Follow this 4-step protocol whenever bootstrapping a project, responding to a `SessionStart` account hint, or handling exit code `3`:

### Step 1 — Discover All Candidates
Run discovery in JSON mode (safe: never prints cookies or tokens):
```bash
nblm-account discover --json
# Equivalent via nblm-memory:
nblm-memory account discover --json
```
Each discovered candidate reports:
- `id`: unique candidate identifier (an existing `nblm-profile` or a detected browser profile)
- `source`: `"nblm-profile" | "chrome" | "edge" | "brave" | "chromium"`
- `browser_profile`: browser profile directory identifier (if discovered from a browser)
- `email`: Google account identifier (stored locally only in `~/.notebooklm/accounts.json`)
- `nblm_profile`: mapped `notebooklm-py` profile name (if already imported)
- `authenticated`: boolean indicating ready auth state

### Step 2 — Ask the User on Ambiguity (`exit code 3` / `needs_selection`)
When >1 candidate exists and no profile is bound to the project, non-TTY commands exit with code **`3`** and output:
```json
{"needs_selection": true, "candidates": [...]}
```
- **How to ask (Agent-Neutral)**: Ask the user directly which discovered account/profile to use, and whether to bind **for this project** (recommended) or **as the machine-wide default**.
  - Use your host agent's structured question tool when available (e.g., `ask_question` in Antigravity, `AskUserQuestion` in Claude Code) or present a clear numbered prompt in chat (Codex CLI, Gemini CLI, terminal sessions).
- **Zero candidates found**: Ask the user whether to import from an installed browser or launch interactive login (`nblm-account login default`).

### Step 3 — Import (if needed) & Bind
1. **If the user picked a browser candidate that has no `nblm_profile` yet**, import/create and sync it:
   ```bash
   nblm-account add --from-browser <candidate_id> --name <profile_alias> --sync --json
   ```
   *(Or run `nblm-account login <profile_alias>` if interactive browser sign-in is required, followed by `nblm-cdp stop --all`.)*
2. **Bind to the current project** (writes ONLY `"account": {"profile": "<profile_alias>"}` into `.notebooklm.json`):
   ```bash
   nblm-account use <profile_alias_or_email> --project --json
   # Or during initial project setup:
   nblm-memory bootstrap --project "<ProjectName>" --account <profile_alias_or_email>
   ```
3. **Or set machine-wide default** (stored in `~/.notebooklm/accounts.json`):
   ```bash
   nblm-account default <profile_alias> --json
   ```

### Step 4 — Verify Active Profile & Auth Health
Confirm resolution and valid session before running remote operations:
```bash
nblm-account status --json
```

### Profile Resolution Precedence & Privacy Model
1. `NBLM_PROFILE` environment variable (per-command / subagent override)
2. Nearest ancestor `.notebooklm.json` → `"account": {"profile": "<alias>"}`
3. `~/.notebooklm/accounts.json` (`$NOTEBOOKLM_HOME/accounts.json`) → `"default"` profile key
4. Fallback `"default"`

> **Public-Repo Safety**: Real email addresses live ONLY in `~/.notebooklm/accounts.json` (`0600` user-home config). Project `.notebooklm.json` stores solely the profile alias (e.g. `work`, `research`, `default`), making project configs safe in git repositories.

---

## 2. Multi-Profile Quota Strategy

NotebookLM enforces two distinct resource boundaries:
1. **Notebook source cap**: **300 sources per notebook** on Plus/Pro tiers (50 on Free), up to 500k words/source.
2. **Account daily compute quota**: daily chat/query turns, Deep Research runs, and Studio Audio/Video Overview generations per Google account.

### Checking Active Profile & Remaining Quota
```bash
nblm-memory quota
```
Displays the **active resolved profile** (with masked account), current `memory` and `docs` source counts against the 300-source cap, local cache statistics, and live `nblm usage --categories` quota breakdown.

### Handling Exhausted Daily Compute Quota
When the active profile hits a rate limit or daily compute quota:
1. **Local writes never lose data**: `nblm-memory save` and `nblm-memory log` immediately write to `.nblm/archive/`, update `.nblm/brief.md`, and queue pending remote writes to `.nblm/outbox.jsonl` (`mode: queued-local`). Replay later with `nblm-memory flush`.
2. **Drop to Tier 0–2 (0 Chat Quota)**: `.nblm/brief.md`, local `recall`, `.nblm/query_cache.json`, and remote `recall --remote` (`nblm source search --json`) do not consume LLM chat quota.
3. **Switching to a Secondary Profile**:
   - Check available authenticated backup profiles via `nblm-account list --json`.
   - **Important**: NotebookLM notebooks belong to the Google account that created them unless shared. For a secondary profile to query or write to the same project's `memory`/`docs` notebooks, share those notebooks with the secondary account (`nblm share add <target_account> -n <notebook_id>`).
   - **Ask the user first** before switching profiles.
   - For a one-off read/research command without changing `.notebooklm.json`: set `NBLM_PROFILE=<backup_profile>`.
   - To rebind the project permanently: `nblm-account use <backup_profile> --project`.

---

## 3. Cross-OS & Multi-AI Installation (`install.py`)

`cache_notebookLM` shares one Python core across **Linux, macOS, and Windows**, and installs into **Antigravity**, **Claude Code**, **OpenAI Codex CLI (GPT)**, and **Gemini CLI**.

### One-Command Installation per OS
- **Cross-platform Python (all OSes)**:
  ```bash
  python3 install.py --agent auto --account     # Linux / macOS
  py -3 install.py --agent auto --account       # Windows (or: python install.py ...)
  ```
  Key `install.py` flags: `--agent antigravity|claude|codex|gemini|all|auto` (default `auto`), `--account [PROFILE_OR_EMAIL]`, `--home PATH`, `--plugin-dir PATH`, `--bin-dir PATH`, `--gemini-md PATH`, `--skip-venv` / `--no-deps`, `--no-global-rule`, `--uninstall`, `--dry-run`, `--json`.
- **Linux / macOS**:
  ```bash
  git clone https://github.com/hongphuoc6104/cache_notebookLM.git ~/.gemini/config/plugins/notebooklm
  sh ~/.gemini/config/plugins/notebooklm/install.sh
  ```
- **Windows (PowerShell 5.1+)**:
  ```powershell
  git clone https://github.com/hongphuoc6104/cache_notebookLM.git "$env:USERPROFILE\.gemini\config\plugins\notebooklm"
  powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.gemini\config\plugins\notebooklm\install.ps1"
  ```

### Multi-AI Agent Targets (`--agent`)
Pass `--agent <target>` to `install.py` (`auto` by default, or `all`, `antigravity`, `claude`, `codex`, `gemini`):
- **`antigravity`**: Installs/updates the Antigravity plugin (`~/.gemini/config/plugins/notebooklm`), lifecycle hooks (`hooks.json`), skill (`skills/notebooklm/SKILL.md`), always-on plugin rule (`rules/AGENTS.md`), and marked global rule block in `~/.gemini/GEMINI.md`.
- **`claude`** (Claude Code): Exposes `~/.claude/skills/notebooklm`, updates the marked block in `~/.claude/CLAUDE.md`, and JSON-merges `SessionStart`, `PostToolUse` (`Bash`), and `Stop` hook shims into `~/.claude/settings.json`. Also supports native `claude --plugin-dir <repo>` via `.claude-plugin/plugin.json`.
- **`codex`** (OpenAI Codex CLI / GPT): Exposes `~/.codex/skills/notebooklm` (or `$CODEX_HOME`), updates the marked block in `~/.codex/AGENTS.md`, and configures `SessionStart`, `PostToolUse` (`Bash`), and `Stop` hooks in `~/.codex/hooks.json` *(note: Codex CLI prompts for one-time hook trust approval via `/hooks` on first run)*.
- **`gemini`** (Gemini CLI): Exposes `~/.gemini/skills/notebooklm`, shares the marked block in `~/.gemini/GEMINI.md` with Antigravity (migrating legacy unmarked blocks), and JSON-merges `SessionStart`, `AfterTool` (`run_shell_command`), and `AfterAgent` hooks into `~/.gemini/settings.json`. Also supports `gemini extensions link <repo>/adapters/gemini`.

*(All rule-file edits are idempotent and confined strictly between `<!-- cache_notebookLM:begin -->` and `<!-- cache_notebookLM:end -->`; settings files are atomically JSON-merged. On Windows without symlink privileges, skill folders fall back to a managed copy synced by `install.py`. Standalone adapter CLI: `python adapters/<claude|codex|gemini>/install_adapter.py [--dry-run] [--uninstall]`.)*

### Ready-Made Entry Scripts (`scripts/`)
Every entry point ships in four cross-OS variants (`.py`, `.sh`, `.ps1`, `.cmd`):
- **Account setup** (`scripts/setup_account.{py,sh,ps1,cmd}`): passes through `discover|list|use|default|add|login|sync|status|remove [--json]` or convenience flags (`--discover`, `--status`, `--use`, `--default`, `--from-browser`, `--login`, `--sync`). With zero args, runs interactive selection on TTY or JSON discovery exiting `3` when selection is required.
- **Project bootstrap** (`scripts/bootstrap_project.{py,sh,ps1,cmd}`): `[--cwd PATH] [--project NAME] [--account PROFILE_OR_EMAIL] [...]` — delegates to `nblm-memory bootstrap` and preserves exit code `3`.
- **Environment doctor** (`scripts/doctor.{py,sh,ps1,cmd}` + `scripts/check_environment.py`): `[--cwd PATH] [--home PATH] [--json]` — read-only health audit of `.venv`, `PATH` shims, browser binaries, profile auth state (masked emails only), and hooks/adapters.
- **Self-update** (`scripts/update.{py,sh,ps1,cmd}`): `[--no-pull] [--agent ...] [--skip-venv] [--dry-run] [--json]` — fast-forwards clean git checkouts and re-runs `install.py` idempotently.

---

## 4. Cross-OS Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| Exit code `3` with `{"needs_selection": true}` | Multiple accounts exist and project has no `"account"` binding | Ask user which account to use, then run `nblm-account use <profile> --project` or `bootstrap --account <profile>`. |
| `Authentication expired` / redirect to Google login | Stale `storage_state.json` cookies for active profile | `nblm` wrapper auto-runs `sync_auth(profile)` once; if still expired, run `nblm-account sync <profile>` or `nblm-account login <profile>`, then `nblm-cdp stop`. |
| Windows browser cookie DB locked (`PermissionError` / SQLite busy) | Chrome/Edge holds an exclusive lock on `Cookies` while open | `nblm-cdp` clones profile state per-profile onto a separate CDP user-data-dir & port; if locked, close browser briefly or run `nblm-account login <profile>`. |
| `nblm-memory` / `nblm-account` not found in shell | User bin directory (`~/.local/bin` or Windows user bin) not on `PATH` | Add user bin dir to `PATH` (printed by `install.py`), or run `scripts/doctor.*`. |
| Agent without `SessionStart` hook misses brief | Host CLI does not fire a startup hook | Read `.nblm/brief.md` directly at the start of the session (or run `nblm-memory brief --print`). |
| Leftover headless browser consuming RAM/CPU | Manual `nblm-cdp` command left daemon running | Always run `nblm-cdp stop --all` (or `nblm-cdp stop --profile <p>` for one profile; cross-OS process cleanup). |
| Spaces or Unicode in project folder path (e.g. `luận văn `) | Unquoted shell arguments | Always double-quote workspace paths; internal Python wrappers (`nblm_wrap.py`) and cross-OS file locks (`fcntl` / `msvcrt`) handle Unicode and trailing spaces safely. |
