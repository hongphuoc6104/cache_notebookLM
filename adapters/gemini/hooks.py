#!/usr/bin/env python3
"""Gemini CLI hook shim delegating to agent-neutral hooks/memory_hooks.py.

Stdlib only, no network, <50 ms.
Strict JSON stdout rule (Gemini CLI): NEVER print non-JSON text to stdout.
Protocol:
  - SessionStart -> {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "..."}}
  - AfterTool    -> {} (records `nblm-memory log` / `sync-chat` execution)
  - AfterAgent   -> {"decision": "deny", "reason": "..."} or {}
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

PLUGIN_DIR = Path(__file__).resolve().parents[2]


def _load_memory_hooks():
    mod = sys.modules.get("nblm_memory_hooks")
    if mod is not None:
        return mod
    spec = importlib.util.spec_from_file_location("nblm_memory_hooks", PLUGIN_DIR / "hooks" / "memory_hooks.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load memory_hooks.py from {PLUGIN_DIR}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["nblm_memory_hooks"] = mod
    spec.loader.exec_module(mod)
    return mod


memory_hooks = _load_memory_hooks()


def handle_session_start(data: dict[str, Any]) -> dict[str, Any]:
    msg = memory_hooks.session_context(data)
    if not msg:
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": msg,
        }
    }


def handle_after_tool(data: dict[str, Any]) -> dict[str, Any]:
    tool_input = data.get("tool_input")
    if isinstance(tool_input, dict):
        cmd = str(tool_input.get("command") or tool_input.get("cmd") or json.dumps(tool_input, ensure_ascii=False))
    elif isinstance(tool_input, str):
        cmd = tool_input
    else:
        cmd = str(data.get("command") or "")

    tool_resp = data.get("tool_response")
    resp_err = False
    if isinstance(tool_resp, dict):
        exit_code = tool_resp.get("exitCode", tool_resp.get("exit_code"))
        resp_err = bool(
            tool_resp.get("is_error")
            or tool_resp.get("error")
            or (exit_code is not None and exit_code != 0)
        )
    had_error = bool(data.get("error") or resp_err)

    memory_hooks.record_tool_use(
        cmd,
        conversation_id=data.get("session_id") or data.get("conversationId"),
        transcript_path=data.get("transcript_path") or data.get("transcriptPath"),
        had_error=had_error,
    )
    return {}


def handle_after_agent(data: dict[str, Any]) -> dict[str, Any]:
    reason = memory_hooks.stop_reminder(data)
    if reason:
        return {"decision": "deny", "reason": reason}
    return {}


def _configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = sys.argv[1:] if argv is None else argv
    action = args[0] if args else ""
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}

    handlers = {
        "session_start": handle_session_start,
        "after_tool": handle_after_tool,
        "after_agent": handle_after_agent,
    }
    fn = handlers.get(action)
    out = fn(data) if fn else {}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
