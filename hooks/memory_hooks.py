#!/usr/bin/env python3
"""NotebookLM memory hooks (stdlib only, no network — must stay fast <50 ms).

Agent-neutral API (importable by Claude Code, Codex CLI, Gemini CLI shims):
  session_context(cwd, workspace_paths=None, conversation_id=None) -> str | None
  record_tool_use(command_text, conversation_id=None, transcript_path=None, had_error=False) -> bool
  stop_reminder(payload) -> str | None

Antigravity CLI entry points (stdin JSON -> stdout protojson):
  python hooks/memory_hooks.py session_start
  python hooks/memory_hooks.py post_tool
  python hooks/memory_hooks.py stop
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

MIN_NEW_LINES = 80
FORCE_LOG_LINES = 160
WORK_MARKERS = (
    "write_file",
    "edit_file",
    "Write",
    "Edit",
    "colab",
    "nblm-memory save",
    "nblm-memory status",
    "nblm-memory ingest",
)
OPEN = {"open", "in-progress", "blocked"}
REPO_URL = "https://github.com/hongphuoc6104/cache_notebookLM.git"
_META_ACCOUNT_KEYS = {"default", "version", "updated", "created", "schema"}


def notebooklm_home() -> Path:
    env_home = os.environ.get("NOTEBOOKLM_HOME")
    return Path(env_home).expanduser() if env_home else (Path.home() / ".notebooklm")


def state_path() -> Path:
    plugin_data = os.environ.get("PLUGIN_DATA")
    base = Path(plugin_data).expanduser() if plugin_data else notebooklm_home()
    return base / "hook_state.json"


def load_state() -> dict[str, Any]:
    try:
        return json.loads(state_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(s: dict[str, Any]) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if len(s) > 200:
        s = dict(sorted(s.items(), key=lambda kv: kv[1].get("ts", 0))[-200:])
    p.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")


def find_project_root(
    cwd: str | Path | None = None,
    workspace_paths: list[str | Path] | None = None,
) -> Path | None:
    candidates: list[str | Path] = []
    if cwd:
        candidates.append(cwd)
    if workspace_paths:
        candidates.extend(workspace_paths)
    for w in candidates:
        if not w:
            continue
        try:
            d = Path(w)
            for p in [d, *d.parents]:
                if (p / ".notebooklm.json").exists():
                    return p
        except OSError:
            continue
    return None


def project_root(inp: dict[str, Any]) -> Path | None:
    return find_project_root(
        inp.get("cwd"),
        inp.get("workspacePaths") or inp.get("workspace_paths"),
    )


def is_bootstrappable_workspace(inp: dict[str, Any]) -> Path | None:
    import tempfile

    home = Path.home().resolve()
    gemini_dir = (home / ".gemini").resolve()
    tmp_dirs = {Path(tempfile.gettempdir()).resolve()}
    if os.name != "nt":
        try:
            tmp_dirs.add(Path("/tmp").resolve())
        except OSError:
            pass
    paths = [*(inp.get("workspacePaths") or inp.get("workspace_paths") or []), inp.get("cwd")]
    for w in paths:
        if not w:
            continue
        try:
            d = Path(w).resolve()
        except Exception:
            continue
        if not d.is_dir():
            continue
        if d == home or d == d.parent or d in tmp_dirs:
            continue
        if d == gemini_dir or gemini_dir in d.parents or any(t in d.parents for t in tmp_dirs):
            continue
        return d
    return None


def count_known_profiles(nb_home: Path | None = None) -> int:
    """Count profiles listed in ~/.notebooklm/accounts.json (0 if missing/unreadable)."""
    acc_path = (nb_home or notebooklm_home()) / "accounts.json"
    if not acc_path.is_file():
        return 0
    try:
        data = json.loads(acc_path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for key in ("profiles", "accounts"):
            val = data.get(key)
            if isinstance(val, dict):
                return len(val)
            if isinstance(val, list):
                return len(val)
        return sum(1 for k in data if k not in _META_ACCOUNT_KEYS)
    return 0


def _has_account_binding(cfg: dict[str, Any]) -> bool:
    acc = cfg.get("account")
    if isinstance(acc, dict):
        return bool(str(acc.get("profile") or "").strip())
    if isinstance(acc, str):
        return bool(acc.strip())
    return False


def transcript_stats(transcript_path: str | Path | None, start_line: int = 0) -> tuple[int, bool]:
    if not transcript_path:
        return 0, False
    try:
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except Exception:
        return 0, False
    tail = "".join(lines[max(0, start_line):])
    has_work = any(m in tail for m in WORK_MARKERS)
    return len(lines), has_work


def session_context(
    cwd: str | Path | dict[str, Any] | None = None,
    *,
    workspace_paths: list[str | Path] | None = None,
    conversation_id: str | None = None,
    update_state: bool = True,
) -> str | None:
    """Return the SessionStart context message to inject, or None if not applicable."""
    if isinstance(cwd, dict):
        inp = cwd
        cwd_val = inp.get("cwd")
        ws_paths = inp.get("workspacePaths") or inp.get("workspace_paths")
        conv = inp.get("conversationId") or inp.get("session_id") or inp.get("conversation_id")
    else:
        cwd_val = cwd
        ws_paths = workspace_paths
        conv = conversation_id
        inp = {"cwd": str(cwd_val) if cwd_val else None, "workspacePaths": [str(p) for p in (ws_paths or [])]}

    root = find_project_root(cwd_val, ws_paths)
    if not root:
        ws = is_bootstrappable_workspace(inp)
        if not ws:
            return None
        return (
            f"[NotebookLM Uninitialized Project — Global Rule] Workspace '{ws.name}' has no .notebooklm.json yet. "
            f"Before substantive work, bootstrap NotebookLM cache from {REPO_URL} by running: "
            f'`nblm-memory bootstrap --project "{ws.name}"` '
            "(creates/binds Memory + Docs notebooks, .nblm/toolkit, and .nblm/brief.md)."
        )

    try:
        cfg = json.loads((root / ".notebooklm.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    proj = cfg.get("project") or root.name

    if conv and update_state:
        try:
            reg_log_ts = json.loads((root / ".nblm" / "registry.json").read_text(encoding="utf-8")).get("last_log_ts", 0)
        except Exception:
            reg_log_ts = 0
        s = load_state()
        if conv not in s:
            s[conv] = {"lines": 0, "log_ts": reg_log_ts, "ts": time.time()}
            save_state(s)

    tips: list[str] = []
    if not _has_account_binding(cfg) and count_known_profiles() > 1:
        tips.append(
            "Account not bound to this project (multiple profiles configured): "
            "run `nblm-memory account discover --json` and ask the user which account to use, "
            "then bind with `nblm-memory account use <profile|email> --project`."
        )
    if not (root / ".nblm" / "toolkit").exists():
        tips.append("Tip: run `nblm-memory bootstrap --offline-only` to link .nblm/toolkit from cache_notebookLM.")
    outbox = root / ".nblm" / "outbox.jsonl"
    if outbox.exists() and outbox.read_text(encoding="utf-8", errors="replace").strip():
        tips.append("Pending items in .nblm/outbox.jsonl — run `nblm-memory flush`.")
    tip_block = ("\n" + "\n".join(tips)) if tips else ""

    brief_path = root / ".nblm" / "brief.md"
    if brief_path.exists():
        brief = brief_path.read_text(encoding="utf-8", errors="replace").strip()
        if brief:
            if len(brief) > 3700:
                brief = brief[:3680].rstrip() + "\n...(truncated)"
            return (
                f"[NotebookLM Local Cache — {proj}] (pre-loaded from .nblm/brief.md; "
                "DO NOT run `nblm-memory open` or `recall` unless needing deeper past details "
                "or `--scope docs` for references)\n\n" + brief + tip_block
            )

    nbs = cfg.get("notebooks", {})
    reg: dict[str, Any] = {}
    try:
        reg = json.loads((root / ".nblm" / "registry.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    items = reg.get("items", {})
    open_items = sorted(
        (it.get("status"), it.get("title", "?"))
        for it in items.values()
        if it.get("status") in OPEN
    )
    chats = sorted((it.get("updated", ""), it.get("title")) for it in items.values() if it.get("kind") == "CHAT")
    lines = [
        f"[NotebookLM memory] Project '{proj}' — memory '{nbs.get('memory', {}).get('title')}', "
        f"docs '{nbs.get('docs', {}).get('title')}'.",
        "Check .nblm/brief.md or `nblm-memory recall` before substantive work; "
        "save PLAN/ISSUE/BUG/DECISION/EXP as they arise; end with `nblm-memory log`.",
    ]
    if open_items:
        lines.append("Open items (cached): " + "; ".join(f"{t} [{s}]" for s, t in open_items[:12]))
    if chats:
        lines.append(f"Last chat log: {chats[-1][1]} (updated {chats[-1][0]})")
    if tips:
        lines.extend(tips)
    return "\n".join(lines)


def record_tool_use(
    command_text: str,
    *,
    conversation_id: str | None = None,
    transcript_path: str | Path | None = None,
    had_error: bool = False,
) -> bool:
    """Record a successful `nblm-memory log` / `sync-chat` tool call."""
    if had_error or not command_text:
        return False
    if "log" not in command_text and "sync-chat" not in command_text:
        return False
    import re

    if not re.search(r"nblm[-_]memory(?:\.py|\.cmd|\.ps1)?\s+(?:log|sync-chat)\b", command_text):
        return False
    s = load_state()
    now_lines, _ = transcript_stats(transcript_path)
    s[conversation_id or "?"] = {"lines": now_lines, "ts": time.time()}
    save_state(s)
    return True


def stop_reminder(payload: dict[str, Any]) -> str | None:
    """Return a reminder string if substantial work was done since last session log, else None."""
    root = project_root(payload)
    continuation = payload.get("continuationActive") or payload.get("stop_hook_active")
    term_reason = payload.get("terminationReason")
    if (
        continuation
        or not payload.get("fullyIdle", True)
        or (term_reason is not None and term_reason != "NO_TOOL_CALL")
        or not root
    ):
        return None

    conv = payload.get("conversationId") or payload.get("session_id") or payload.get("conversation_id") or "?"
    tpath = payload.get("transcriptPath") or payload.get("transcript_path")
    s = load_state()
    entry = s.get(conv, {})
    last = entry.get("lines", 0)
    now_lines, has_work = transcript_stats(tpath, start_line=last)
    try:
        reg_log_ts = json.loads((root / ".nblm" / "registry.json").read_text(encoding="utf-8")).get("last_log_ts", 0)
    except Exception:
        reg_log_ts = 0
    if "log_ts" in entry and reg_log_ts and reg_log_ts > entry["log_ts"]:
        s[conv] = {"lines": now_lines, "log_ts": reg_log_ts, "ts": time.time()}
        save_state(s)
        return None
    new_lines = now_lines - last
    if (new_lines >= MIN_NEW_LINES and has_work) or new_lines >= FORCE_LOG_LINES:
        return (
            "NotebookLM memory rule: substantial work done since last session log. "
            "Before finishing, save any new PLAN/ISSUE/BUG/DECISION/EXP, optionally run "
            "`nblm-memory sync-artifacts` / `nblm-memory sync-chat`, and run "
            '`nblm-memory log --topic "<topic>" --text "<request, done, files, results, follow-ups>"` '
            "in the project root, then reply briefly to the user."
        )
    return None


def emit(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))


def session_start(inp: dict[str, Any]) -> None:
    msg = session_context(inp)
    if not msg:
        return emit({})
    emit({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]})


def post_tool(inp: dict[str, Any]) -> None:
    call = inp.get("toolCall") or {}
    cmd = json.dumps(call.get("args") or {}, ensure_ascii=False)
    record_tool_use(
        cmd,
        conversation_id=inp.get("conversationId") or inp.get("session_id"),
        transcript_path=inp.get("transcriptPath") or inp.get("transcript_path"),
        had_error=bool(inp.get("error")),
    )
    emit({})


def stop(inp: dict[str, Any]) -> None:
    reason = stop_reminder(inp)
    if reason:
        return emit({"decision": "continue", "reason": reason})
    emit({"decision": "allow"})


def _configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


if __name__ == "__main__":
    _configure_stdio()
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        data = {}
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    handler = {"session_start": session_start, "post_tool": post_tool, "stop": stop}.get(action)
    if handler:
        handler(data)
    else:
        emit({})
