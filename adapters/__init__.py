"""Cross-AI adapters for cache_notebookLM (Claude Code, OpenAI Codex CLI, Gemini CLI)."""
from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from .common import detect_installed_agents

ADAPTER_NAMES: tuple[str, ...] = ("claude", "codex", "gemini")


def get_adapter(agent: str):
    key = agent.strip().lower()
    if key == "gemini-cli":
        key = "gemini"
    if key == "gpt":
        key = "codex"
    if key not in ADAPTER_NAMES:
        raise ValueError(f"Unknown agent adapter '{agent}'. Supported: {', '.join(ADAPTER_NAMES)}")
    return importlib.import_module(f"adapters.{key}.install_adapter")


def install_agent(agent: str, home: Path, plugin_dir: Path, dry_run: bool = False) -> dict[str, Any]:
    mod = get_adapter(agent)
    return mod.install(Path(home), Path(plugin_dir), dry_run=dry_run)


def uninstall_agent(agent: str, home: Path, plugin_dir: Path, dry_run: bool = False) -> dict[str, Any]:
    mod = get_adapter(agent)
    return mod.uninstall(Path(home), Path(plugin_dir), dry_run=dry_run)


__all__ = [
    "ADAPTER_NAMES",
    "detect_installed_agents",
    "get_adapter",
    "install_agent",
    "uninstall_agent",
]
