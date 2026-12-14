# NotebookLM CLI & CDP Reference (`nblm-memory` v3, `nblm`, `nblm-cdp`)

> **Context-saving rule:** Always pass `--json` to `nblm source search` (never print Rich ASCII tables), or prefer `nblm-memory recall`.

## 1. `nblm-memory` v3 Commands (Project Cache & Bus)

### Setup & Maintenance
- `nblm-memory bootstrap [--project NAME] [--memory ID] [--docs ID] [--collection "Antigravity Projects"] [--offline-only]`
- `nblm-memory init --memory ID|--create-memory TITLE --docs ID [--project NAME]`
- `nblm-memory quota [--refresh]` — 50-source slot counts + local cache stats + `nblm usage --categories`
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
- `nblm-memory sync-chat [--transcript path] [--conv-id id] [--max-chars 50000]`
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

## 2. Raw `nblm` (`notebooklm-py`) Highlights
- Notebooks: `nblm list --json`, `nblm create "T"`, `nblm summary -n ID`, `nblm copy ID "New"`, `nblm configure -n ID --mode learning-guide|concise|detailed|default --persona "..."`
- Collections: `nblm collection list|create|add|notebooks|remove|delete`
- Sources: `nblm source list|search|guide|fulltext|stale|refresh|clean|copy|add-async|add-drive|add-research`
- Sharing: `nblm share status|public|add|update|remove|view-level`
- Profiles & Usage: `nblm profile list|create|switch`, `nblm usage --categories --json`, `nblm history -n ID`

## 3. Headless Chrome CDP Bridge (`nblm-cdp`)
- `nblm-cdp list-profiles` · `nblm-cdp clone-profile [--source "Profile X"]`
- `nblm-cdp config --set gpu=nvidia|auto|none port=9333`
- `nblm-cdp launch [--headed]` (headless+GPU by default; `--headed` only for manual login)
- `nblm-cdp sync-auth [--keep]` · `nblm-cdp status` · `nblm-cdp gpu` · `nblm-cdp stop`
- DOM fallback: `tabs`, `open URL`, `text [--selector CSS]`, `click "CSS|text"`, `type "text" [--enter]`, `eval "JS"|@file.js`, `screenshot out.png`.
