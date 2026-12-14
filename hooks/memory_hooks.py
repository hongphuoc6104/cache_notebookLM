#!/usr/bin/env python3
"""NotebookLM memory hooks (stdlib only, no network — must stay fast).

  session_start : inject .nblm/brief.md for initialized projects, or prompt
                  global bootstrap from cache_notebookLM for new workspaces.
  post_tool     : record when `nblm-memory log` or `sync-chat` ran.
  stop          : prompt session logging after substantial work.
"""
import json
import os
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("PLUGIN_DATA") or Path.home() / ".notebooklm") / "hook_state.json"
MIN_NEW_LINES = 80
FORCE_LOG_LINES = 160
WORK_MARKERS = ("write_file", "edit_file", "colab", "nblm-memory save", "nblm-memory status", "nblm-memory ingest")
OPEN = {"open", "in-progress", "blocked"}
REPO_URL = "https://github.com/hongphuoc6104/cache_notebookLM.git"


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}


def save_state(s: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    if len(s) > 200:
        s = dict(sorted(s.items(), key=lambda kv: kv[1].get("ts", 0))[-200:])
    STATE.write_text(json.dumps(s))


def project_root(inp: dict) -> Path | None:
    for w in [inp.get("cwd"), *(inp.get("workspacePaths") or [])]:
        if not w:
            continue
        d = Path(w)
        for p in [d, *d.parents]:
            if (p / ".notebooklm.json").exists():
                return p
    return None


def is_bootstrappable_workspace(inp: dict) -> Path | None:
    home = Path.home().resolve()
    gemini_dir = (home / ".gemini").resolve()
    tmp_dir = Path("/tmp").resolve()
    for w in [*(inp.get("workspacePaths") or []), inp.get("cwd")]:
        if not w:
            continue
        try:
            d = Path(w).resolve()
        except Exception:
            continue
        if not d.is_dir():
            continue
        if d in (home, Path("/"), tmp_dir):
            continue
        if d == gemini_dir or gemini_dir in d.parents or tmp_dir in d.parents:
            continue
        return d
    return None


def transcript_stats(inp: dict, start_line: int = 0) -> tuple[int, bool]:
    t = inp.get("transcriptPath")
    try:
        with open(t, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except Exception:
        return 0, False
    tail = "".join(lines[max(0, start_line):])
    has_work = any(m in tail for m in WORK_MARKERS)
    return len(lines), has_work


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))


def session_start(inp: dict) -> None:
    root = project_root(inp)
    if not root:
        ws = is_bootstrappable_workspace(inp)
        if not ws:
            return emit({})
        msg = (
            f"[NotebookLM Uninitialized Project — Global Rule] Workspace '{ws.name}' has no .notebooklm.json yet. "
            f"Before substantive work, bootstrap NotebookLM cache from {REPO_URL} by running: "
            f"`nblm-memory bootstrap --project \"{ws.name}\"` "
            "(creates/binds Memory + Docs notebooks, .nblm/toolkit, and .nblm/brief.md)."
        )
        return emit({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]})

    cfg = json.loads((root / ".notebooklm.json").read_text())
    proj = cfg.get("project") or root.name
    conv = inp.get("conversationId")
    if conv:
        try:
            reg_log_ts = json.loads((root / ".nblm" / "registry.json").read_text()).get("last_log_ts", 0)
        except Exception:
            reg_log_ts = 0
        s = load_state()
        if conv not in s:
            s[conv] = {"lines": 0, "log_ts": reg_log_ts, "ts": time.time()}
            save_state(s)

    tips: list[str] = []
    if not (root / ".nblm" / "toolkit").exists():
        tips.append("Tip: run `nblm-memory bootstrap --offline-only` to link .nblm/toolkit from cache_notebookLM.")
    outbox = root / ".nblm" / "outbox.jsonl"
    if outbox.exists() and outbox.read_text(errors="replace").strip():
        tips.append("Pending items in .nblm/outbox.jsonl — run `nblm-memory flush`.")
    tip_line = ("\n" + " ".join(tips)) if tips else ""

    brief_path = root / ".nblm" / "brief.md"
    if brief_path.exists():
        brief = brief_path.read_text(encoding="utf-8", errors="replace").strip()
        if brief:
            if len(brief) > 3700:
                brief = brief[:3680].rstrip() + "\n...(truncated)"
            msg = (
                f"[NotebookLM Local Cache — {proj}] (pre-loaded from .nblm/brief.md; "
                "DO NOT run `nblm-memory open` or `recall` unless needing deeper past details "
                "or `--scope docs` for references)\n\n" + brief + tip_line
            )
            return emit({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]})

    nbs = cfg.get("notebooks", {})
    reg = {}
    try:
        reg = json.loads((root / ".nblm" / "registry.json").read_text())
    except Exception:
        pass
    items = reg.get("items", {})
    open_items = sorted((it.get("status"), it.get("title", "?")) for it in items.values()
                        if it.get("status") in OPEN)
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
    emit({"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(lines)}}]})


def post_tool(inp: dict) -> None:
    call = inp.get("toolCall") or {}
    cmd = json.dumps(call.get("args") or {})
    if ("nblm-memory log" in cmd or "nblm-memory sync-chat" in cmd) and not inp.get("error"):
        s = load_state()
        now_lines, _ = transcript_stats(inp)
        s[inp.get("conversationId", "?")] = {"lines": now_lines, "ts": time.time()}
        save_state(s)
    emit({})


def stop(inp: dict) -> None:
    root = project_root(inp)
    if (inp.get("continuationActive") or not inp.get("fullyIdle", True)
            or inp.get("terminationReason") != "NO_TOOL_CALL" or not root):
        return emit({"decision": "allow"})
    conv = inp.get("conversationId", "?")
    s = load_state()
    entry = s.get(conv, {})
    last = entry.get("lines", 0)
    now_lines, has_work = transcript_stats(inp, start_line=last)
    try:
        reg_log_ts = json.loads((root / ".nblm" / "registry.json").read_text()).get("last_log_ts", 0)
    except Exception:
        reg_log_ts = 0
    if "log_ts" in entry and reg_log_ts and reg_log_ts > entry["log_ts"]:
        s[conv] = {"lines": now_lines, "log_ts": reg_log_ts, "ts": time.time()}
        save_state(s)
        return emit({"decision": "allow"})
    new_lines = now_lines - last
    if (new_lines >= MIN_NEW_LINES and has_work) or new_lines >= FORCE_LOG_LINES:
        return emit({
            "decision": "continue",
            "reason": (
                "NotebookLM memory rule: substantial work done since last session log. "
                "Before finishing, save any new PLAN/ISSUE/BUG/DECISION/EXP, optionally run "
                "`nblm-memory sync-artifacts` / `nblm-memory sync-chat`, and run "
                "`nblm-memory log --topic \"<topic>\" --text \"<request, done, files, results, follow-ups>\"` "
                "in the project root, then reply briefly to the user."
            ),
        })
    emit({"decision": "allow"})


if __name__ == "__main__":
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        data = {}
    {"session_start": session_start, "post_tool": post_tool, "stop": stop}[sys.argv[1]](data)
