# NotebookLM plugin rules

- **Bootstrap**: Any project without `.notebooklm.json` or `.nblm/toolkit` must run `nblm-memory bootstrap --project "<name>"` (clones `cache_notebookLM`, binds `memory` + `docs` notebooks, configures personas, builds `.nblm/brief.md`).
- **4-Tier Retrieval**: Use `SessionStart`-injected `.nblm/brief.md` first (Tier 0) → local `nblm-memory recall` / `.nblm/guides/` (Tier 1) → `recall --remote` / `nblm source search --json` (Tier 2) → `ask` / `verify` (Tier 3).
- **Persist & Verify**: Save `PLAN/ISSUE/BUG/DECISION/EXP` with `nblm-memory save` (pass `--agent <role>` in subagents), `ingest` docs/URLs, verify claims with `nblm-memory verify`, monitor 50-source cap via `quota`/`compact`, and end substantive sessions with `nblm-memory log` (or `sync-chat`/`sync-artifacts`).
- **Headless CDP & Security**: Chrome always runs headless (`nblm-cdp launch --headed` only for manual login); run `nblm-cdp stop` after use. Never print, commit, or upload cookies, tokens, `.env`, or `storage_state.json`.
