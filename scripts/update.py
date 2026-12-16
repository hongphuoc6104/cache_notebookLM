#!/usr/bin/env python3
"""Cross-OS updater for cache_notebookLM.

1. Fast-forwards the git repository if clean (skipped automatically when working
   tree has local edits or `--no-pull` is passed).
2. Re-runs `install.py` to refresh `.venv` packages, CLI shims, global rule
   block, and installed AI agent adapters.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPTS_DIR.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import install as installer  # noqa: E402


def git_pull_if_clean(repo_dir: Path, *, dry_run: bool = False) -> dict[str, Any]:
    if not (repo_dir / ".git").is_dir():
        return {"status": "skipped", "reason": "not_a_git_repo"}
    git_bin = shutil.which("git")
    if not git_bin:
        return {"status": "skipped", "reason": "git_not_found"}

    st = subprocess.run(
        [git_bin, "-C", str(repo_dir), "status", "--porcelain"],
        capture_output=True,
        text=True,
    )
    if st.returncode != 0:
        return {"status": "skipped", "reason": "git_status_failed"}
    if st.stdout.strip():
        return {"status": "skipped", "reason": "dirty_working_tree"}

    if dry_run:
        return {"status": "would_pull"}

    pull = subprocess.run(
        [git_bin, "-C", str(repo_dir), "pull", "--ff-only"],
        capture_output=True,
        text=True,
    )
    return {
        "status": "updated" if pull.returncode == 0 else "pull_failed",
        "returncode": pull.returncode,
        "output": (pull.stdout or pull.stderr).strip()[:400],
    }


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="update.py", description="Update cache_notebookLM and refresh shims/adapters.")
    p.add_argument("--no-pull", action="store_true", help="Skip `git pull --ff-only` and only re-run install.py.")
    p.add_argument(
        "--agent",
        action="append",
        dest="agents",
        default=None,
        help="Target agent(s) to refresh (default: auto).",
    )
    p.add_argument("--home", type=Path, default=None, help="Override HOME directory.")
    p.add_argument("--skip-venv", action="store_true", help="Skip virtualenv pip update.")
    p.add_argument("--dry-run", action="store_true", help="Preview update steps without modifying disk.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = p.parse_args(argv)

    git_res = {"status": "skipped", "reason": "no_pull_flag"} if args.no_pull else git_pull_if_clean(
        PLUGIN_DIR, dry_run=args.dry_run
    )
    install_res = installer.run_install(
        home=args.home,
        agents=args.agents,
        skip_venv=args.skip_venv,
        dry_run=args.dry_run,
    )
    combined = {"git": git_res, "install": install_res}

    if args.json:
        print(json.dumps(combined, indent=2, ensure_ascii=False))
    else:
        print(f"[update.py] Git: {git_res['status']}" + (f" ({git_res['reason']})" if git_res.get("reason") else ""))
        installer._print_human_report(install_res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
