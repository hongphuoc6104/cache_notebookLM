#!/usr/bin/env python3
"""Cross-OS ready-made script to bootstrap a project workspace with cache_notebookLM.

Usage:
    python scripts/bootstrap_project.py [--cwd PATH] [--project NAME] [--account PROFILE_OR_EMAIL] [...]

Preserves stdout/stderr and exact exit codes (including exit code 3 when multiple
Google accounts exist and the agent/user must select one first).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPTS_DIR.parent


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


def split_cwd_arg(argv: Sequence[str]) -> tuple[Path | None, list[str]]:
    remaining: list[str] = []
    target_cwd: Path | None = None
    args = list(argv)
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--cwd" and i + 1 < len(args):
            target_cwd = Path(args[i + 1]).expanduser().resolve()
            i += 2
            continue
        if tok.startswith("--cwd="):
            target_cwd = Path(tok.split("=", 1)[1]).expanduser().resolve()
            i += 1
            continue
        remaining.append(tok)
        i += 1
    return target_cwd, remaining


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    target_cwd, forward_args = split_cwd_arg(raw)
    cmd = [select_python(PLUGIN_DIR), str(PLUGIN_DIR / "bin" / "nblm_memory.py"), "bootstrap", *forward_args]
    proc = subprocess.run(cmd, cwd=str(target_cwd) if target_cwd else None)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
