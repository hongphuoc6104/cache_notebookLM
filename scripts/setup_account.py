#!/usr/bin/env python3
"""Cross-OS ready-made account discovery & binding script for humans and AI agents.

Examples:
    # AI agent / non-interactive check (exits 3 with candidates JSON if choice required):
    python scripts/setup_account.py --json
    python scripts/setup_account.py discover --json

    # Interactive terminal picker (TTY only):
    python scripts/setup_account.py

    # Bind chosen profile to current project or globally:
    python scripts/setup_account.py use <profile|email> --project
    python scripts/setup_account.py default <profile|email>

    # Import from Chrome/Edge/Brave/Chromium or log in interactively:
    python scripts/setup_account.py add --from-browser <candidate_id> --sync
    python scripts/setup_account.py login [profile]
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPTS_DIR.parent

ACCOUNT_SUBCOMMANDS = {
    "discover",
    "list",
    "use",
    "default",
    "add",
    "login",
    "sync",
    "status",
    "remove",
}


def select_python(plugin_dir: Path = PLUGIN_DIR) -> str:
    candidates = (
        [plugin_dir / ".venv" / "Scripts" / "python.exe", plugin_dir / ".venv" / "bin" / "python"]
        if os.name == "nt"
        else [plugin_dir / ".venv" / "bin" / "python", plugin_dir / ".venv" / "Scripts" / "python.exe"]
    )
    for c in candidates:
        if c.is_file():
            return str(c)
    return sys.executable


def translate_args(argv: Sequence[str], *, stdin_is_tty: bool) -> list[str]:
    args = list(argv)
    if not args:
        return ["use", "--interactive"] if stdin_is_tty else ["use", "--json"]

    if args[0] in ("-h", "--help"):
        return ["--help"]

    # Find first non-flag token to see if user passed a direct `nblm-account` subcommand
    for tok in args:
        if not tok.startswith("-"):
            if tok in ACCOUNT_SUBCOMMANDS:
                return args
            break

    # Convenience flag aliases when no subcommand was explicitly written
    if "--discover" in args:
        return ["discover", *[a for a in args if a != "--discover"]]
    if "--list" in args:
        return ["list", *[a for a in args if a != "--list"]]
    if "--status" in args:
        return ["status", *[a for a in args if a != "--status"]]
    if "--from-browser" in args:
        return ["add", *args]

    for flag, sub in (("--use", "use"), ("--default", "default"), ("--login", "login"), ("--sync", "sync")):
        if flag in args:
            idx = args.index(flag)
            rest = args[:idx] + args[idx + 1 :]
            return [sub, *rest]

    # Bare flags like `--json`, `--project`, `--cwd PATH` -> delegate to `use`
    if stdin_is_tty and "--json" not in args and "--interactive" not in args:
        return ["use", "--interactive", *args]
    return ["use", *args]


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    forwarded = translate_args(raw, stdin_is_tty=sys.stdin.isatty())
    cmd = [select_python(PLUGIN_DIR), str(PLUGIN_DIR / "bin" / "nblm_accounts.py"), *forwarded]
    proc = subprocess.run(cmd)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
