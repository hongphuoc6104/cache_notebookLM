#!/usr/bin/env python3
"""Cross-OS installer for cache_notebookLM (Linux, macOS, Windows).

Sets up:
1. Plugin directory (`~/.gemini/config/plugins/notebooklm`)
2. Python virtualenv (`.venv`) via `uv` or `python -m venv` + `requirements.txt`
3. User CLI launchers/shims (`nblm`, `nblm-cdp`, `nblm-memory`, `nblm-account`)
   in `~/.local/bin` (POSIX symlinks; Windows `.cmd` + POSIX shims) + PATH hints
4. Idempotent global rule block (`<!-- cache_notebookLM:begin/end -->`) in
   `~/.gemini/GEMINI.md` (migrating legacy unmarked `install.sh` rule blocks)
5. Multi-AI agent adapters (`--agent antigravity|claude|codex|gemini|all|auto`)
6. Optional `--account` discovery / selection step via `nblm-account`.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_DIR = Path(__file__).resolve().parent
CLI_NAMES: tuple[str, ...] = ("nblm", "nblm-cdp", "nblm-memory", "nblm-account")
KNOWN_EXTERNAL_AGENTS: tuple[str, ...] = ("claude", "codex", "gemini")
ALL_AGENTS: tuple[str, ...] = ("antigravity", *KNOWN_EXTERNAL_AGENTS)

RULE_BEGIN = "<!-- cache_notebookLM:begin -->"
RULE_END = "<!-- cache_notebookLM:end -->"

# Matches legacy unmarked `cache_notebookLM` rule blocks in `~/.gemini/GEMINI.md`
# (both pre-v3 `install.sh` `"NotebookLM Universal Cache & Knowledge Hub"` and
# compact `"Bộ nhớ dự án (`cache_notebookLM`)"` bullets).
LEGACY_RULE_RE = re.compile(
    r"(?m)^[ \t]*(?:\d+\.[ \t]+)?\*\*(?:NotebookLM Universal Cache & Knowledge Hub|Bộ nhớ dự án[ \t]*\(`cache_notebookLM`\))[^\n]*"
    r"(?:\n[ \t]+[-*][^\n]*)*"
)

SYNC_IGNORE_NAMES = {
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".nblm",
    ".notebooklm.json",
    "hook_state.json",
    ".DS_Store",
    "Thumbs.db",
    ".env",
}
SYNC_IGNORE_SUBSTRINGS = ("storage_state", "cdp_config")

FALLBACK_GLOBAL_RULE = (
    "- **NotebookLM bắt buộc (`cache_notebookLM`)**: Mọi dự án phải có `.notebooklm.json`; "
    "nếu chưa có, chạy `nblm-memory bootstrap --project \"<tên>\"` trước khi làm việc.\n"
    "- **Chọn tài khoản cùng User**: Khi có >1 tài khoản hoặc mã thoát `3` (`needs_selection`), "
    "chạy `nblm-account discover --json` và hỏi user chọn, cấm tự đoán."
)


# ---------------------------------------------------------------------------
# Pure OS / environment helpers (unit-testable via platform_name & env)
# ---------------------------------------------------------------------------


def detect_os(platform_name: str | None = None, os_name: str | None = None) -> str:
    raw = (platform_name or sys.platform).lower()
    oname = (os_name or os.name).lower()
    if raw.startswith("win") or raw == "windows" or oname == "nt":
        return "windows"
    if raw == "darwin" or raw.startswith("mac"):
        return "macos"
    return "linux"


def resolve_home(
    home: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> Path:
    if home is not None:
        return Path(home).expanduser().resolve()
    e = os.environ if env is None else env
    kind = detect_os(platform_name)
    if kind == "windows":
        up = e.get("USERPROFILE")
        if up:
            return Path(up)
        hd, hp = e.get("HOMEDRIVE"), e.get("HOMEPATH")
        if hd and hp:
            return Path(f"{hd}{hp}")
    h = e.get("HOME")
    if h:
        return Path(h)
    return Path.home()


def default_plugin_dir(home: Path) -> Path:
    return home / ".gemini" / "config" / "plugins" / "notebooklm"


def default_gemini_md(home: Path) -> Path:
    return home / ".gemini" / "GEMINI.md"


def default_bin_dir(
    home: Path,
    *,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> Path:
    e = os.environ if env is None else env
    kind = detect_os(platform_name)
    if kind != "windows":
        xdg_bin = (e.get("XDG_BIN_HOME") or "").strip()
        if xdg_bin:
            return Path(xdg_bin)
    return home / ".local" / "bin"


def venv_python_path(plugin_dir: Path, platform_name: str | None = None) -> Path:
    if detect_os(platform_name) == "windows":
        return plugin_dir / ".venv" / "Scripts" / "python.exe"
    return plugin_dir / ".venv" / "bin" / "python"


def is_dir_on_path(
    bin_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> bool:
    e = os.environ if env is None else env
    kind = detect_os(platform_name)
    sep = ";" if kind == "windows" else ":"
    raw_path = e.get("PATH") or e.get("Path") or ""
    if not raw_path:
        return False

    def _norm(p: str) -> str:
        cleaned = p.strip().strip('"')
        if kind == "windows":
            return cleaned.replace("\\", "/").rstrip("/").lower()
        return cleaned.rstrip("/")

    target = _norm(str(bin_dir))
    target_resolved = _norm(str(bin_dir.resolve())) if bin_dir.exists() else target
    for entry in raw_path.split(sep):
        if not entry.strip():
            continue
        n = _norm(entry)
        if n in (target, target_resolved):
            return True
    return False


def format_path_hint(
    bin_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> str:
    e = os.environ if env is None else env
    kind = detect_os(platform_name)
    if kind == "windows":
        return (
            f"Add '{bin_dir}' to your Windows user PATH (PowerShell):\n"
            f'  $b = "{bin_dir}"; $u = [Environment]::GetEnvironmentVariable("Path", "User"); '
            'if (($u -split ";") -notcontains $b) { '
            '[Environment]::SetEnvironmentVariable("Path", "$b;$u", "User") }\n'
            f'  $env:Path = "{bin_dir};$env:Path"'
        )
    shell_name = Path(e.get("SHELL") or "").name
    if kind == "macos" or shell_name == "zsh":
        rc_file = "~/.zshrc"
    elif shell_name == "fish":
        return f"Add '{bin_dir}' to fish PATH:\n  fish_add_path \"{bin_dir}\""
    else:
        rc_file = "~/.bashrc"
    return (
        f"Add '{bin_dir}' to PATH:\n"
        f"  echo 'export PATH=\"{bin_dir}:$PATH\"' >> {rc_file} && export PATH=\"{bin_dir}:$PATH\""
    )


def build_windows_cmd_shim(plugin_dir: Path, cli_name: str) -> str:
    win_root = str(plugin_dir).replace("/", "\\").rstrip("\\")
    target = f"{win_root}\\bin\\{cli_name}.cmd"
    return f'@echo off\r\ncall "{target}" %*\r\nexit /b %ERRORLEVEL%\r\n'


def build_posix_wrapper_shim(plugin_dir: Path, cli_name: str) -> str:
    target = (plugin_dir / "bin" / cli_name).as_posix()
    return f'#!/bin/sh\nexec "{target}" "$@"\n'


# ---------------------------------------------------------------------------
# Global rule block management (pure text transforms + idempotent file write)
# ---------------------------------------------------------------------------


def clean_rule_body(rule_body: str) -> str:
    lines = []
    for line in rule_body.strip().splitlines():
        if line.strip() in (RULE_BEGIN, RULE_END):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def upsert_global_rule_text(existing_text: str, rule_body: str) -> str:
    body = clean_rule_body(rule_body)
    marked_block = f"{RULE_BEGIN}\n{body}\n{RULE_END}"
    normalized = existing_text.replace("\r\n", "\n")

    b_idx = normalized.find(RULE_BEGIN)
    e_idx = normalized.find(RULE_END)
    if b_idx != -1 and e_idx != -1 and b_idx < e_idx:
        end_pos = e_idx + len(RULE_END)
        updated = normalized[:b_idx] + marked_block + normalized[end_pos:]
        if not updated.endswith("\n"):
            updated += "\n"
        return updated

    if LEGACY_RULE_RE.search(normalized):
        updated = LEGACY_RULE_RE.sub(lambda _m: marked_block, normalized, count=1)
        if not updated.endswith("\n"):
            updated += "\n"
        return updated

    if not normalized.strip():
        return marked_block + "\n"

    return normalized.rstrip() + "\n\n" + marked_block + "\n"


def remove_global_rule_text(existing_text: str) -> str:
    normalized = existing_text.replace("\r\n", "\n")
    b_idx = normalized.find(RULE_BEGIN)
    e_idx = normalized.find(RULE_END)
    if b_idx == -1 or e_idx == -1 or b_idx >= e_idx:
        return existing_text
    before = normalized[:b_idx].rstrip()
    after = normalized[e_idx + len(RULE_END) :].lstrip("\n")
    if before and after:
        return before + "\n\n" + after
    if before:
        return before + "\n"
    return after


def load_global_rule_body(plugin_dir: Path, repo_dir: Path = REPO_DIR) -> str:
    for base in (plugin_dir, repo_dir):
        candidate = base / "rules" / "global_rule.md"
        if candidate.is_file():
            txt = candidate.read_text(encoding="utf-8").strip()
            if txt:
                return txt
    return FALLBACK_GLOBAL_RULE


# ---------------------------------------------------------------------------
# Multi-agent detection & adapter dispatch
# ---------------------------------------------------------------------------


def parse_agent_selection(raw_values: Sequence[str] | None) -> list[str]:
    if not raw_values:
        return ["auto"]
    aliases = {
        "gemini-cli": "gemini",
        "gpt": "codex",
        "openai": "codex",
        "claude-code": "claude",
        "agy": "antigravity",
    }
    tokens: list[str] = []
    for item in raw_values:
        for part in item.split(","):
            t = part.strip().lower()
            if not t:
                continue
            t = aliases.get(t, t)
            if t not in ("auto", "all", *ALL_AGENTS):
                raise ValueError(
                    f"Unknown --agent '{part}'. Expected one of: antigravity, claude, codex, gemini, all, auto."
                )
            if t not in tokens:
                tokens.append(t)
    return tokens or ["auto"]


def _builtin_detect_external_agents(
    home: Path,
    *,
    env: Mapping[str, str] | None = None,
    check_path: bool = False,
) -> list[str]:
    e = os.environ if env is None else env
    found: list[str] = []
    path_val = e.get("PATH") if check_path else None

    if (home / ".claude").exists() or (home / ".claude.json").exists() or (
        check_path and shutil.which("claude", path=path_val)
    ):
        found.append("claude")

    codex_home = Path(e["CODEX_HOME"]) if e.get("CODEX_HOME") else (home / ".codex")
    if codex_home.exists() or (check_path and shutil.which("codex", path=path_val)):
        found.append("codex")

    if (
        (home / ".gemini" / "settings.json").exists()
        or (home / ".gemini" / "extensions").exists()
        or (check_path and shutil.which("gemini", path=path_val))
    ):
        found.append("gemini")

    return found


def _load_adapters_package(plugin_dir: Path, repo_dir: Path = REPO_DIR) -> Any | None:
    for base in (plugin_dir, repo_dir):
        if (base / "adapters" / "__init__.py").is_file():
            base_str = str(base)
            if base_str not in sys.path:
                sys.path.insert(0, base_str)
            try:
                import adapters  # type: ignore

                return adapters
            except Exception:
                pass
    return None


def resolve_target_agents(
    requested: Sequence[str],
    *,
    home: Path,
    plugin_dir: Path,
    repo_dir: Path = REPO_DIR,
    env: Mapping[str, str] | None = None,
    custom_home: bool = False,
) -> list[str]:
    tokens = parse_agent_selection(requested)
    if "all" in tokens:
        return list(ALL_AGENTS)

    if "auto" not in tokens:
        return [a for a in ALL_AGENTS if a in tokens]

    selected: list[str] = ["antigravity"]
    for t in tokens:
        if t in ALL_AGENTS and t not in selected:
            selected.append(t)

    detected: list[str] = []
    adapters_pkg = _load_adapters_package(plugin_dir, repo_dir)
    if adapters_pkg is not None:
        fn = getattr(adapters_pkg, "detect_installed_agents", None)
        if callable(fn):
            try:
                which_fn = (lambda _cmd: None) if custom_home else shutil.which
                env_dict = dict(env) if env is not None else None
                for name in fn(home, env=env_dict, which_fn=which_fn):
                    n = str(name).strip().lower()
                    if n == "gemini-cli":
                        n = "gemini"
                    if n in KNOWN_EXTERNAL_AGENTS and n not in detected:
                        detected.append(n)
            except TypeError:
                for name in fn(home):
                    n = str(name).strip().lower()
                    if n in KNOWN_EXTERNAL_AGENTS and n not in detected:
                        detected.append(n)

    for name in _builtin_detect_external_agents(home, env=env, check_path=not custom_home):
        if name not in detected:
            detected.append(name)

    for name in KNOWN_EXTERNAL_AGENTS:
        if name in detected and name not in selected:
            selected.append(name)
    return selected


def find_adapter_script(agent: str, plugin_dir: Path, repo_dir: Path = REPO_DIR) -> Path | None:
    candidates = [agent]
    if agent == "gemini":
        candidates.append("gemini-cli")
    elif agent == "claude":
        candidates.append("claude-code")
    elif agent == "codex":
        candidates.append("gpt")

    for base in (plugin_dir, repo_dir):
        for folder in candidates:
            p = base / "adapters" / folder / "install_adapter.py"
            if p.is_file():
                return p
    return None


def run_external_adapter(
    agent: str,
    *,
    home: Path,
    plugin_dir: Path,
    repo_dir: Path = REPO_DIR,
    dry_run: bool = False,
    uninstall: bool = False,
) -> dict[str, Any]:
    script = find_adapter_script(agent, plugin_dir, repo_dir)
    if script is None:
        return {"agent": agent, "status": "skipped", "reason": "adapter_not_found"}

    effective_plugin_dir = plugin_dir if plugin_dir.exists() else repo_dir
    adapters_pkg = _load_adapters_package(effective_plugin_dir, repo_dir)
    if adapters_pkg is not None:
        helper_name = "uninstall_agent" if uninstall else "install_agent"
        helper = getattr(adapters_pkg, helper_name, None)
        if callable(helper):
            res = helper(agent, home, effective_plugin_dir, dry_run=dry_run)
            if isinstance(res, dict):
                return {"agent": agent, "status": "ok", **res}
            return {"agent": agent, "status": "ok", "result": res}

    base_str = str(script.parents[2])
    if base_str not in sys.path:
        sys.path.insert(0, base_str)
    spec = importlib.util.spec_from_file_location(f"_nblm_adapter_{agent}", script)
    if spec is None or spec.loader is None:
        return {"agent": agent, "status": "error", "reason": f"cannot_load:{script}"}
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    fn_name = "uninstall" if uninstall else "install"
    fn = getattr(mod, fn_name, None)
    if not callable(fn):
        return {"agent": agent, "status": "error", "reason": f"missing_{fn_name}"}

    res = fn(home=home, plugin_dir=effective_plugin_dir, dry_run=dry_run)
    if isinstance(res, dict):
        return {"agent": agent, "status": "ok", **res}
    return {"agent": agent, "status": "ok", "result": res}


# ---------------------------------------------------------------------------
# File sync, virtualenv, shims & account discovery
# ---------------------------------------------------------------------------


def _should_ignore_entry(name: str, *, include_git: bool) -> bool:
    if name == ".git":
        return not include_git
    if name in SYNC_IGNORE_NAMES:
        return True
    if name.startswith(".env.") or name.startswith("chrome-cdp"):
        return True
    if name.endswith((".pyc", ".pyo", ".pyd", ".log", ".pid")):
        return True
    low = name.lower()
    return any(sub in low for sub in SYNC_IGNORE_SUBSTRINGS)


def sync_repo_to_plugin_dir(
    repo_dir: Path,
    plugin_dir: Path,
    *,
    dry_run: bool = False,
    include_git: bool = True,
) -> str:
    try:
        if repo_dir.resolve() == plugin_dir.resolve():
            return "in_place"
    except Exception:
        pass

    if dry_run:
        return "would_sync"

    plugin_dir.mkdir(parents=True, exist_ok=True)

    for src in repo_dir.iterdir():
        if _should_ignore_entry(src.name, include_git=include_git):
            continue
        dst = plugin_dir / src.name
        if src.is_dir():
            if src.name == ".git" and dst.exists():
                continue
            shutil.copytree(
                src,
                dst,
                dirs_exist_ok=True,
                ignore=lambda _d, names: [
                    n for n in names if _should_ignore_entry(n, include_git=include_git)
                ],
            )
        elif src.is_file():
            shutil.copy2(src, dst)
    return "synced"


def ensure_executable_bits(plugin_dir: Path, *, platform_name: str | None = None, dry_run: bool = False) -> None:
    if detect_os(platform_name) == "windows" or dry_run or not plugin_dir.exists():
        return
    candidates: list[Path] = [
        plugin_dir / "install.py",
        plugin_dir / "install.sh",
        plugin_dir / "hooks" / "memory_hooks.py",
    ]
    for name in CLI_NAMES:
        candidates.append(plugin_dir / "bin" / name)
    for folder in ("bin", "scripts"):
        d = plugin_dir / folder
        if d.is_dir():
            candidates.extend(p for p in d.iterdir() if p.suffix in (".py", ".sh"))
    for p in candidates:
        if p.is_file():
            mode = p.stat().st_mode
            p.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def find_uv_binary(home: Path, *, env: Mapping[str, str] | None = None) -> str | None:
    e = os.environ if env is None else env
    found = shutil.which("uv", path=e.get("PATH"))
    if found:
        return found
    for extra in (
        home / ".local" / "bin" / "uv",
        home / ".local" / "bin" / "uv.exe",
        home / ".cargo" / "bin" / "uv",
        home / ".cargo" / "bin" / "uv.exe",
    ):
        if extra.is_file():
            return str(extra)
    return None


def setup_virtualenv(
    plugin_dir: Path,
    *,
    home: Path,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    vpy = venv_python_path(plugin_dir, platform_name)
    venv_dir = plugin_dir / ".venv"
    req_file = plugin_dir / "requirements.txt"
    uv_bin = find_uv_binary(home, env=env)
    tool = "uv" if uv_bin else "venv"

    if dry_run:
        return {"status": "would_setup", "tool": tool, "venv_python": str(vpy)}

    created = False
    if not vpy.is_file():
        created = True
        if uv_bin:
            subprocess.run([uv_bin, "venv", str(venv_dir), "--python", sys.executable], check=True)
        else:
            subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)

    if req_file.is_file():
        if uv_bin:
            subprocess.run([uv_bin, "pip", "install", "-p", str(vpy), "-r", str(req_file)], check=True)
        else:
            pip_chk = subprocess.run([str(vpy), "-m", "pip", "--version"], capture_output=True)
            if pip_chk.returncode != 0:
                subprocess.run([str(vpy), "-m", "ensurepip", "--upgrade"], check=True)
            subprocess.run([str(vpy), "-m", "pip", "install", "-r", str(req_file)], check=True)

    return {"status": "created" if created else "updated", "tool": tool, "venv_python": str(vpy)}


def _write_text_if_changed(path: Path, content: str, *, executable: bool = False) -> bool:
    if path.exists() and not path.is_symlink():
        try:
            if path.read_text(encoding="utf-8") == content:
                return False
        except Exception:
            pass
    elif path.is_symlink():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if executable and detect_os() != "windows":
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return True


def install_cli_shims(
    plugin_dir: Path,
    bin_dir: Path,
    *,
    platform_name: str | None = None,
    dry_run: bool = False,
) -> list[dict[str, str]]:
    kind = detect_os(platform_name)
    actions: list[dict[str, str]] = []
    if not dry_run:
        bin_dir.mkdir(parents=True, exist_ok=True)

    for name in CLI_NAMES:
        if kind == "windows":
            cmd_path = bin_dir / f"{name}.cmd"
            sh_path = bin_dir / name
            if dry_run:
                actions.append({"cli": name, "path": str(cmd_path), "action": "would_write_cmd"})
                continue
            changed_cmd = _write_text_if_changed(cmd_path, build_windows_cmd_shim(plugin_dir, name))
            _write_text_if_changed(sh_path, build_posix_wrapper_shim(plugin_dir, name), executable=True)
            actions.append(
                {"cli": name, "path": str(cmd_path), "action": "updated" if changed_cmd else "unchanged"}
            )
        else:
            target = plugin_dir / "bin" / name
            dest = bin_dir / name
            if dry_run:
                actions.append({"cli": name, "path": str(dest), "action": "would_symlink"})
                continue
            if dest.is_symlink():
                try:
                    if dest.resolve() == target.resolve() and os.readlink(dest) == str(target):
                        actions.append({"cli": name, "path": str(dest), "action": "unchanged"})
                        continue
                except OSError:
                    pass
                dest.unlink()
            elif dest.exists():
                dest.unlink()

            try:
                dest.symlink_to(target)
                actions.append({"cli": name, "path": str(dest), "action": "symlinked"})
            except OSError:
                _write_text_if_changed(dest, build_posix_wrapper_shim(plugin_dir, name), executable=True)
                actions.append({"cli": name, "path": str(dest), "action": "wrapped"})
    return actions


def uninstall_cli_shims(
    plugin_dir: Path,
    bin_dir: Path,
    *,
    platform_name: str | None = None,
    dry_run: bool = False,
) -> list[str]:
    removed: list[str] = []
    if not bin_dir.exists():
        return removed
    p_str = str(plugin_dir)
    for name in CLI_NAMES:
        for candidate in (bin_dir / name, bin_dir / f"{name}.cmd"):
            if not (candidate.exists() or candidate.is_symlink()):
                continue
            belongs = False
            if candidate.is_symlink():
                try:
                    belongs = str(os.readlink(candidate)).startswith(p_str)
                except OSError:
                    belongs = False
            else:
                try:
                    belongs = p_str in candidate.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    belongs = False
            if belongs:
                if not dry_run:
                    candidate.unlink(missing_ok=True)
                removed.append(str(candidate))
    return removed


def apply_global_rule(
    gemini_md: Path,
    plugin_dir: Path,
    *,
    repo_dir: Path = REPO_DIR,
    dry_run: bool = False,
    uninstall: bool = False,
) -> dict[str, str]:
    existing = gemini_md.read_text(encoding="utf-8") if gemini_md.is_file() else ""
    if uninstall:
        updated = remove_global_rule_text(existing)
    else:
        rule_body = load_global_rule_body(plugin_dir, repo_dir=repo_dir)
        updated = upsert_global_rule_text(existing, rule_body)

    changed = updated != existing
    if dry_run:
        return {"path": str(gemini_md), "status": "would_update" if changed else "unchanged"}
    if changed or not gemini_md.exists():
        gemini_md.parent.mkdir(parents=True, exist_ok=True)
        gemini_md.write_text(updated, encoding="utf-8")
    return {"path": str(gemini_md), "status": "updated" if changed else "unchanged"}


def run_account_step(
    plugin_dir: Path,
    account_arg: str,
    *,
    platform_name: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    accounts_script = plugin_dir / "bin" / "nblm_accounts.py"
    if not accounts_script.is_file():
        accounts_script = REPO_DIR / "bin" / "nblm_accounts.py"
    vpy = venv_python_path(plugin_dir, platform_name)
    py = str(vpy) if vpy.is_file() else sys.executable

    if account_arg == "__discover__":
        cmd = [py, str(accounts_script), "discover"]
        if dry_run:
            return {"mode": "discover", "status": "would_run", "command": cmd}
        proc = subprocess.run(cmd, capture_output=True, text=True)
        return {
            "mode": "discover",
            "returncode": proc.returncode,
            "output": (proc.stdout or proc.stderr).strip(),
            "hint": (
                "Choose an account with: nblm-account default <profile> (global) "
                "or nblm-account use <profile> --project (per workspace), "
                "or import a browser session with: nblm-account add --from-browser <id> --sync"
            ),
        }

    cmd = [py, str(accounts_script), "use", account_arg]
    if dry_run:
        return {"mode": "use", "target": account_arg, "status": "would_run", "command": cmd}
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return {
        "mode": "use",
        "target": account_arg,
        "returncode": proc.returncode,
        "output": (proc.stdout or proc.stderr).strip(),
    }


# ---------------------------------------------------------------------------
# Main installer entry point
# ---------------------------------------------------------------------------


def run_install(
    *,
    home: Path | None = None,
    plugin_dir: Path | None = None,
    bin_dir: Path | None = None,
    gemini_md: Path | None = None,
    agents: Sequence[str] | None = None,
    account: str | None = None,
    skip_venv: bool = False,
    no_global_rule: bool = False,
    uninstall: bool = False,
    dry_run: bool = False,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    repo_dir: Path = REPO_DIR,
) -> dict[str, Any]:
    os_kind = detect_os(platform_name)
    custom_home = home is not None
    resolved_home = resolve_home(home, env=env, platform_name=os_kind)
    target_plugin_dir = (plugin_dir or default_plugin_dir(resolved_home)).resolve()
    target_bin_dir = (bin_dir or default_bin_dir(resolved_home, env=env, platform_name=os_kind)).resolve()
    target_gemini_md = (gemini_md or default_gemini_md(resolved_home)).resolve()

    selected_agents = resolve_target_agents(
        agents or ["auto"],
        home=resolved_home,
        plugin_dir=target_plugin_dir,
        repo_dir=repo_dir,
        env=env,
        custom_home=custom_home,
    )

    report: dict[str, Any] = {
        "os": os_kind,
        "home": str(resolved_home),
        "plugin_dir": str(target_plugin_dir),
        "bin_dir": str(target_bin_dir),
        "agents": selected_agents,
        "dry_run": dry_run,
        "uninstall": uninstall,
    }

    if uninstall:
        report["removed_shims"] = uninstall_cli_shims(
            target_plugin_dir, target_bin_dir, platform_name=os_kind, dry_run=dry_run
        )
        if "antigravity" in selected_agents and not no_global_rule:
            report["global_rule"] = apply_global_rule(
                target_gemini_md,
                target_plugin_dir,
                repo_dir=repo_dir,
                dry_run=dry_run,
                uninstall=True,
            )
        adapter_results = []
        for ag in selected_agents:
            if ag == "antigravity":
                continue
            adapter_results.append(
                run_external_adapter(
                    ag,
                    home=resolved_home,
                    plugin_dir=target_plugin_dir,
                    repo_dir=repo_dir,
                    dry_run=dry_run,
                    uninstall=True,
                )
            )
        report["adapters"] = adapter_results
        return report

    # 1. Sync repo into target plugin_dir (skip copying .git into synthetic custom --home dirs)
    report["repo_sync"] = sync_repo_to_plugin_dir(
        repo_dir,
        target_plugin_dir,
        dry_run=dry_run,
        include_git=not custom_home,
    )
    ensure_executable_bits(target_plugin_dir, platform_name=os_kind, dry_run=dry_run)

    # 2. Virtualenv & dependencies
    if skip_venv:
        report["venv"] = {"status": "skipped", "venv_python": str(venv_python_path(target_plugin_dir, os_kind))}
    else:
        report["venv"] = setup_virtualenv(
            target_plugin_dir,
            home=resolved_home,
            platform_name=os_kind,
            env=env,
            dry_run=dry_run,
        )

    # 3. CLI launchers / shims + PATH check
    report["shims"] = install_cli_shims(
        target_plugin_dir,
        target_bin_dir,
        platform_name=os_kind,
        dry_run=dry_run,
    )
    on_path = is_dir_on_path(target_bin_dir, env=env, platform_name=os_kind)
    report["bin_on_path"] = on_path
    if not on_path:
        report["path_hint"] = format_path_hint(target_bin_dir, env=env, platform_name=os_kind)

    # 4. Antigravity global rule in ~/.gemini/GEMINI.md
    if "antigravity" in selected_agents and not no_global_rule:
        report["global_rule"] = apply_global_rule(
            target_gemini_md,
            target_plugin_dir,
            repo_dir=repo_dir,
            dry_run=dry_run,
            uninstall=False,
        )

    # 5. External AI agent adapters (Claude Code, Codex CLI, Gemini CLI)
    adapter_results = []
    for ag in selected_agents:
        if ag == "antigravity":
            continue
        adapter_results.append(
            run_external_adapter(
                ag,
                home=resolved_home,
                plugin_dir=target_plugin_dir,
                repo_dir=repo_dir,
                dry_run=dry_run,
                uninstall=False,
            )
        )
    report["adapters"] = adapter_results

    # 6. Optional --account discovery / binding step
    if account is not None:
        report["account"] = run_account_step(
            target_plugin_dir,
            account,
            platform_name=os_kind,
            dry_run=dry_run,
        )

    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="install.py",
        description="Cross-OS installer for cache_notebookLM (Antigravity, Claude Code, Codex CLI, Gemini CLI).",
    )
    p.add_argument(
        "--agent",
        action="append",
        dest="agents",
        metavar="AGENT",
        help="Target agent(s): auto (default), antigravity, claude, codex, gemini, all (comma-separated or repeatable).",
    )
    p.add_argument(
        "--account",
        nargs="?",
        const="__discover__",
        default=None,
        metavar="PROFILE_OR_EMAIL",
        help="Discover available Google accounts and show selection steps, or bind PROFILE_OR_EMAIL directly.",
    )
    p.add_argument("--home", type=Path, default=None, help="Override HOME / USERPROFILE directory (for testing).")
    p.add_argument("--plugin-dir", type=Path, default=None, help="Override target plugin installation directory.")
    p.add_argument("--bin-dir", type=Path, default=None, help="Override user CLI bin directory.")
    p.add_argument("--gemini-md", type=Path, default=None, help="Override ~/.gemini/GEMINI.md path.")
    p.add_argument(
        "--skip-venv",
        "--no-deps",
        action="store_true",
        dest="skip_venv",
        help="Skip virtualenv creation and pip install.",
    )
    p.add_argument("--no-global-rule", action="store_true", help="Do not modify ~/.gemini/GEMINI.md.")
    p.add_argument("--uninstall", action="store_true", help="Uninstall shims, global rule block, and agent adapters.")
    p.add_argument("--dry-run", action="store_true", help="Show planned changes without modifying files.")
    p.add_argument("--json", action="store_true", help="Emit JSON report.")
    return p


def _print_human_report(report: dict[str, Any]) -> None:
    prefix = "[install.py dry-run]" if report.get("dry_run") else "[install.py]"
    if report.get("uninstall"):
        print(f"{prefix} Uninstalled cache_notebookLM for agents: {', '.join(report['agents'])}")
        return

    print(f"{prefix} OS={report['os']} | plugin={report['plugin_dir']}")
    print(f"{prefix} Agents configured: {', '.join(report['agents'])}")
    if "venv" in report:
        print(f"{prefix} Virtualenv: {report['venv']['status']} ({report['venv']['venv_python']})")
    print(f"{prefix} CLI shims in {report['bin_dir']}: {', '.join(CLI_NAMES)}")
    if "global_rule" in report:
        gr = report["global_rule"]
        print(f"{prefix} Global rule: {gr['status']} ({gr['path']})")
    for ad in report.get("adapters", []):
        print(f"{prefix} Adapter [{ad.get('agent')}]: {ad.get('status')}")
    if report.get("path_hint"):
        print(f"\n[PATH notice] {report['path_hint']}")
    if "account" in report:
        acct = report["account"]
        if acct.get("output"):
            print(f"\n[Accounts]\n{acct['output']}")
        if acct.get("hint"):
            print(f"\n{acct['hint']}")
    else:
        print(
            f"\n{prefix} Next step: run 'nblm-account discover' (or 'python \"{Path(report['plugin_dir']) / 'scripts' / 'setup_account.py'}\"') "
            "to inspect and choose your Google account."
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = run_install(
            home=args.home,
            plugin_dir=args.plugin_dir,
            bin_dir=args.bin_dir,
            gemini_md=args.gemini_md,
            agents=args.agents,
            account=args.account,
            skip_venv=args.skip_venv,
            no_global_rule=args.no_global_rule,
            uninstall=args.uninstall,
            dry_run=args.dry_run,
        )
    except ValueError as exc:
        parser.error(str(exc))
        return 2

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _print_human_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
