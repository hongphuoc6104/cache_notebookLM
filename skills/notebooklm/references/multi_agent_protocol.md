# Multi-Agent ↔ NotebookLM Communication Bus Protocol

How main agents, Planner/Executor phases, Antigravity subagents (`research`, `self`, `browser`), `/swarm` workers, and external CLI agents coordinate safely through NotebookLM without race conditions, duplicate queries, or context explosion.

## 1. Concurrency & Integrity Guarantees
- **Advisory File Lock (`.nblm/.lock`)**: Every `save`, `log`, `sync-*`, `snapshot-repo`, and `compact` acquires `fcntl.flock(LOCK_EX)` on `.nblm/.lock`, preventing concurrent subagents from corrupting `.nblm/registry.json` or racing on `next_part_title` / `append`.
- **Agent Attribution (`--agent <role>` or `AGY_AGENT_ROLE`)**:
  - Pass `--agent <role>` (e.g., `--agent planner`, `--agent researcher`, `--agent reviewer`) or export `AGY_AGENT_ROLE` in subagent commands.
  - Every `Update` block and `[INDEX] Log` entry records who wrote it (`(by researcher)`).
- **Resilient Offline / Rate-Limit Queue (`.nblm/outbox.jsonl`)**:
  - If NotebookLM returns an auth, network, or rate-limit error during `save` or `log`, `nblm-memory` still writes the local `.nblm/archive/` copy, updates `.nblm/brief.md`, and appends the pending op to `.nblm/outbox.jsonl` (`mode: queued-local`).
  - Run `nblm-memory flush` once connectivity/quota recovers.

## 2. Preventing Quota Waste Across Sibling Subagents
1. **Parent Passes Context Down**: When launching a subagent, include relevant excerpts from `.nblm/brief.md` (already in your context!) inside the subagent's prompt so the subagent does NOT re-query `open` or `recall`.
2. **Shared Query Cache (`.nblm/query_cache.json`)**:
   - Identical `ask` / `verify` queries across subagents automatically return the cached grounded answer (0 RPC, TTL 24h).
   - Any write to a notebook (`save`, `ingest`, `refresh-sources`) invalidates that notebook's query cache entries automatically.
3. **Research Subagents Write to NotebookLM, Return Short Digests**:
   - Instead of returning 5,000 tokens of raw findings in `send_message`, have the subagent run:
     `nblm-memory save NOTE "<Topic>" --text "<findings>" --agent researcher` (or `EXP` / `ISSUE`)
   - And reply to the parent with only a 3–5 line summary + the saved source title!

## 3. Multi-Agent Handoff Pattern (Planner ↔ Executor ↔ Verifier)
- **Planner**: Reads `.nblm/brief.md`, updates `[PLAN]` via `nblm-memory save PLAN "..." --status in-progress --agent planner` (or `sync-artifacts`).
- **Executor**: Logs bugs (`BUG`), design trade-offs (`DECISION`), and experiment metrics (`EXP`) as they happen; updates item status via `nblm-memory status "<title>" resolved`.
- **Verifier**: Runs `nblm-memory verify "<claim>" --scope docs` to cross-check claims against primary `docs` references before finalizing reports or papers.
- **Session Close**: Runs `nblm-memory log --topic "..." --text "..."` (and optionally `sync-chat`) so the next conversation's `SessionStart` hook immediately injects the updated `.nblm/brief.md`.
