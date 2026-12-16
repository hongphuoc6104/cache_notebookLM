#!/usr/bin/env python3
"""Gemini CLI adapter installer for cache_notebookLM.

Installs/uninstalls into <home>/.gemini/:
  - skills/notebooklm  (symlink or managed copy of <plugin_dir>/skills/notebooklm;
                        Antigravity only scans ~/.gemini/config/, so no duplicate load)
  - GEMINI.md          (marked block from <plugin_dir>/rules/global_rule.md;
                        shares exact same markers with Antigravity without duplicating)
  - settings.json      (JSON-merged SessionStart, AfterTool, AfterAgent hooks;
                        not read by Antigravity)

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
    LEGACY_GEMINI_RULE_RE,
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

HOOK_MARKER = "adapters/gemini/hooks.py"
HOOK_NAME_PREFIX = "cache-notebooklm-"


def build_hooks_config(plugin_dir: Path, *, platform_name: str | None = None) -> dict[str, list[dict[str, Any]]]:
    py = resolve_hook_python(plugin_dir, platform_name=platform_name)
    hook_script = plugin_dir / "adapters" / "gemini" / "hooks.py"
    return {
        "SessionStart": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "name": f"{HOOK_NAME_PREFIX}session-start",
                        "type": "command",
                        "command": format_hook_command(py, hook_script, "session_start"),
                        "description": "Inject NotebookLM local cache (.nblm/brief.md) or bootstrap reminder",
                        "timeout": 5000,
                    }
                ],
            }
        ],
        "AfterTool": [
            {
                "matcher": "run_shell_command",
                "hooks": [
                    {
                        "name": f"{HOOK_NAME_PREFIX}after-tool",
                        "type": "command",
                        "command": format_hook_command(py, hook_script, "after_tool"),
                        "description": "Record nblm-memory log/sync-chat executions",
                        "timeout": 5000,
                    }
                ],
            }
        ],
        "AfterAgent": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "name": f"{HOOK_NAME_PREFIX}after-agent",
                        "type": "command",
                        "command": format_hook_command(py, hook_script, "after_agent"),
                        "description": "Remind to run nblm-memory log after substantial work",
                        "timeout": 5000,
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
) -> dict[str, Any]:
    home_dir = Path(home).expanduser()
    plug_dir = Path(plugin_dir).resolve()
    gemini_dir = home_dir / ".gemini"

    skill_res = install_skill(
        plug_dir / "skills" / "notebooklm",
        gemini_dir / "skills" / "notebooklm",
        dry_run=dry_run,
    )
    rule_res = upsert_marked_block(
        gemini_dir / "GEMINI.md",
        read_global_rule(plug_dir),
        dry_run=dry_run,
        legacy_pattern=LEGACY_GEMINI_RULE_RE,
    )
    hooks_res = merge_hooks_json(
        gemini_dir / "settings.json",
        build_hooks_config(plug_dir, platform_name=platform_name),
        marker_substr=HOOK_MARKER,
        name_prefix=HOOK_NAME_PREFIX,
        dry_run=dry_run,
    )
    return {
        "agent": "gemini",
        "dry_run": dry_run,
        "skill": skill_res,
        "rules": rule_res,
        "hooks": hooks_res,
        "notes": [
            "Optional extension link: `gemini extensions link <repo>/adapters/gemini`.",
            "Safe alongside Antigravity: Antigravity only loads ~/.gemini/config/ plugins and shares the marked block in ~/.gemini/GEMINI.md.",
        ],
    }


def uninstall(
    home: Path,
    plugin_dir: Path,
    dry_run: bool = False,
    *,
    keep_shared_rules: bool | None = None,
) -> dict[str, Any]:
    home_dir = Path(home).expanduser()
    plug_dir = Path(plugin_dir).resolve()
    gemini_dir = home_dir / ".gemini"

    skill_res = uninstall_skill(
        gemini_dir / "skills" / "notebooklm",
        plug_dir / "skills" / "notebooklm",
        dry_run=dry_run,
    )

    antigravity_installed = (gemini_dir / "config" / "plugins" / "notebooklm").exists()
    should_keep_rules = antigravity_installed if keep_shared_rules is None else keep_shared_rules
    if should_keep_rules:
        rule_res = {"path": str(gemini_dir / "GEMINI.md"), "action": "kept_shared_with_antigravity"}
    else:
        rule_res = remove_marked_block(gemini_dir / "GEMINI.md", dry_run=dry_run)

    hooks_res = remove_hooks_json(
        gemini_dir / "settings.json",
        marker_substr=HOOK_MARKER,
        name_prefix=HOOK_NAME_PREFIX,
        remove_if_empty=False,
        dry_run=dry_run,
    )
    return {
        "agent": "gemini",
        "dry_run": dry_run,
        "skill": skill_res,
        "rules": rule_res,
        "hooks": hooks_res,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install/uninstall cache_notebookLM adapter for Gemini CLI.")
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
