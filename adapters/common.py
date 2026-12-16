"""Shared cross-OS utilities for AI agent adapters (Claude Code, Codex CLI, Gemini CLI).

Stdlib-only. Safe across Linux, macOS, and Windows.
Never overwrites unrelated user configuration; always uses marked blocks for
Markdown rules files and surgical JSON merges for hook/settings files.
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable

BEGIN_MARKER = "<!-- cache_notebookLM:begin -->"
END_MARKER = "<!-- cache_notebookLM:end -->"
MANAGED_COPY_MARKER = ".cache_notebooklm_managed"

# Matches legacy unmarked rule block written by older install.sh into ~/.gemini/GEMINI.md
LEGACY_GEMINI_RULE_RE = re.compile(
    r"(?ms)^(?:#+\s*)?3\.\s*\*\*NotebookLM Universal Cache[^\n]*\*\*.*?(?=\n(?:#+\s*|\d+\.\s+\*\*)|\Z)"
)

_MARKED_BLOCK_RE = re.compile(
    re.escape(BEGIN_MARKER) + r".*?" + re.escape(END_MARKER),
    re.DOTALL,
)


def is_windows_platform(platform_name: str | None = None) -> bool:
    if platform_name is not None:
        return platform_name.lower().startswith("win")
    return os.name == "nt"


def resolve_hook_python(plugin_dir: Path, *, platform_name: str | None = None) -> str:
    """Resolve the best Python executable for hook commands on the target OS."""
    win = is_windows_platform(platform_name)
    venv_py = (
        plugin_dir / ".venv" / "Scripts" / "python.exe"
        if win
        else plugin_dir / ".venv" / "bin" / "python"
    )
    if venv_py.is_file():
        return str(venv_py)
    return "python" if win else "python3"


def format_hook_command(python_exe: str, script_path: Path, action: str) -> str:
    """Build a shell-safe cross-OS command line for a hook handler."""
    py = f'"{python_exe}"' if (" " in python_exe or "/" in python_exe or "\\" in python_exe) else python_exe
    return f'{py} "{script_path}" {action}'


def read_global_rule(plugin_dir: Path) -> str:
    """Read canonical global rule markdown owned by docs (`rules/global_rule.md`)."""
    rule_path = plugin_dir / "rules" / "global_rule.md"
    if not rule_path.is_file():
        raise FileNotFoundError(f"Global rule source not found: {rule_path}")
    return rule_path.read_text(encoding="utf-8").strip()


def format_marked_block(content: str) -> str:
    body = content.strip()
    return f"{BEGIN_MARKER}\n{body}\n{END_MARKER}"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def upsert_marked_block(
    target: Path,
    content: str,
    *,
    dry_run: bool = False,
    legacy_pattern: re.Pattern[str] | None = None,
) -> dict[str, Any]:
    """Insert or update a marked block in a rules Markdown file without clobbering user text."""
    block = format_marked_block(content)
    if not target.exists():
        new_text = block + "\n"
        if not dry_run:
            _atomic_write_text(target, new_text)
        return {"path": str(target), "action": "created"}

    old_text = target.read_text(encoding="utf-8", errors="replace")
    if _MARKED_BLOCK_RE.search(old_text):
        new_text = _MARKED_BLOCK_RE.sub(lambda _: block, old_text, count=1)
    elif legacy_pattern is not None and legacy_pattern.search(old_text):
        new_text = legacy_pattern.sub(lambda _: block, old_text, count=1)
    else:
        sep = "\n\n" if old_text.strip() else ""
        new_text = old_text.rstrip() + sep + block + "\n"

    if not new_text.endswith("\n"):
        new_text += "\n"

    if new_text == old_text:
        return {"path": str(target), "action": "unchanged"}

    if not dry_run:
        _atomic_write_text(target, new_text)
    return {"path": str(target), "action": "updated"}


def remove_marked_block(target: Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Remove only the cache_notebookLM marked block from a Markdown rules file."""
    if not target.exists():
        return {"path": str(target), "action": "unchanged"}

    old_text = target.read_text(encoding="utf-8", errors="replace")
    if not _MARKED_BLOCK_RE.search(old_text):
        return {"path": str(target), "action": "unchanged"}

    stripped = _MARKED_BLOCK_RE.sub("", old_text)
    stripped = re.sub(r"\n{3,}", "\n\n", stripped).strip()

    if not stripped:
        if not dry_run:
            target.unlink(missing_ok=True)
        return {"path": str(target), "action": "removed_empty_file"}

    new_text = stripped + "\n"
    if not dry_run:
        _atomic_write_text(target, new_text)
    return {"path": str(target), "action": "removed_block"}


def _trees_equal(src: Path, dst: Path) -> bool:
    """Compare files in src against managed copy dst (ignoring MANAGED_COPY_MARKER)."""
    if not dst.is_dir():
        return False
    src_files = sorted(p.relative_to(src) for p in src.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    dst_files = sorted(
        p.relative_to(dst)
        for p in dst.rglob("*")
        if p.is_file() and p.name != MANAGED_COPY_MARKER and "__pycache__" not in p.parts
    )
    if src_files != dst_files:
        return False
    for rel in src_files:
        if (src / rel).read_bytes() != (dst / rel).read_bytes():
            return False
    return True


def install_skill(
    source_skill_dir: Path,
    target_skill_dir: Path,
    *,
    dry_run: bool = False,
    allow_symlink: bool = True,
) -> dict[str, Any]:
    """Expose `skills/notebooklm` via symlink (or managed copy fallback on Windows)."""
    src = source_skill_dir.resolve()
    if not (src / "SKILL.md").is_file():
        raise FileNotFoundError(f"Canonical skill not found: {src / 'SKILL.md'}")

    # Already a symlink pointing to the canonical skill dir?
    if target_skill_dir.is_symlink():
        try:
            if target_skill_dir.resolve() == src:
                return {"path": str(target_skill_dir), "action": "unchanged", "mode": "symlink"}
        except OSError:
            pass
        if not dry_run:
            target_skill_dir.unlink()
    elif target_skill_dir.exists():
        # Existing real directory: check if it is our managed copy
        marker = target_skill_dir / MANAGED_COPY_MARKER
        if marker.is_file():
            if _trees_equal(src, target_skill_dir):
                return {"path": str(target_skill_dir), "action": "unchanged", "mode": "copy"}
            if not dry_run:
                shutil.rmtree(target_skill_dir)
                shutil.copytree(src, target_skill_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                (target_skill_dir / MANAGED_COPY_MARKER).write_text(str(src) + "\n", encoding="utf-8")
            return {"path": str(target_skill_dir), "action": "updated", "mode": "copy"}
        # Unmanaged user directory with same name — do not clobber
        return {"path": str(target_skill_dir), "action": "skipped_existing_unmanaged", "mode": "existing"}

    if dry_run:
        return {
            "path": str(target_skill_dir),
            "action": "linked" if allow_symlink else "copied",
            "mode": "symlink" if allow_symlink else "copy",
        }

    target_skill_dir.parent.mkdir(parents=True, exist_ok=True)
    if allow_symlink:
        try:
            target_skill_dir.symlink_to(src, target_is_directory=True)
            return {"path": str(target_skill_dir), "action": "linked", "mode": "symlink"}
        except OSError:
            pass

    shutil.copytree(src, target_skill_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (target_skill_dir / MANAGED_COPY_MARKER).write_text(str(src) + "\n", encoding="utf-8")
    return {"path": str(target_skill_dir), "action": "copied", "mode": "copy"}


def uninstall_skill(
    target_skill_dir: Path,
    source_skill_dir: Path | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Remove only a symlink or managed copy created by install_skill."""
    if target_skill_dir.is_symlink():
        if source_skill_dir is not None:
            try:
                resolved = target_skill_dir.resolve()
                expected = source_skill_dir.resolve()
                is_ours = resolved == expected or resolved.name == "notebooklm"
            except OSError:
                is_ours = True  # broken symlink
        else:
            is_ours = True
        if not is_ours:
            return {"path": str(target_skill_dir), "action": "skipped_unmanaged"}
        if not dry_run:
            target_skill_dir.unlink()
        return {"path": str(target_skill_dir), "action": "removed", "mode": "symlink"}

    if target_skill_dir.is_dir():
        if (target_skill_dir / MANAGED_COPY_MARKER).is_file():
            if not dry_run:
                shutil.rmtree(target_skill_dir)
            return {"path": str(target_skill_dir), "action": "removed", "mode": "copy"}
        return {"path": str(target_skill_dir), "action": "skipped_unmanaged"}

    return {"path": str(target_skill_dir), "action": "unchanged"}


def _is_managed_hook_handler(entry: Any, marker_substr: str, name_prefix: str | None = None) -> bool:
    if not isinstance(entry, dict):
        return False
    cmd = str(entry.get("command") or "").replace("\\", "/")
    if marker_substr in cmd:
        return True
    if name_prefix:
        name = str(entry.get("name") or "")
        if name.startswith(name_prefix):
            return True
    return False


def _strip_managed_from_event_list(
    entries: list[Any],
    marker_substr: str,
    name_prefix: str | None = None,
) -> list[Any]:
    """Return a copy of an event handler list with cache_notebookLM handlers removed."""
    cleaned: list[Any] = []
    for item in entries:
        if isinstance(item, dict) and isinstance(item.get("hooks"), list):
            inner = item["hooks"]
            kept = [h for h in inner if not _is_managed_hook_handler(h, marker_substr, name_prefix)]
            if len(kept) != len(inner):
                if kept:
                    updated = dict(item)
                    updated["hooks"] = kept
                    cleaned.append(updated)
                # else drop matcher block that only held our managed hook
            else:
                cleaned.append(item)
        elif _is_managed_hook_handler(item, marker_substr, name_prefix):
            continue
        else:
            cleaned.append(item)
    return cleaned


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}, got {type(data).__name__}")
    return data


def merge_hooks_json(
    settings_path: Path,
    desired_hooks: dict[str, list[dict[str, Any]]],
    marker_substr: str,
    *,
    name_prefix: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Surgically merge cache_notebookLM hooks into a JSON settings/hooks file.

    Preserves all unrelated top-level keys, events, and user hook entries.
    Idempotent across repeated installs.
    """
    existed = settings_path.exists()
    old_data = _load_json_dict(settings_path)
    new_data = copy.deepcopy(old_data)

    hooks_obj = new_data.get("hooks")
    if hooks_obj is None:
        hooks_obj = {}
        new_data["hooks"] = hooks_obj
    elif not isinstance(hooks_obj, dict):
        raise ValueError(f"Expected 'hooks' to be a JSON object in {settings_path}")

    # Strip any previously installed entries across all events (handles event renames cleanly)
    for ev in list(hooks_obj.keys()):
        val = hooks_obj[ev]
        if isinstance(val, list):
            cleaned = _strip_managed_from_event_list(val, marker_substr, name_prefix)
            if cleaned:
                hooks_obj[ev] = cleaned
            elif ev not in desired_hooks:
                del hooks_obj[ev]
            else:
                hooks_obj[ev] = []

    # Append our desired blocks for each event
    for ev, blocks in desired_hooks.items():
        existing_list = hooks_obj.get(ev)
        if not isinstance(existing_list, list):
            existing_list = []
        existing_list.extend(copy.deepcopy(blocks))
        hooks_obj[ev] = existing_list

    if existed and new_data == old_data:
        return {"path": str(settings_path), "action": "unchanged"}

    if not dry_run:
        _atomic_write_text(settings_path, json.dumps(new_data, indent=2, ensure_ascii=False) + "\n")
    return {"path": str(settings_path), "action": "created" if not existed else "updated"}


def remove_hooks_json(
    settings_path: Path,
    marker_substr: str,
    *,
    name_prefix: str | None = None,
    remove_if_empty: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Remove only cache_notebookLM hook entries from a JSON settings/hooks file."""
    if not settings_path.exists():
        return {"path": str(settings_path), "action": "unchanged"}

    old_data = _load_json_dict(settings_path)
    hooks_obj = old_data.get("hooks")
    if not isinstance(hooks_obj, dict):
        return {"path": str(settings_path), "action": "unchanged"}

    new_data = copy.deepcopy(old_data)
    new_hooks = new_data["hooks"]
    for ev in list(new_hooks.keys()):
        val = new_hooks[ev]
        if isinstance(val, list):
            cleaned = _strip_managed_from_event_list(val, marker_substr, name_prefix)
            if cleaned:
                new_hooks[ev] = cleaned
            else:
                del new_hooks[ev]

    if not new_hooks:
        del new_data["hooks"]

    if new_data == old_data:
        return {"path": str(settings_path), "action": "unchanged"}

    if remove_if_empty and not new_data:
        if not dry_run:
            settings_path.unlink(missing_ok=True)
        return {"path": str(settings_path), "action": "removed_empty_file"}

    if not dry_run:
        _atomic_write_text(settings_path, json.dumps(new_data, indent=2, ensure_ascii=False) + "\n")
    return {"path": str(settings_path), "action": "updated"}


def detect_installed_agents(
    home: Path | None = None,
    *,
    env: dict[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> list[str]:
    """Detect which third-party AI CLI agents appear installed on this machine.

    Returns a subset of ["claude", "codex", "gemini"] in deterministic order.
    Antigravity is handled separately by install.py.
    Note: Gemini CLI detection intentionally avoids matching bare `~/.gemini/`
    because Antigravity also creates `~/.gemini/antigravity/` and `~/.gemini/config/`.
    """
    home_dir = Path(home).expanduser() if home is not None else Path.home()
    env_map = os.environ if env is None else env
    found: list[str] = []

    # Claude Code
    if (home_dir / ".claude").is_dir() or which_fn("claude") is not None:
        found.append("claude")

    # OpenAI Codex CLI
    codex_env = env_map.get("CODEX_HOME")
    codex_dir = Path(codex_env).expanduser() if (codex_env and home is None) else (home_dir / ".codex")
    if codex_dir.is_dir() or which_fn("codex") is not None:
        found.append("codex")

    # Gemini CLI (distinct from Antigravity's ~/.gemini/config + ~/.gemini/antigravity)
    gemini_dir = home_dir / ".gemini"
    has_gemini_cli = (
        which_fn("gemini") is not None
        or (gemini_dir / "settings.json").is_file()
        or (gemini_dir / "extensions").is_dir()
        or (gemini_dir / "skills").is_dir()
    )
    if has_gemini_cli:
        found.append("gemini")

    return found
