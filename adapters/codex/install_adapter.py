#!/usr/bin/env python3
"""OpenAI Codex CLI adapter installer for cache_notebookLM.

Installs/uninstalls into <home>/.codex/ (or explicit codex_dir):
  - skills/notebooklm  (symlink or managed copy of <plugin_dir>/skills/notebooklm)
  - AGENTS.md          (marked block from <plugin_dir>/rules/global_rule.md)
  - hooks.json         (JSON-merged SessionStart, PostToolUse, Stop hooks)

Idempotent, cross-OS (Linux/macOS/Windows), never clobbers unrelated user config.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from adapters.common import (  # noqa: E402
    format_hook_command,
    install_skill,
    merge_hooks_json,
    read_global_rule,
    remove_hooks_json,
    remove_marked_block,
    resolve_hook_python,
    uninstall_skill,
    upsert_marked_block,
)

HOOK_MARKER = "adapters/codex/hooks.py"


def build_hooks_config(plugin_dir: Path, *, platform_name: str | None = None) -> dict[str, list[dict[str, Any]]]:
    py = resolve_hook_python(plugin_dir, platform_name=platform_name)
    hook_script = plugin_dir / "adapters" / "codex" / "hooks.py"
    return {
        "SessionStart": [
            {
                "matcher": "",
                "hooks": [
                    {
                        "type": "command",
                        "command": format_hook_command(py, hook_script, "session_start"),
                        "timeout": 5,
                    }
                ],
            }
        ],
        "PostToolUse": [
            {
                "matcher": "Bash",
                "hooks": [
                    {
                        "type": "command",
                        "command": format_hook_command(py, hook_script, "post_tool"),
                        "timeout": 5,
                    }
                ],
            }
        ],
        "Stop": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": format_hook_command(py, hook_script, "stop"),
                        "timeout": 5,
                    }
                ],
            }
        ],
    }


def install(
    home: Path,
    plugin_dir: Path,
    dry_run: bool = False,
    *,
    platform_name: str | None = None,
    codex_dir: Path | None = None,
) -> dict[str, Any]:
    home_dir = Path(home).expanduser()
    plug_dir = Path(plugin_dir).resolve()
    target_dir = Path(codex_dir).expanduser() if codex_dir is not None else (home_dir / ".codex")

    skill_res = install_skill(
        plug_dir / "skills" / "notebooklm",
        target_dir / "skills" / "notebooklm",
        dry_run=dry_run,
    )
    rule_res = upsert_marked_block(
        target_dir / "AGENTS.md",
        read_global_rule(plug_dir),
        dry_run=dry_run,
    )
    hooks_res = merge_hooks_json(
        target_dir / "hooks.json",
        build_hooks_config(plug_dir, platform_name=platform_name),
        marker_substr=HOOK_MARKER,
        dry_run=dry_run,
    )
    return {
        "agent": "codex",
        "dry_run": dry_run,
        "skill": skill_res,
        "rules": rule_res,
        "hooks": hooks_res,
        "notes": [
            "Codex CLI requires one-time approval of user hooks on first run (use `/hooks` in Codex).",
        ],
    }


def uninstall(
    home: Path,
    plugin_dir: Path,
    dry_run: bool = False,
    *,
    codex_dir: Path | None = None,
) -> dict[str, Any]:
    home_dir = Path(home).expanduser()
    plug_dir = Path(plugin_dir).resolve()
    target_dir = Path(codex_dir).expanduser() if codex_dir is not None else (home_dir / ".codex")

    skill_res = uninstall_skill(
        target_dir / "skills" / "notebooklm",
        plug_dir / "skills" / "notebooklm",
        dry_run=dry_run,
    )
    rule_res = remove_marked_block(target_dir / "AGENTS.md", dry_run=dry_run)
    hooks_res = remove_hooks_json(
        target_dir / "hooks.json",
        marker_substr=HOOK_MARKER,
        remove_if_empty=True,
        dry_run=dry_run,
    )
    return {
        "agent": "codex",
        "dry_run": dry_run,
        "skill": skill_res,
        "rules": rule_res,
        "hooks": hooks_res,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install/uninstall cache_notebookLM adapter for OpenAI Codex CLI.")
    parser.add_argument("--home", type=Path, default=Path.home(), help="Target user home directory.")
    parser.add_argument("--plugin-dir", type=Path, default=PLUGIN_ROOT, help="cache_notebookLM repository directory.")
    parser.add_argument("--dry-run", action="store_true", help="Report actions without modifying files.")
    parser.add_argument("--uninstall", action="store_true", help="Uninstall adapter instead of installing.")
    args = parser.parse_args(argv)
    res = uninstall(args.home, args.plugin_dir, dry_run=args.dry_run) if args.uninstall else install(
        args.home, args.plugin_dir, dry_run=args.dry_run
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
