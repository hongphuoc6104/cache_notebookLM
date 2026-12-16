# NotebookLM CLI & CDP Reference (`nblm-memory`, `nblm-account`, `nblm`, `nblm-cdp`)

> **Context-saving rule:** Always pass `--json` to `nblm source search` (never print Rich ASCII tables), or prefer `nblm-memory recall`.

## 1. Multi-Account Management (`nblm-account` & `nblm-memory account`)

All subcommands support `--json`. When multiple candidates exist and stdin is not a TTY, selection-dependent commands exit with code **`3`** and print `{"needs_selection": true, "candidates": [...]}` so the agent asks the user.

- `nblm-account discover [--no-browsers] [--json]` — discover existing `notebooklm-py` profiles + Chrome, Edge, Brave, and Chromium profiles across Linux, macOS, and Windows.
- `nblm-account list [--cwd PATH] [--json]` — list registered `notebooklm-py` profiles (`active`, `default`, auth status).
- `nblm-account status [--cwd PATH] [--json]` — show `active_profile`, `resolved_from` (`NBLM_PROFILE`, `.notebooklm.json`, `accounts.json`, fallback), `email_masked`, `authenticated`, and `needs_selection`.
- `nblm-account use [profile|email|id] [--project] [--cwd PATH] [--interactive] [--json]` — bind profile to current project's `.notebooklm.json` (`--project`) or switch active profile.
- `nblm-account default [profile|email] [--interactive] [--json]` — set machine-wide default profile in `~/.notebooklm/accounts.json`.
- `nblm-account add [--from-browser <id|email>] [--name <profile>] [--sync] [--interactive] [--json]` — create/import an `nblm` profile from a discovered browser candidate (optionally syncing cookies immediately with `--sync`).
- `nblm-account login [profile] [--browser <name>] [--method notebooklm|cdp] [--json]` — interactive browser sign-in for `<profile>`.
- `nblm-account sync [profile] [--keep] [--cdp-only] [--json]` — refresh auth (`notebooklm auth refresh --verify` first, falling back to headless CDP `sync-auth`).
- `nblm-account remove <profile> [--delete-files] [--json]` — remove a profile entry (and optionally delete stored profile files).
- Environment override: `NBLM_PROFILE=<profile>` overrides project/global binding for a single command.

## 2. `nblm-memory` Commands (Project Cache & Bus)

### Setup, Account & Maintenance
- `nblm-memory bootstrap [--project NAME] [--account <profile|email>] [--memory ID] [--docs ID] [--collection NAME] [--offline-only]` (exits code `3` with candidates JSON if unbound and >1 account exists)
- `nblm-memory account <discover|list|use|default|add|login|sync|status|remove> [...]` — pass-through to `nblm-account` (preserves exit code `3`)
- `nblm-memory init --memory ID|--create-memory TITLE --docs ID [--project NAME]`
- `nblm-memory quota [--refresh]` — active profile + masked account + 300-source slot counts + local cache stats + `nblm usage --categories`
- `nblm-memory compact [--kind K] [--statuses resolved,done,superseded,wontfix] [--keep-recent 3] [--apply]`
- `nblm-memory refresh-sources [--scope all|docs|memory] [--clean]`
- `nblm-memory flush` — replay queued writes in `.nblm/outbox.jsonl`
- `nblm-memory brief [--print] [--set-core "..."] [--max-chars 3500]`
- `nblm-memory auth [check|sync|login|profiles|doctor]`

### Ingestion & Logging (Auto-Redacts Secrets)
- `nblm-memory save KIND "Title" [--text "..." | --file path] [--status S] [--tags a,b] [--agent role] [--replace | --append]`
  - `KIND`: `INDEX CHAT PLAN ISSUE BUG DECISION EXP DOC CODE REF NOTE`
  - `STATUS`: `open in-progress blocked resolved done accepted superseded wontfix`
- `nblm-memory ingest <url|youtube|drive|file|dir> [--scope auto|memory|docs] [--kind K] [--title T] [--native] [--async-urls u1 u2]`
- `nblm-memory log --topic "Topic" --text "..." [--agent role]`
- `nblm-memory sync-chat [--source auto|claude|antigravity] [--transcript path] [--conv-id id] [--max-chars 50000]` — auto-detects the newest Antigravity `transcript.jsonl` or Claude Code `~/.claude/projects/<slug>/<session>.jsonl` (honors `CLAUDE_CONFIG_DIR`; text turns only, tools/thinking skipped)
- `nblm-memory sync-artifacts [--dir path] [--agent role]`
- `nblm-memory snapshot-repo [--commits 15]`
- `nblm-memory status "<id|title>" <status> [--note "..."]`

### 4-Tier Retrieval, Verification, Research & Studio
- `nblm-memory recall "query" [--kind K] [--scope memory|docs|all] [--local | --remote] [--limit 3] [--chars 600]`
- `nblm-memory cache-guides [--scope docs|memory|all] [--refresh]`
- `nblm-memory read "<id|title>" [--tail N] [--max-chars 6000] [--full]`
- `nblm-memory open [--refresh] [--all]` · `nblm-memory list [--kind K] [--scope memory|docs|all] [--refresh]`
- `nblm-memory ask "question" [--scope memory|docs] [-s SRC_ID] [--save-as-note] [--note-title T] [--no-cache]`
- `nblm-memory verify "claim" [--scope docs|memory|all] [-s SRC_ID] [--save-note T] [--no-cache]`
- `nblm-memory research "query" [--from web|drive] [--mode fast|deep] [--action discover|import-cited|import-all] [--scope docs|memory]`
- `nblm-memory studio <report|mind-map|audio|video|cinematic-video|slide-deck|infographic|flashcards|quiz|data-table> [--prompt "..."] [--format ...] [--kind ...] [--length ...] [--language vi|en] [-s SRC] [--out dir] [--wait]`
- `nblm-memory studio list|suggestions|export <artifact_id> --title T --export-type docs|sheets|download <type> --out dir`

## 3. Profile-Aware `nblm` Wrapper (`notebooklm-py`)
`nblm` invokes `bin/nblm_wrap.py`, automatically injecting `-p <resolve_profile()>` (unless `-p/--profile/--storage` is explicitly passed) and retrying once after `sync_auth(profile)` on expired-session errors.
- Notebooks: `nblm list --json`, `nblm create "T"`, `nblm summary -n ID`, `nblm copy ID "New"`, `nblm configure -n ID --mode learning-guide|concise|detailed|default --persona "..."`
- Collections: `nblm collection list|create|add|notebooks|remove|delete`
- Sources: `nblm source list|search|guide|fulltext|stale|refresh|clean|copy|add-async|add-drive|add-research`
- Sharing: `nblm share status|public|add|update|remove|view-level`
- Profiles & Usage: `nblm profile list|create|switch|rename|delete`, `nblm auth check|inspect|refresh`, `nblm usage --categories --json`, `nblm history -n ID`

## 4. Cross-OS Per-Profile Chrome CDP Bridge (`nblm-cdp`)
Supports Chrome, Edge, Brave, and Chromium across Linux, macOS, and Windows with isolated CDP user-data-dir and port per `nblm` profile:
- `nblm-cdp list-profiles [--browser chrome|edge|brave|chromium|all]` · `nblm-cdp clone-profile [--source "<browser-profile>"] [-p|--profile <nblm_profile>]`
- `nblm-cdp config [-p|--profile <nblm_profile>] --set gpu=nvidia|auto|none port=9333`
- `nblm-cdp launch [-p|--profile <nblm_profile>] [--headed]` (headless by default; `--headed` only for manual login)
- `nblm-cdp sync-auth [-p|--profile <nblm_profile>] [--keep]` · `nblm-cdp status [-p|--profile <nblm_profile>]` · `nblm-cdp gpu` · `nblm-cdp stop [-p|--profile <nblm_profile> | --all]`
- DOM fallback: `tabs`, `open URL`, `text [--selector CSS]`, `click "CSS|text"`, `type "text" [--enter]`, `eval "JS"|@file.js`, `screenshot out.png`.

## 5. Cross-OS Installer & Ready-Made Scripts (`install.py`, `scripts/`)
- `python install.py [--agent antigravity|claude|codex|gemini|all|auto] [--account [PROFILE_OR_EMAIL]] [--home PATH] [--plugin-dir PATH] [--bin-dir PATH] [--gemini-md PATH] [--skip-venv] [--no-global-rule] [--uninstall] [--dry-run] [--json]` (wrapped by `./install.sh` and `.\install.ps1`).
- `scripts/setup_account.{py,sh,ps1,cmd} [discover|list|use|default|add|login|sync|status|remove] [--json]` (also `--discover|--status|--use|--default|--from-browser|--login|--sync`).
- `scripts/bootstrap_project.{py,sh,ps1,cmd} [--cwd PATH] [--project NAME] [--account PROFILE_OR_EMAIL] [...]` (preserves exit code `3`).
- `scripts/doctor.{py,sh,ps1,cmd} [--cwd PATH] [--home PATH] [--json]` (alias: `scripts/check_environment.py`).
- `scripts/update.{py,sh,ps1,cmd} [--no-pull] [--agent ...] [--skip-venv] [--dry-run] [--json]`.
