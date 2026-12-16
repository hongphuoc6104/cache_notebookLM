# Multi-Agent ↔ NotebookLM Communication Bus Protocol

How main agents, Planner/Executor phases, subagents, `/swarm` workers, and cross-AI CLI agents (Antigravity, Claude Code, OpenAI Codex CLI, Gemini CLI) coordinate safely on the same workspace through NotebookLM without race conditions, account mismatches, duplicate queries, or context explosion.

## 1. Concurrency, Cross-OS Locking & Account Consistency
- **Cross-Platform Advisory File Lock (`.nblm/.lock`)**: Every `save`, `log`, `sync-*`, `snapshot-repo`, and `compact` acquires an exclusive lock on `.nblm/.lock` (`fcntl.flock` on Linux/macOS, `msvcrt.locking` on Windows), preventing concurrent subagents or parallel CLI sessions from corrupting `.nblm/registry.json` or racing on `next_part_title` / `append`.
- **Shared Account Binding (`.notebooklm.json`)**: Once a project is bound via `nblm-account use <profile> --project` (or `bootstrap --account <profile>`), every agent and subagent working inside that directory tree resolves the exact same `notebooklm-py` profile automatically (`NBLM_PROFILE` can override per process when needed).
- **Agent Attribution (`--agent <role>` or `AGY_AGENT_ROLE`)**:
  - Pass `--agent <role>` (e.g., `--agent planner`, `--agent researcher`, `--agent claude-reviewer`, `--agent codex-fixer`) or export `AGY_AGENT_ROLE` in subagent commands.
  - Every `Update` block and `[INDEX] Log` entry records who wrote it (`(by researcher)`).
- **Resilient Offline / Rate-Limit Queue (`.nblm/outbox.jsonl`)**:
  - If NotebookLM returns an auth, network, or rate-limit error during `save` or `log`, `nblm-memory` still writes the local `.nblm/archive/` copy, updates `.nblm/brief.md`, and appends the pending op to `.nblm/outbox.jsonl` (`mode: queued-local`).
  - Run `nblm-memory flush` once connectivity/quota recovers.

## 2. Preventing Quota Waste Across Sibling Agents
1. **Parent Passes Context Down**: When launching a subagent, include relevant excerpts from `.nblm/brief.md` inside the subagent's prompt so the subagent does NOT re-query `open` or `recall`.
2. **Shared Query Cache (`.nblm/query_cache.json`)**:
   - Identical `ask` / `verify` queries across agents (even across Claude Code, Codex CLI, Gemini CLI, and Antigravity working on the same repo) return the cached grounded answer (0 RPC, TTL 24h).
   - Any write to a notebook (`save`, `ingest`, `refresh-sources`) invalidates that notebook's query cache entries automatically.
3. **Research Subagents Write to NotebookLM, Return Short Digests**:
   - Instead of returning 5,000 tokens of raw findings in chat/messages, have the subagent run:
     `nblm-memory save NOTE "<Topic>" --text "<findings>" --agent researcher` (or `EXP` / `ISSUE`)
   - And reply to the parent with only a 3–5 line summary + the saved source title.

## 3. Multi-Agent Handoff Pattern (Planner ↔ Executor ↔ Verifier)
- **Planner**: Reads `.nblm/brief.md`, updates `[PLAN]` via `nblm-memory save PLAN "..." --status in-progress --agent planner` (or `sync-artifacts`).
- **Executor**: Logs bugs (`BUG`), design trade-offs (`DECISION`), and experiment metrics (`EXP`) as they happen; updates item status via `nblm-memory status "<title>" resolved`.
- **Verifier**: Runs `nblm-memory verify "<claim>" --scope docs` to cross-check claims against primary `docs` references before finalizing reports or code reviews.
- **Session Close**: Runs `nblm-memory log --topic "..." --text "..."` (and optionally `sync-chat`) so the next agent session immediately sees the updated `.nblm/brief.md`.
