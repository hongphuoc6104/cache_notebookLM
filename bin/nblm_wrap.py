#!/usr/bin/env python3
"""Cross-platform Python wrapper around `notebooklm` CLI.

- Automatically prepends `-p <resolve_profile()>` unless `-p`, `--profile`, or
  `--storage` is already specified.
- On an authentication-related failure, calls `sync_auth(profile)` once and
  retries the command.
- Preserves stdin, stdout/stderr separation, and exact exit codes.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

BIN_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = BIN_DIR.parent
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

AUTH_ERROR_RE = re.compile(
    r"auth|login|cookie|unauthori|expired|\b401\b|\b403\b",
    re.IGNORECASE,
)

# Root-level Click options in `notebooklm` that consume a following argument.
_ROOT_VALUE_OPTS = {"-p", "--profile", "--storage", "--backend"}


def normalize_os(platform_name: str | None = None) -> str:
    raw = (platform_name or sys.platform).lower()
    if raw.startswith("win") or raw in ("nt", "windows"):
        return "windows"
    if raw == "darwin" or raw.startswith("mac"):
        return "macos"
    return "linux"


def venv_python_path(plugin_dir: Path = PLUGIN_DIR, platform_name: str | None = None) -> Path:
    if normalize_os(platform_name) == "windows":
        return plugin_dir / ".venv" / "Scripts" / "python.exe"
    return plugin_dir / ".venv" / "bin" / "python"


def select_python(plugin_dir: Path = PLUGIN_DIR, platform_name: str | None = None) -> str:
    candidate = venv_python_path(plugin_dir, platform_name)
    if candidate.is_file():
        return str(candidate)
    return sys.executable


def _fallback_resolve_profile(cwd: Path | None = None) -> str:
    env_prof = (os.environ.get("NBLM_PROFILE") or "").strip()
    if env_prof:
        return env_prof
    cur = (cwd or Path.cwd()).resolve()
    for p in (cur, *cur.parents):
        cfg = p / ".notebooklm.json"
        if cfg.is_file():
            try:
                data = json.loads(cfg.read_text(encoding="utf-8"))
                acct = data.get("account")
                if isinstance(acct, dict) and acct.get("profile"):
                    return str(acct["profile"]).strip()
            except Exception:
                pass
            break
    nblm_home = Path(os.environ.get("NOTEBOOKLM_HOME") or (Path.home() / ".notebooklm"))
    accts_path = nblm_home / "accounts.json"
    if accts_path.is_file():
        try:
            reg = json.loads(accts_path.read_text(encoding="utf-8"))
            if reg.get("default"):
                return str(reg["default"]).strip()
        except Exception:
            pass
    return "default"


def _resolve_profile(cwd: Path | None = None) -> str:
    try:
        from nblm_accounts import resolve_profile  # type: ignore

        return resolve_profile(cwd=cwd)
    except Exception:
        return _fallback_resolve_profile(cwd=cwd)


def _sync_auth(profile: str) -> dict[str, Any]:
    from nblm_accounts import sync_auth  # type: ignore

    return sync_auth(profile)


def inspect_cli_args(argv: Sequence[str]) -> dict[str, Any]:
    """Parse root options of `notebooklm` without confusing subcommand `-p` flags
    (e.g. `notebooklm share add ... -p viewer`).
    """
    explicit_profile: str | None = None
    explicit_storage = False
    subcommand: str | None = None
    is_help_or_version = False

    args = list(argv)
    n = len(args)
    i = 0
    in_root = True

    while i < n:
        tok = args[i]
        if tok == "--":
            break

        if in_root:
            if tok in ("--help", "-h", "--version"):
                is_help_or_version = True
                i += 1
                continue
            if tok in ("-p", "--profile"):
                explicit_profile = args[i + 1] if i + 1 < n else ""
                i += 2
                continue
            if tok.startswith("--profile="):
                explicit_profile = tok.split("=", 1)[1]
                i += 1
                continue
            if tok.startswith("-p") and len(tok) > 2:
                explicit_profile = tok[2:]
                i += 1
                continue
            if tok == "--storage":
                explicit_storage = True
                i += 2
                continue
            if tok.startswith("--storage="):
                explicit_storage = True
                i += 1
                continue
            if tok in _ROOT_VALUE_OPTS:
                i += 2
                continue
            if any(tok.startswith(f"{opt}=") for opt in _ROOT_VALUE_OPTS if opt.startswith("--")):
                i += 1
                continue
            if tok.startswith("-"):
                i += 1
                continue
            subcommand = tok
            in_root = False
            i += 1
            continue

        # Subcommand tokens: long `--profile` and `--storage` remain unambiguous
        if tok in ("--help", "-h"):
            is_help_or_version = True
        elif tok == "--profile":
            explicit_profile = args[i + 1] if i + 1 < n else ""
            i += 2
            continue
        elif tok.startswith("--profile="):
            explicit_profile = tok.split("=", 1)[1]
        elif tok == "--storage" or tok.startswith("--storage="):
            explicit_storage = True
            if tok == "--storage":
                i += 2
                continue
        i += 1

    has_explicit_target = (explicit_profile is not None) or explicit_storage
    return {
        "has_explicit_target": has_explicit_target,
        "explicit_profile": explicit_profile,
        "explicit_storage": explicit_storage,
        "subcommand": subcommand,
        "is_help_or_version": is_help_or_version,
    }


def build_notebooklm_argv(argv: Sequence[str], resolved_profile: str | None) -> list[str]:
    info = inspect_cli_args(argv)
    if info["has_explicit_target"] or info["is_help_or_version"] or not resolved_profile:
        return list(argv)
    return ["-p", resolved_profile, *argv]


def looks_like_auth_error(output: str) -> bool:
    return bool(AUTH_ERROR_RE.search(output or ""))


def _write_bytes(stream: Any, data: bytes) -> None:
    if not data:
        return
    buf = getattr(stream, "buffer", None)
    if buf is not None:
        buf.write(data)
        buf.flush()
    else:
        stream.write(data.decode("utf-8", errors="replace"))
        stream.flush()


def run_wrapped(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    plugin_dir: Path = PLUGIN_DIR,
    resolve_fn: Callable[[Path | None], str] | None = None,
    sync_fn: Callable[[str], dict[str, Any]] | None = None,
    runner: Callable[[list[str], bytes | None], subprocess.CompletedProcess[bytes]] | None = None,
    stdin_bytes: bytes | None = None,
    stdin_is_tty: bool | None = None,
) -> int:
    info = inspect_cli_args(argv)
    resolver = resolve_fn or _resolve_profile
    syncer = sync_fn or _sync_auth

    if info["explicit_profile"] is not None:
        profile: str | None = info["explicit_profile"] or None
    elif info["explicit_storage"] or info["is_help_or_version"]:
        profile = None
    else:
        profile = resolver(cwd)

    final_args = build_notebooklm_argv(argv, profile)
    cmd = [select_python(plugin_dir), "-m", "notebooklm", *final_args]

    # Interactive browser login or help/version: inherit terminal stdio directly
    if runner is None and (info["subcommand"] == "login" or info["is_help_or_version"]):
        return subprocess.run(cmd).returncode

    is_tty = sys.stdin.isatty() if stdin_is_tty is None else stdin_is_tty
    if stdin_bytes is None and not is_tty and runner is None:
        stdin_bytes = sys.stdin.buffer.read()

    def _exec(command: list[str]) -> subprocess.CompletedProcess[bytes]:
        if runner is not None:
            return runner(command, stdin_bytes)
        if stdin_bytes is not None:
            return subprocess.run(
                command,
                input=stdin_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        return subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    proc = _exec(cmd)
    if proc.returncode == 0:
        _write_bytes(sys.stdout, proc.stdout)
        _write_bytes(sys.stderr, proc.stderr)
        return 0

    combined = ((proc.stdout or b"") + b"\n" + (proc.stderr or b"")).decode("utf-8", errors="replace")
    can_retry = (
        looks_like_auth_error(combined)
        and not info["explicit_storage"]
        and info["subcommand"] not in ("login", "doctor")
        and bool(profile)
    )

    if can_retry and profile:
        sys.stderr.write(f"[nblm] auth error (profile={profile}) -> sync_auth\n")
        sys.stderr.flush()
        sync_ok = False
        try:
            res = syncer(profile)
            sync_ok = not isinstance(res, dict) or bool(res.get("ok", True))
        except Exception as exc:
            sys.stderr.write(f"[nblm] sync_auth failed: {exc}\n")
            sys.stderr.flush()
        if sync_ok:
            retry = _exec(cmd)
            _write_bytes(sys.stdout, retry.stdout)
            _write_bytes(sys.stderr, retry.stderr)
            return retry.returncode

    _write_bytes(sys.stdout, proc.stdout)
    _write_bytes(sys.stderr, proc.stderr)
    return proc.returncode


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    return run_wrapped(args)


if __name__ == "__main__":
    raise SystemExit(main())
