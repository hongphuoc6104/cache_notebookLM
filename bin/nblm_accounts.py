#!/usr/bin/env python3
"""Multi-account discovery, profile resolution, and auth management for cache_notebookLM.

Stdlib-only module + CLI (`python bin/nblm_accounts.py ...`).

Responsibilities:
  * Cross-OS browser profile discovery (Chrome, Edge, Brave, Chromium on Linux,
    macOS, and Windows) alongside existing notebooklm-py profiles.
  * Deterministic profile resolution:
      env NBLM_PROFILE -> nearest .notebooklm.json ("account": {"profile": ...})
      -> ~/.notebooklm/accounts.json default -> "default"
  * Privacy-preserving storage: emails live ONLY in ~/.notebooklm/accounts.json;
    project .notebooklm.json stores ONLY the profile name.
  * Non-interactive selection protocol: when a choice is required and stdin is
    not a TTY, prints {"needs_selection": true, "candidates": [...]} and exits
    with code 3 so an AI agent asks the user instead of guessing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

EXIT_NEEDS_SELECTION = 3
SUPPORTED_BROWSERS = ("chrome", "edge", "brave", "chromium")
DEFAULT_CDP_PORT = 9333
CDP_PORT_RANGE_START = 9334
CDP_PORT_RANGE_SIZE = 160
PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PLUGIN_DIR = Path(__file__).resolve().parent.parent


# ------------------------------------------------------- OS & path helpers ---
def normalize_platform(platform_name: str | None = None) -> str:
    """Normalize sys.platform / OS string to 'linux', 'darwin', or 'windows'."""
    p = (platform_name if platform_name is not None else sys.platform).lower()
    if p.startswith(("win", "cygwin", "msys")) or p == "nt":
        return "windows"
    if p == "darwin" or p.startswith("mac"):
        return "darwin"
    return "linux"


def _resolve_user_home(
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> Path:
    if home is not None:
        return Path(home)
    if env is not None:
        plat = normalize_platform(platform_name)
        if plat == "windows":
            raw = env.get("USERPROFILE") or env.get("HOME")
            if raw:
                return Path(raw)
        else:
            raw = env.get("HOME")
            if raw:
                return Path(raw)
    return Path.home()


def notebooklm_home(env: Mapping[str, str] | None = None) -> Path:
    """Return NotebookLM home directory (NOTEBOOKLM_HOME env or ~/.notebooklm)."""
    e = os.environ if env is None else env
    override = (e.get("NOTEBOOKLM_HOME") or "").strip()
    if override:
        return Path(override).expanduser()
    if env is not None:
        raw_home = e.get("HOME") or e.get("USERPROFILE")
        if raw_home:
            return Path(raw_home) / ".notebooklm"
    return Path.home() / ".notebooklm"


def accounts_file(env: Mapping[str, str] | None = None) -> Path:
    return notebooklm_home(env) / "accounts.json"


def legacy_cdp_config_file(env: Mapping[str, str] | None = None) -> Path:
    return notebooklm_home(env) / "cdp_config.json"


def profiles_dir(env: Mapping[str, str] | None = None) -> Path:
    return notebooklm_home(env) / "profiles"


def storage_state_path(profile: str, env: Mapping[str, str] | None = None) -> Path:
    return profiles_dir(env) / profile / "storage_state.json"


def venv_python(
    plugin_dir: Path | None = None,
    platform_name: str | None = None,
) -> Path:
    """Return plugin .venv Python path for the target OS, falling back to sys.executable."""
    root = plugin_dir or PLUGIN_DIR
    plat = normalize_platform(platform_name)
    cand = root / ".venv" / ("Scripts/python.exe" if plat == "windows" else "bin/python")
    if cand.exists():
        return cand
    return Path(sys.executable)


def browser_user_data_dirs(
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> dict[str, list[Path]]:
    """Return candidate browser user-data-dir paths per browser for Linux/macOS/Windows."""
    plat = normalize_platform(platform_name)
    e = os.environ if env is None else env
    h = _resolve_user_home(plat, env, home)

    if plat == "darwin":
        app_support = h / "Library" / "Application Support"
        return {
            "chrome": [
                app_support / "Google" / "Chrome",
                app_support / "Google" / "Chrome Beta",
                app_support / "Google" / "Chrome Canary",
            ],
            "edge": [
                app_support / "Microsoft Edge",
                app_support / "Microsoft Edge Beta",
                app_support / "Microsoft Edge Dev",
            ],
            "brave": [
                app_support / "BraveSoftware" / "Brave-Browser",
                app_support / "BraveSoftware" / "Brave-Browser-Beta",
            ],
            "chromium": [
                app_support / "Chromium",
            ],
        }

    if plat == "windows":
        local_raw = (e.get("LOCALAPPDATA") or "").strip()
        local_appdata = Path(local_raw) if local_raw else (h / "AppData" / "Local")
        return {
            "chrome": [
                local_appdata / "Google" / "Chrome" / "User Data",
                local_appdata / "Google" / "Chrome Beta" / "User Data",
                local_appdata / "Google" / "Chrome SxS" / "User Data",
            ],
            "edge": [
                local_appdata / "Microsoft" / "Edge" / "User Data",
                local_appdata / "Microsoft" / "Edge Beta" / "User Data",
            ],
            "brave": [
                local_appdata / "BraveSoftware" / "Brave-Browser" / "User Data",
                local_appdata / "BraveSoftware" / "Brave-Browser-Beta" / "User Data",
            ],
            "chromium": [
                local_appdata / "Chromium" / "User Data",
            ],
        }

    # Linux / other POSIX
    xdg_raw = (e.get("XDG_CONFIG_HOME") or "").strip()
    xdg = Path(xdg_raw) if xdg_raw else (h / ".config")
    return {
        "chrome": [
            xdg / "google-chrome",
            xdg / "google-chrome-beta",
            xdg / "google-chrome-unstable",
            h / ".var" / "app" / "com.google.Chrome" / "config" / "google-chrome",
        ],
        "edge": [
            xdg / "microsoft-edge",
            xdg / "microsoft-edge-beta",
            xdg / "microsoft-edge-dev",
            h / ".var" / "app" / "com.microsoft.Edge" / "config" / "microsoft-edge",
        ],
        "brave": [
            xdg / "BraveSoftware" / "Brave-Browser",
            xdg / "BraveSoftware" / "Brave-Browser-Beta",
            h / ".var" / "app" / "com.brave.Browser" / "config" / "BraveSoftware" / "Brave-Browser",
        ],
        "chromium": [
            xdg / "chromium",
            h / "snap" / "chromium" / "common" / "chromium",
            h / ".var" / "app" / "org.chromium.Chromium" / "config" / "chromium",
        ],
    }


def browser_binary_candidates(
    browser: str = "chrome",
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> tuple[list[str], list[str]]:
    """Return (PATH_command_names, absolute_path_candidates) for a browser on target OS."""
    plat = normalize_platform(platform_name)
    e = os.environ if env is None else env
    h = _resolve_user_home(plat, env, home)
    b = browser.lower()

    if plat == "darwin":
        app_map = {
            "chrome": [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                str(h / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta",
            ],
            "edge": [
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                str(h / "Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            ],
            "brave": [
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                str(h / "Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
            ],
            "chromium": [
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
                str(h / "Applications/Chromium.app/Contents/MacOS/Chromium"),
            ],
        }
        return ([], app_map.get(b, app_map["chrome"]))

    if plat == "windows":
        pf = Path(e.get("PROGRAMFILES") or r"C:\Program Files")
        pf86 = Path(e.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)")
        local_raw = (e.get("LOCALAPPDATA") or "").strip()
        local = Path(local_raw) if local_raw else (h / "AppData" / "Local")
        win_map = {
            "chrome": (
                ["chrome.exe", "chrome"],
                [
                    str(pf / "Google" / "Chrome" / "Application" / "chrome.exe"),
                    str(pf86 / "Google" / "Chrome" / "Application" / "chrome.exe"),
                    str(local / "Google" / "Chrome" / "Application" / "chrome.exe"),
                ],
            ),
            "edge": (
                ["msedge.exe", "msedge"],
                [
                    str(pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                    str(pf / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                    str(local / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                ],
            ),
            "brave": (
                ["brave.exe", "brave"],
                [
                    str(pf / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"),
                    str(pf86 / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"),
                    str(local / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"),
                ],
            ),
            "chromium": (
                ["chromium.exe", "chromium"],
                [
                    str(local / "Chromium" / "Application" / "chrome.exe"),
                    str(pf / "Chromium" / "Application" / "chrome.exe"),
                ],
            ),
        }
        return win_map.get(b, win_map["chrome"])

    # Linux
    linux_map = {
        "chrome": (
            ["google-chrome", "google-chrome-stable", "google-chrome-beta"],
            ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable"],
        ),
        "edge": (
            ["microsoft-edge", "microsoft-edge-stable", "microsoft-edge-beta"],
            ["/usr/bin/microsoft-edge", "/usr/bin/microsoft-edge-stable"],
        ),
        "brave": (
            ["brave-browser", "brave-browser-stable", "brave"],
            ["/usr/bin/brave-browser", "/snap/bin/brave"],
        ),
        "chromium": (
            ["chromium", "chromium-browser"],
            ["/usr/bin/chromium", "/usr/bin/chromium-browser", "/snap/bin/chromium"],
        ),
    }
    return linux_map.get(b, linux_map["chrome"])


def find_browser_binary(
    browser: str = "chrome",
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
    fallback_any: bool = True,
    which_fn: Callable[[str], str | None] | None = None,
    exists_fn: Callable[[str], bool] | None = None,
) -> str | None:
    """Detect an installed Chromium-family browser binary on Linux, macOS, or Windows."""
    which = which_fn or shutil.which
    exists = exists_fn or (lambda p: Path(p).is_file())
    order = [browser.lower()]
    if fallback_any:
        for b in SUPPORTED_BROWSERS:
            if b not in order:
                order.append(b)

    for b in order:
        cmds, paths = browser_binary_candidates(b, platform_name=platform_name, env=env, home=home)
        for cmd in cmds:
            found = which(cmd)
            if found:
                return found
        for p in paths:
            if exists(p):
                return p
    return None


def infer_browser_from_dir(user_data_dir: str | Path) -> str:
    low = str(user_data_dir).lower()
    if "edge" in low:
        return "edge"
    if "brave" in low:
        return "brave"
    if "chromium" in low:
        return "chromium"
    return "chrome"


# --------------------------------------------------------- storage helpers ---
def _safe_read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def _write_json_private(path: Path, data: Any, private: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if private and os.name != "nt":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    tmp.replace(path)
    if private and os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def load_accounts_registry(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    raw = _safe_read_json(accounts_file(env))
    if not isinstance(raw, dict):
        return {"version": 1, "default": "", "profiles": {}}
    profiles = raw.get("profiles")
    if not isinstance(profiles, dict):
        profiles = {}
    default_val = raw.get("default") or raw.get("default_profile") or ""
    return {
        "version": int(raw.get("version") or 1),
        "default": str(default_val).strip(),
        "profiles": {str(k): dict(v) for k, v in profiles.items() if isinstance(v, dict)},
    }


def save_accounts_registry(reg: dict[str, Any], env: Mapping[str, str] | None = None) -> Path:
    out = {
        "version": int(reg.get("version") or 1),
        "default": str(reg.get("default") or "").strip(),
        "profiles": reg.get("profiles") if isinstance(reg.get("profiles"), dict) else {},
    }
    p = accounts_file(env)
    _write_json_private(p, out, private=True)
    return p


def load_legacy_cdp_config(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    raw = _safe_read_json(legacy_cdp_config_file(env))
    return raw if isinstance(raw, dict) else {}


def is_profile_authenticated(profile: str, env: Mapping[str, str] | None = None) -> bool:
    """Check storage_state.json for a valid SID cookie without ever exposing cookie values."""
    data = _safe_read_json(storage_state_path(profile, env))
    if not isinstance(data, dict):
        return False
    cookies = data.get("cookies")
    if not isinstance(cookies, list):
        return False
    for ck in cookies:
        if not isinstance(ck, dict):
            continue
        if ck.get("name") == "SID" and ck.get("value"):
            domain = str(ck.get("domain") or "").lstrip(".").lower()
            if not domain or domain == "google.com" or domain.endswith(".google.com") or "google." in domain:
                return True
    return False


def mask_email(email: str | None) -> str:
    """Mask an email for compact/safe status lines (e.g. al***@example.com)."""
    e = (email or "").strip()
    if "@" not in e:
        return e
    local, domain = e.split("@", 1)
    if len(local) <= 2:
        prefix = local[:1] + "***"
    else:
        prefix = local[:2] + "***"
    return f"{prefix}@{domain}"


def sanitize_profile_name(raw: str, existing: set[str] | None = None) -> str:
    """Derive a safe, unique nblm profile name from an email or label."""
    s = raw.strip().lower()
    if "@" in s:
        s = s.split("@", 1)[0]
    s = re.sub(r"[^a-z0-9._-]+", "-", s).strip("-._")
    if not s or not s[0].isalnum():
        s = "account"
    s = s[:32]
    if existing is None or s not in existing:
        return s
    i = 2
    while f"{s}-{i}" in existing:
        i += 1
    return f"{s}-{i}"


def validate_profile_name(profile: str) -> str:
    name = (profile or "").strip()
    if not PROFILE_NAME_RE.match(name) or name in (".", ".."):
        raise ValueError(
            f"Invalid profile name {profile!r}: use 1-64 chars from [A-Za-z0-9._-], starting with alphanumeric."
        )
    return name


# ------------------------------------------------ project & resolution API ---
def find_project_root(cwd: Path | str | None = None) -> Path | None:
    """Walk upward from cwd to locate the nearest directory containing .notebooklm.json."""
    start = Path(cwd) if cwd is not None else Path.cwd()
    try:
        if start.is_file():
            start = start.parent
    except OSError:
        pass
    for d in (start, *start.parents):
        try:
            if (d / ".notebooklm.json").is_file():
                return d
        except OSError:
            continue
    return None


def read_project_profile(root: Path | str) -> str | None:
    cfg_path = Path(root)
    if cfg_path.name != ".notebooklm.json":
        cfg_path = cfg_path / ".notebooklm.json"
    data = _safe_read_json(cfg_path)
    if not isinstance(data, dict):
        return None
    acct = data.get("account")
    if isinstance(acct, dict):
        prof = acct.get("profile")
        if isinstance(prof, str) and prof.strip():
            return prof.strip()
    return None


def resolve_profile_info(
    cwd: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve active profile plus provenance metadata."""
    e = os.environ if env is None else env
    reg = load_accounts_registry(e)
    reg_default = reg.get("default") or ""
    proj_root = find_project_root(cwd)
    proj_profile = read_project_profile(proj_root) if proj_root is not None else None

    env_prof = (e.get("NBLM_PROFILE") or "").strip()
    if env_prof:
        return {
            "profile": env_prof,
            "source": "env:NBLM_PROFILE",
            "project_root": str(proj_root) if proj_root else None,
            "project_profile": proj_profile,
            "default_profile": reg_default or "default",
        }
    if proj_profile:
        return {
            "profile": proj_profile,
            "source": "project:.notebooklm.json",
            "project_root": str(proj_root),
            "project_profile": proj_profile,
            "default_profile": reg_default or "default",
        }
    if reg_default:
        return {
            "profile": reg_default,
            "source": "accounts.json:default",
            "project_root": str(proj_root) if proj_root else None,
            "project_profile": proj_profile,
            "default_profile": reg_default,
        }
    return {
        "profile": "default",
        "source": "fallback:default",
        "project_root": str(proj_root) if proj_root else None,
        "project_profile": proj_profile,
        "default_profile": "default",
    }


def resolve_profile(
    cwd: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve active NotebookLM profile name.

    Precedence:
      1. env NBLM_PROFILE
      2. nearest project .notebooklm.json -> account.profile
      3. ~/.notebooklm/accounts.json -> default
      4. "default"
    """
    return resolve_profile_info(cwd, env=env)["profile"]


def bind_project(root: Path | str, profile: str) -> Path:
    """Bind a project's .notebooklm.json to a profile name (never writes emails)."""
    prof = validate_profile_name(profile)
    p = Path(root)
    cfg_path = p if p.name == ".notebooklm.json" else (p / ".notebooklm.json")
    existing = _safe_read_json(cfg_path)
    data = dict(existing) if isinstance(existing, dict) else {}
    data["account"] = {"profile": prof}
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return cfg_path


def set_default(profile: str, *, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Set the global default profile in ~/.notebooklm/accounts.json."""
    prof = validate_profile_name(profile)
    reg = load_accounts_registry(env)
    reg["default"] = prof
    reg["profiles"].setdefault(prof, {})
    save_accounts_registry(reg, env)
    return reg


# --------------------------------------------------------------- discovery ---
def _read_browser_profiles_in_dir(browser: str, user_data_dir: Path) -> list[dict[str, Any]]:
    """Read signed-in Google accounts from a Chromium-family user-data-dir (Local State + Preferences)."""
    ls_path = user_data_dir / "Local State"
    if not ls_path.is_file():
        return []
    ls = _safe_read_json(ls_path)
    if not isinstance(ls, dict):
        return []
    info_cache = (ls.get("profile") or {}).get("info_cache")
    if not isinstance(info_cache, dict):
        return []

    found: list[dict[str, Any]] = []
    # Keep Default first, then sorted profile directory names for deterministic output.
    keys = sorted(info_cache.keys(), key=lambda k: (0 if k == "Default" else 1, k.lower()))
    for prof_dir in keys:
        meta = info_cache.get(prof_dir)
        if not isinstance(meta, dict):
            continue
        email = str(meta.get("user_name") or "").strip()
        if not email:
            # Fallback: check <Profile>/Preferences -> account_info for web-only Google sign-in.
            prefs = _safe_read_json(user_data_dir / prof_dir / "Preferences")
            if isinstance(prefs, dict):
                acct_info = prefs.get("account_info")
                if isinstance(acct_info, list):
                    for item in acct_info:
                        if isinstance(item, dict) and item.get("email"):
                            email = str(item["email"]).strip()
                            break
        if not email:
            continue
        found.append({
            "browser": browser,
            "user_data_dir": str(user_data_dir),
            "browser_profile": prof_dir,
            "email": email,
            "display_name": str(meta.get("name") or "").strip(),
        })
    return found


def _discover_browser_entries(
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> list[dict[str, Any]]:
    dirs_by_browser = browser_user_data_dirs(platform_name=platform_name, env=env, home=home)
    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for browser in SUPPORTED_BROWSERS:
        seen_real_dirs: set[str] = set()
        dir_index = 0
        for udir in dirs_by_browser.get(browser, []):
            try:
                if not udir.is_dir():
                    continue
                real_key = str(udir.resolve())
            except OSError:
                continue
            if real_key in seen_real_dirs:
                continue
            seen_real_dirs.add(real_key)
            rows = _read_browser_profiles_in_dir(browser, udir)
            if not rows:
                continue
            for r in rows:
                base_id = f"{browser}:{r['browser_profile']}"
                cand_id = base_id if (dir_index == 0 and base_id not in seen_ids) else f"{browser}[{dir_index}]:{r['browser_profile']}"
                while cand_id in seen_ids:
                    cand_id = f"{cand_id}_dup"
                seen_ids.add(cand_id)
                r["id"] = cand_id
                entries.append(r)
            dir_index += 1
    return entries


def _existing_nblm_profile_names(env: Mapping[str, str] | None = None) -> list[str]:
    names: set[str] = set()
    pdir = profiles_dir(env)
    if pdir.is_dir():
        for child in pdir.iterdir():
            if child.is_dir() and not child.name.startswith("."):
                names.add(child.name)
    reg = load_accounts_registry(env)
    for k in reg.get("profiles", {}):
        names.add(k)
    return sorted(names, key=lambda n: (0 if n == "default" else 1, n.lower()))


def _nblm_profile_meta(
    name: str,
    reg: dict[str, Any],
    legacy_cdp: dict[str, Any],
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    meta = dict((reg.get("profiles") or {}).get(name) or {})
    legacy_prof = str(legacy_cdp.get("nblm_profile") or "default").strip()
    if legacy_cdp and legacy_prof == name:
        if not meta.get("email") and legacy_cdp.get("account"):
            meta["email"] = str(legacy_cdp["account"]).strip()
        if not meta.get("browser_profile") and legacy_cdp.get("source_profile"):
            meta["browser_profile"] = str(legacy_cdp["source_profile"]).strip()
        if not meta.get("source_user_data_dir") and legacy_cdp.get("source_user_data_dir"):
            meta["source_user_data_dir"] = str(legacy_cdp["source_user_data_dir"])
        if not meta.get("browser") and meta.get("source_user_data_dir"):
            meta["browser"] = infer_browser_from_dir(meta["source_user_data_dir"])
    if not meta.get("email"):
        ctx = _safe_read_json(profiles_dir(env) / name / "context.json")
        if isinstance(ctx, dict):
            ctx_email = ctx.get("account") or ctx.get("email") or ""
            if isinstance(ctx_email, str) and ctx_email.strip():
                meta["email"] = ctx_email.strip()
    return meta


_SOURCE_RANK = {
    "nblm-profile": 0,
    "chrome": 1,
    "edge": 2,
    "brave": 3,
    "chromium": 4,
}


def _candidate_sort_key(item: Mapping[str, Any]) -> tuple:
    is_nblm = item.get("source") == "nblm-profile"
    is_auth = bool(item.get("authenticated"))
    prof = str(item.get("nblm_profile") or "")
    email = str(item.get("email") or "").lower()
    bprof = str(item.get("browser_profile") or "").lower()
    if is_nblm and is_auth:
        return (0, 0 if prof == "default" else 1, prof.lower(), email, bprof)
    if is_nblm:
        return (1, 0 if prof == "default" else 1, prof.lower(), email, bprof)
    return (2, 0, email, _SOURCE_RANK.get(str(item.get("source")), 9), bprof)


def format_candidate_label(item: Mapping[str, Any]) -> str:
    """Build a short, human-readable label suitable for selection prompts."""
    prof = item.get("nblm_profile")
    email = str(item.get("email") or "").strip()
    src = str(item.get("source") or "")
    sources = list(item.get("sources") or ([src] if src else []))
    bprof = item.get("browser_profile")
    if src == "nblm-profile" or prof:
        status = "ready" if item.get("authenticated") else "needs login"
        extra_browsers = [s for s in sources if s != "nblm-profile"]
        via = f", via {'+'.join(extra_browsers)}" if extra_browsers else ""
        if email:
            return f"{prof} ({email}) [{status}{via}]"
        return f"{prof} [{status}{via}]"
    src_str = "+".join(sources) if sources else src
    if bprof:
        return f"{email} ({src_str}:{bprof})"
    return f"{email} ({src_str})"


def discover(
    include_browsers: bool = True,
    *,
    dedupe: bool = True,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Discover existing nblm profiles and (optionally) browser Google accounts.

    When `dedupe=True` (default), merges entries sharing the same email into one
    row per account (combining `sources`), sorts authenticated nblm profiles
    first, skips browser profiles without an email, and attaches a short `label`.
    Pass `dedupe=False` (CLI `--all`) for the raw un-deduped list.

    Never reads or emits cookie values or tokens.
    """
    reg = load_accounts_registry(env)
    legacy_cdp = load_legacy_cdp_config(env)
    raw: list[dict[str, Any]] = []

    email_to_profile: dict[str, str] = {}
    browser_key_to_profile: dict[tuple[str, str], str] = {}

    for name in _existing_nblm_profile_names(env):
        meta = _nblm_profile_meta(name, reg, legacy_cdp, env)
        email = str(meta.get("email") or "").strip()
        bprof = str(meta.get("browser_profile") or "").strip() or None
        browser_name = str(meta.get("browser") or "").strip().lower()
        auth = is_profile_authenticated(name, env)

        if email and email.lower() not in email_to_profile:
            email_to_profile[email.lower()] = name
        if bprof:
            if browser_name:
                browser_key_to_profile[(browser_name, bprof)] = name
            else:
                browser_key_to_profile[("", bprof)] = name

        raw.append({
            "id": f"nblm:{name}",
            "source": "nblm-profile",
            "sources": ["nblm-profile"],
            "browser_profile": bprof,
            "email": email,
            "nblm_profile": name,
            "authenticated": auth,
        })

    if include_browsers:
        for entry in _discover_browser_entries(platform_name=platform_name, env=env, home=home):
            email = str(entry.get("email") or "").strip()
            if not email:
                continue
            b = entry["browser"]
            bp = entry["browser_profile"]
            linked = (
                browser_key_to_profile.get((b, bp))
                or browser_key_to_profile.get(("", bp))
                or email_to_profile.get(email.lower())
            )
            raw.append({
                "id": entry["id"],
                "source": b,
                "sources": [b],
                "browser_profile": bp,
                "email": email,
                "nblm_profile": linked,
                "authenticated": False,
            })

    raw.sort(key=_candidate_sort_key)

    if not dedupe:
        for item in raw:
            item["label"] = format_candidate_label(item)
        return raw

    merged: list[dict[str, Any]] = []
    by_email: dict[str, dict[str, Any]] = {}
    for item in raw:
        email_key = item["email"].strip().lower()
        if not email_key:
            row = dict(item)
            row["sources"] = list(item["sources"])
            merged.append(row)
            continue
        if email_key not in by_email:
            row = dict(item)
            row["sources"] = list(item["sources"])
            by_email[email_key] = row
            merged.append(row)
        else:
            primary = by_email[email_key]
            for s in item["sources"]:
                if s not in primary["sources"]:
                    primary["sources"].append(s)
            if not primary.get("browser_profile") and item.get("browser_profile"):
                primary["browser_profile"] = item["browser_profile"]
            if not primary.get("nblm_profile") and item.get("nblm_profile"):
                primary["nblm_profile"] = item["nblm_profile"]
            if item.get("authenticated"):
                primary["authenticated"] = True

    merged.sort(key=_candidate_sort_key)
    for row in merged:
        row["label"] = format_candidate_label(row)
    return merged


# ----------------------------------------------------------- CDP settings ---
def _allocate_cdp_port(profile: str, used_ports: set[int]) -> int:
    if profile == "default" and DEFAULT_CDP_PORT not in used_ports:
        return DEFAULT_CDP_PORT
    digest = int(hashlib.sha256(profile.encode("utf-8")).hexdigest()[:8], 16)
    offset = digest % CDP_PORT_RANGE_SIZE
    for i in range(CDP_PORT_RANGE_SIZE):
        cand = CDP_PORT_RANGE_START + ((offset + i) % CDP_PORT_RANGE_SIZE)
        if cand not in used_ports:
            return cand
    port = CDP_PORT_RANGE_START + CDP_PORT_RANGE_SIZE
    while port in used_ports:
        port += 1
    return port


def _default_source_browser_dir(
    browser: str = "chrome",
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> tuple[str, Path]:
    dirs = browser_user_data_dirs(platform_name=platform_name, env=env, home=home)
    order = [browser] + [b for b in SUPPORTED_BROWSERS if b != browser]
    for b in order:
        for d in dirs.get(b, []):
            if (d / "Local State").is_file():
                return b, d
    fallback_list = dirs.get(browser) or dirs["chrome"]
    return browser, fallback_list[0]


def cdp_settings(
    profile: str = "default",
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> dict[str, Any]:
    """Return per-profile CDP configuration (user_data_dir, port, chrome, source browser).

    Backward-compatible with ~/.notebooklm/cdp_config.json for the profile it
    references (typically "default"), while isolating every other profile to its
    own user_data_dir, port, pid_file, log_file, and storage_state.json.
    """
    plat = normalize_platform(platform_name)
    prof = validate_profile_name(profile or "default")
    nblm_home = notebooklm_home(env)
    reg = load_accounts_registry(env)
    legacy = load_legacy_cdp_config(env)
    prof_meta = dict((reg.get("profiles") or {}).get(prof) or {})

    legacy_prof = str(legacy.get("nblm_profile") or "default").strip()
    use_legacy = bool(legacy) and (legacy_prof == prof)

    # Collect ports already reserved by other profiles to avoid collisions.
    used_ports: set[int] = set()
    if legacy and legacy_prof != prof and isinstance(legacy.get("port"), int):
        used_ports.add(int(legacy["port"]))
    for other_name, other_meta in (reg.get("profiles") or {}).items():
        if other_name != prof and isinstance(other_meta, dict) and other_meta.get("cdp_port"):
            try:
                used_ports.add(int(other_meta["cdp_port"]))
            except (TypeError, ValueError):
                pass
    if prof != "default":
        used_ports.add(DEFAULT_CDP_PORT)

    # Source browser user-data-dir & browser type
    src_dir = str(
        prof_meta.get("source_user_data_dir")
        or (legacy.get("source_user_data_dir") if use_legacy else "")
        or ""
    ).strip()
    browser_name = str(prof_meta.get("browser") or "").strip().lower()
    if not src_dir:
        detected_b, detected_dir = _default_source_browser_dir(
            browser_name or "chrome", platform_name=plat, env=env, home=home
        )
        src_dir = str(detected_dir)
        browser_name = browser_name or detected_b
    elif not browser_name:
        browser_name = infer_browser_from_dir(src_dir)

    src_profile = str(
        prof_meta.get("browser_profile")
        or prof_meta.get("source_profile")
        or (legacy.get("source_profile") if use_legacy else "")
        or "Default"
    ).strip() or "Default"

    account_email = str(
        prof_meta.get("email")
        or (legacy.get("account") if use_legacy else "")
        or ""
    ).strip()

    # Dedicated CDP user-data-dir, pid_file, log_file per profile
    if prof == "default":
        default_cdp_dir = str(nblm_home / "chrome-cdp")
        default_pid_file = str(nblm_home / "chrome-cdp.pid")
        default_log_file = str(nblm_home / "chrome-cdp.log")
    else:
        prof_cdp_root = nblm_home / "chrome-cdp-profiles" / prof
        default_cdp_dir = str(prof_cdp_root / "user-data")
        default_pid_file = str(prof_cdp_root / "chrome-cdp.pid")
        default_log_file = str(prof_cdp_root / "chrome-cdp.log")

    user_data_dir = str(
        prof_meta.get("cdp_user_data_dir")
        or (legacy.get("user_data_dir") if use_legacy else "")
        or default_cdp_dir
    )

    raw_port = prof_meta.get("cdp_port") or (legacy.get("port") if use_legacy else None)
    if raw_port is not None:
        port = int(raw_port)
    else:
        port = _allocate_cdp_port(prof, used_ports)

    chrome_bin = str(
        prof_meta.get("chrome")
        or (legacy.get("chrome") if use_legacy else "")
        or ""
    ).strip()
    if not chrome_bin:
        chrome_bin = (
            find_browser_binary(browser_name, platform_name=plat, env=env, home=home, fallback_any=True)
            or ("chrome.exe" if plat == "windows" else "google-chrome")
        )

    default_gpu = "auto" if plat == "linux" else "none"
    gpu = str(
        prof_meta.get("gpu")
        or (legacy.get("gpu") if use_legacy else "")
        or default_gpu
    )
    if plat != "linux":
        gpu = "none"

    return {
        "nblm_profile": prof,
        "browser": browser_name,
        "source_user_data_dir": src_dir,
        "source_profile": src_profile,
        "account": account_email,
        "user_data_dir": user_data_dir,
        "port": port,
        "chrome": chrome_bin,
        "gpu": gpu,
        "pid_file": default_pid_file,
        "log_file": default_log_file,
        "storage_path": str(storage_state_path(prof, env)),
    }


def save_profile_cdp_settings(
    profile: str,
    updates: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Persist per-profile CDP overrides into accounts.json (and cdp_config.json for default)."""
    prof = validate_profile_name(profile)
    reg = load_accounts_registry(env)
    meta = dict(reg["profiles"].get(prof) or {})

    key_map = {
        "source_user_data_dir": "source_user_data_dir",
        "source_profile": "browser_profile",
        "browser_profile": "browser_profile",
        "browser": "browser",
        "account": "email",
        "email": "email",
        "user_data_dir": "cdp_user_data_dir",
        "cdp_user_data_dir": "cdp_user_data_dir",
        "port": "cdp_port",
        "cdp_port": "cdp_port",
        "chrome": "chrome",
        "gpu": "gpu",
    }
    for k, v in updates.items():
        mapped = key_map.get(k)
        if mapped:
            meta[mapped] = int(v) if mapped == "cdp_port" else v
    reg["profiles"][prof] = meta
    save_accounts_registry(reg, env)

    legacy_path = legacy_cdp_config_file(env)
    legacy = load_legacy_cdp_config(env)
    legacy_prof = str(legacy.get("nblm_profile") or "default").strip()
    if prof == "default" and (not legacy or legacy_prof == "default"):
        merged = dict(legacy) if legacy else cdp_settings(prof, env=env)
        for k in ("source_user_data_dir", "source_profile", "account", "user_data_dir", "port", "chrome", "gpu"):
            if k in updates:
                merged[k] = int(updates[k]) if k == "port" else updates[k]
        merged["nblm_profile"] = "default"
        # Keep legacy cdp_config.json schema tidy
        legacy_out = {
            k: merged[k]
            for k in ("source_user_data_dir", "source_profile", "account", "user_data_dir", "port", "chrome", "nblm_profile", "gpu")
            if k in merged
        }
        _write_json_private(legacy_path, legacy_out, private=True)

    return cdp_settings(prof, env=env)


# ------------------------------------------------------ auth sync & login ---
def _run_notebooklm(args: list[str], *, capture: bool = True, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess:
    py = str(venv_python())
    cmd = [py, "-m", "notebooklm", *args]
    run_env = None if env is None else dict(env)
    if capture:
        return subprocess.run(cmd, capture_output=True, text=True, env=run_env)
    return subprocess.run(cmd, env=run_env)


def sync_auth(
    profile: str | None = None,
    *,
    keep: bool = False,
    prefer_refresh: bool = True,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Refresh or re-export Google auth cookies for `profile` into its storage_state.json.

    Tries fast HTTP refresh via notebooklm-py first if storage_state.json exists,
    then falls back to per-profile CDP cookie export (`bin/nblm_cdp.py sync-auth`).
    Never returns or prints cookie values.
    """
    prof = validate_profile_name(profile or resolve_profile(env=env))
    sp = storage_state_path(prof, env)
    errors: list[str] = []

    if prefer_refresh and sp.is_file():
        r = _run_notebooklm(["-p", prof, "auth", "refresh", "--verify", "--json"], env=env)
        if r.returncode == 0:
            return {
                "ok": True,
                "profile": prof,
                "method": "notebooklm-refresh",
                "storage_path": str(sp),
                "authenticated": is_profile_authenticated(prof, env),
            }
        err_msg = (r.stderr or r.stdout or "").strip()
        if err_msg:
            errors.append(f"auth refresh: {err_msg[:300]}")

    cdp_script = Path(__file__).resolve().parent / "nblm_cdp.py"
    py = str(venv_python())
    cmd = [py, str(cdp_script), "sync-auth", "--profile", prof]
    if keep:
        cmd.append("--keep")
    run_env = None if env is None else dict(env)
    r = subprocess.run(cmd, capture_output=True, text=True, env=run_env)
    if r.returncode == 0:
        detail: dict[str, Any] = {}
        raw_out = r.stdout.strip()
        if raw_out:
            try:
                parsed = json.loads(raw_out)
                if isinstance(parsed, dict):
                    detail = {k: v for k, v in parsed.items() if k not in ("cookies_raw", "value")}
            except Exception:
                # Fallback: decode last JSON object if multiple were emitted
                dec = json.JSONDecoder()
                idx = raw_out.rfind("{")
                while idx >= 0:
                    try:
                        parsed, _ = dec.raw_decode(raw_out, idx)
                        if isinstance(parsed, dict):
                            detail = {k: v for k, v in parsed.items() if k not in ("cookies_raw", "value")}
                            break
                    except Exception:
                        idx = raw_out.rfind("{", 0, idx)
        return {
            "ok": True,
            "profile": prof,
            "method": "cdp",
            "storage_path": str(sp),
            "authenticated": is_profile_authenticated(prof, env),
            **detail,
        }

    cdp_err = (r.stderr or r.stdout or "").strip()
    if cdp_err:
        errors.append(f"cdp sync-auth: {cdp_err[:400]}")
    raise RuntimeError(
        f"Failed to sync auth for profile '{prof}'. "
        + (" | ".join(errors) if errors else "Unknown error.")
        + f" Try: nblm-account login {prof}"
    )


def add_profile_from_browser(
    browser_entry: Mapping[str, Any],
    *,
    name: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Register a discovered browser profile as a named nblm profile in accounts.json."""
    existing = set(_existing_nblm_profile_names(env))
    if name:
        prof = validate_profile_name(name)
    else:
        prof = sanitize_profile_name(str(browser_entry.get("email") or browser_entry.get("browser_profile") or "account"), existing)

    reg = load_accounts_registry(env)
    cfg = cdp_settings(prof, env=env)
    reg["profiles"][prof] = {
        **dict(reg["profiles"].get(prof) or {}),
        "email": str(browser_entry.get("email") or "").strip(),
        "browser": str(browser_entry.get("browser") or infer_browser_from_dir(browser_entry.get("user_data_dir") or "")),
        "source_user_data_dir": str(browser_entry.get("user_data_dir") or ""),
        "browser_profile": str(browser_entry.get("browser_profile") or "Default"),
        "cdp_port": int(cfg["port"]),
        "cdp_user_data_dir": str(cfg["user_data_dir"]),
    }
    save_accounts_registry(reg, env)
    (profiles_dir(env) / prof).mkdir(parents=True, exist_ok=True)
    return {
        "ok": True,
        "profile": prof,
        "email": reg["profiles"][prof]["email"],
        "source": reg["profiles"][prof]["browser"],
        "browser_profile": reg["profiles"][prof]["browser_profile"],
        "cdp_port": reg["profiles"][prof]["cdp_port"],
        "authenticated": is_profile_authenticated(prof, env),
    }


# -------------------------------------------------------------- CLI output ---
def _emit(data: Any, as_json: bool, text_lines: list[str] | None = None) -> None:
    if as_json or text_lines is None:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        for ln in text_lines:
            print(ln)


def _needs_selection_or_prompt(
    candidates: list[dict[str, Any]],
    *,
    interactive: bool,
    reason: str,
    prompt_title: str,
    hint: str,
) -> dict[str, Any]:
    """If interactive+TTY, prompt with a numbered menu; otherwise print JSON and exit 3."""
    normalized: list[dict[str, Any]] = []
    for c in candidates:
        row = dict(c)
        if "sources" not in row:
            row["sources"] = [row["source"]] if row.get("source") else []
        if not row.get("label"):
            row["label"] = format_candidate_label(row)
        normalized.append(row)

    if interactive and sys.stdin.isatty():
        print(prompt_title, file=sys.stderr)
        for idx, c in enumerate(normalized, 1):
            print(f"  [{idx}] {c['label']}", file=sys.stderr)
        while True:
            try:
                raw = input(f"Select 1-{len(normalized)} (or q to cancel): ").strip()
            except (EOFError, KeyboardInterrupt):
                sys.exit(EXIT_NEEDS_SELECTION)
            if raw.lower() in ("q", "quit", ""):
                sys.exit(EXIT_NEEDS_SELECTION)
            if raw.isdigit():
                n = int(raw)
                if 1 <= n <= len(normalized):
                    return normalized[n - 1]
            print(f"Please enter a number between 1 and {len(normalized)}.", file=sys.stderr)

    payload = {
        "needs_selection": True,
        "reason": reason,
        "candidates": normalized,
        "hint": hint,
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    sys.exit(EXIT_NEEDS_SELECTION)


# ------------------------------------------------------------ CLI commands ---
def cmd_discover(args: argparse.Namespace) -> None:
    items = discover(include_browsers=not args.no_browsers, dedupe=not args.all)
    if args.json:
        _emit(items, True)
        return
    if not items:
        print("No NotebookLM profiles or signed-in browser accounts found.")
        return
    lines = ["ID | SOURCES | LABEL"]
    for it in items:
        srcs = ",".join(it.get("sources") or [it["source"]])
        lines.append(f"{it['id']} | {srcs} | {it['label']}")
    _emit(items, False, lines)


def cmd_list(args: argparse.Namespace) -> None:
    info = resolve_profile_info(args.cwd)
    active = info["profile"]
    default_prof = info["default_profile"]
    items = discover(include_browsers=False)
    enriched = []
    for it in items:
        row = dict(it)
        row["active"] = (it["nblm_profile"] == active)
        row["default"] = (it["nblm_profile"] == default_prof)
        enriched.append(row)
    if args.json:
        _emit(enriched, True)
        return
    if not enriched:
        print("No nblm profiles found. Run `nblm-account discover` to see browser accounts.")
        return
    lines = []
    for r in enriched:
        flags = []
        if r["active"]:
            flags.append("active")
        if r["default"]:
            flags.append("default")
        flag_str = f" ({', '.join(flags)})" if flags else ""
        auth_str = "auth:yes" if r["authenticated"] else "auth:no"
        email_str = r["email"] or "(email unknown)"
        lines.append(f"- {r['nblm_profile']}{flag_str}: {email_str} [{auth_str}]")
    _emit(enriched, False, lines)


def _resolve_target_for_use(
    target: str | None,
    *,
    interactive: bool,
    allow_browser_register: bool = True,
) -> tuple[str, dict[str, Any] | None]:
    """Resolve a profile|email|id target to (nblm_profile_name, optional_added_info)."""
    deduped_items = discover(include_browsers=True, dedupe=True)
    raw_items = discover(include_browsers=True, dedupe=False)
    nblm_deduped = [c for c in deduped_items if c["source"] == "nblm-profile"]
    nblm_raw = [c for c in raw_items if c["source"] == "nblm-profile"]

    if not target:
        pool = [c for c in nblm_deduped if c["authenticated"]] or nblm_deduped or deduped_items
        if len(pool) == 1 and pool[0].get("nblm_profile"):
            return str(pool[0]["nblm_profile"]), None
        if not pool:
            raise SystemExit("No accounts found. Run `nblm-account login default` to sign in.")
        chosen = _needs_selection_or_prompt(
            pool,
            interactive=interactive,
            reason="multiple_candidates" if len(pool) > 1 else "browser_account_not_registered",
            prompt_title="Choose a NotebookLM account:",
            hint="Ask the user which account to use, then re-run `nblm-account use <profile|email>`.",
        )
        if chosen.get("nblm_profile"):
            return str(chosen["nblm_profile"]), None
        target = chosen["id"]

    t = target.strip()
    t_low = t.lower()

    # 1. Exact match by nblm profile name or nblm:<name>
    for c in nblm_raw:
        if c["nblm_profile"] == t or c["id"] == t:
            return str(c["nblm_profile"]), None

    # 2. Match nblm profiles by email (case-insensitive)
    email_nblm = [c for c in nblm_raw if (c.get("email") or "").lower() == t_low]
    if len(email_nblm) == 1:
        return str(email_nblm[0]["nblm_profile"]), None
    if len(email_nblm) > 1:
        chosen = _needs_selection_or_prompt(
            email_nblm,
            interactive=interactive,
            reason="ambiguous_email",
            prompt_title=f"Multiple profiles match {t}:",
            hint="Ask the user which profile name to use.",
        )
        return str(chosen["nblm_profile"]), None

    # 3. Match browser candidates by id or email
    if allow_browser_register:
        browser_entries = _discover_browser_entries()
        matched_entries = [
            e for e in browser_entries
            if e["id"] == t or e["email"].lower() == t_low
        ]
        if len(matched_entries) == 1:
            entry = matched_entries[0]
            # Check if already linked to an nblm profile
            for c in raw_items:
                if c["id"] == entry["id"] and c.get("nblm_profile"):
                    return str(c["nblm_profile"]), None
            added = add_profile_from_browser(entry)
            return str(added["profile"]), added
        if len(matched_entries) > 1:
            matched_ids = {e["id"] for e in matched_entries}
            cands = [c for c in raw_items if c["id"] in matched_ids]
            chosen = _needs_selection_or_prompt(
                cands,
                interactive=interactive,
                reason="ambiguous_browser_account",
                prompt_title=f"Multiple browser profiles match {t}:",
                hint="Ask the user which browser profile to add/use, then pass its id.",
            )
            entry = next(e for e in matched_entries if e["id"] == chosen["id"])
            added = add_profile_from_browser(entry)
            return str(added["profile"]), added

    raise SystemExit(
        f"Account/profile {target!r} not found. Run `nblm-account discover --json` to see available candidates."
    )


def cmd_use(args: argparse.Namespace) -> None:
    prof, added = _resolve_target_for_use(args.target, interactive=args.interactive)
    cwd = Path(args.cwd) if args.cwd else Path.cwd()

    if args.project:
        root = find_project_root(cwd) or cwd
        cfg_path = bind_project(root, prof)
        result: dict[str, Any] = {
            "ok": True,
            "scope": "project",
            "profile": prof,
            "project_config": str(cfg_path),
            "authenticated": is_profile_authenticated(prof),
        }
    else:
        set_default(prof)
        result = {
            "ok": True,
            "scope": "global",
            "profile": prof,
            "accounts_file": str(accounts_file()),
            "authenticated": is_profile_authenticated(prof),
        }

    reg = load_accounts_registry()
    email = str((reg.get("profiles") or {}).get(prof, {}).get("email") or "")
    if not email:
        legacy = load_legacy_cdp_config()
        if str(legacy.get("nblm_profile") or "default") == prof:
            email = str(legacy.get("account") or "")
    result["email"] = email
    if added:
        result["registered_from_browser"] = added
    if not result["authenticated"]:
        result["next_step"] = f"nblm-account sync {prof}"

    lines = [
        f"Bound {result['scope']} account to profile '{prof}'"
        + (f" ({email})" if email else "")
        + (" [authenticated]" if result["authenticated"] else f" [not synced -> run: nblm-account sync {prof}]")
    ]
    _emit(result, args.json, lines)


def cmd_default(args: argparse.Namespace) -> None:
    prof, added = _resolve_target_for_use(args.profile, interactive=args.interactive)
    set_default(prof)
    result: dict[str, Any] = {
        "ok": True,
        "default": prof,
        "accounts_file": str(accounts_file()),
        "authenticated": is_profile_authenticated(prof),
    }
    if added:
        result["registered_from_browser"] = added
    _emit(result, args.json, [f"Default NotebookLM profile set to '{prof}'."])


def cmd_add(args: argparse.Namespace) -> None:
    browser_entries = _discover_browser_entries()

    if args.from_browser:
        q = args.from_browser.strip()
        q_low = q.lower()
        matches = [
            e for e in browser_entries
            if e["id"] == q or e["email"].lower() == q_low or e["browser_profile"] == q
        ]
        if not matches:
            raise SystemExit(
                f"Browser candidate {q!r} not found. Run `nblm-account discover --json` to inspect IDs."
            )
        if len(matches) > 1:
            raw_by_id = {c["id"]: c for c in discover(include_browsers=True, dedupe=False)}
            cands = [raw_by_id[m["id"]] for m in matches if m["id"] in raw_by_id]
            chosen = _needs_selection_or_prompt(
                cands,
                interactive=args.interactive,
                reason="ambiguous_browser_candidate",
                prompt_title=f"Multiple browser candidates match {q}:",
                hint="Ask the user which browser candidate ID to add.",
            )
            entry = next(m for m in matches if m["id"] == chosen["id"])
        else:
            entry = matches[0]
        added = add_profile_from_browser(entry, name=args.name)
    elif browser_entries:
        deduped = discover(include_browsers=True, dedupe=True)
        cands = [c for c in deduped if c["source"] != "nblm-profile"]
        if not cands:
            # All browser emails already map to existing nblm profiles; fall back to raw browser list
            raw_by_id = {c["id"]: c for c in discover(include_browsers=True, dedupe=False)}
            cands = [raw_by_id[e["id"]] for e in browser_entries if e["id"] in raw_by_id]
        if len(cands) == 1:
            entry = next(e for e in browser_entries if e["id"] == cands[0]["id"])
        else:
            chosen = _needs_selection_or_prompt(
                cands,
                interactive=args.interactive,
                reason="multiple_browser_candidates",
                prompt_title="Choose a browser account to add:",
                hint="Ask the user which browser account to add, then run `nblm-account add --from-browser <id>`.",
            )
            entry = next(e for e in browser_entries if e["id"] == chosen["id"])
        added = add_profile_from_browser(entry, name=args.name)
    elif args.name:
        prof = validate_profile_name(args.name)
        reg = load_accounts_registry()
        reg["profiles"].setdefault(prof, {})
        save_accounts_registry(reg)
        (profiles_dir() / prof).mkdir(parents=True, exist_ok=True)
        added = {
            "ok": True,
            "profile": prof,
            "email": "",
            "source": "manual",
            "browser_profile": None,
            "authenticated": is_profile_authenticated(prof),
        }
    else:
        raise SystemExit(
            "No signed-in browser profiles discovered. Pass `--name <profile>` and run `nblm-account login <profile>`."
        )

    if args.sync:
        added["sync"] = sync_auth(added["profile"])
        added["authenticated"] = is_profile_authenticated(added["profile"])

    lines = [
        f"Added profile '{added['profile']}'"
        + (f" ({added['email']})" if added.get("email") else "")
        + (f" from {added['source']}:{added['browser_profile']}" if added.get("browser_profile") else "")
    ]
    _emit(added, args.json, lines)


def cmd_login(args: argparse.Namespace) -> None:
    prof = validate_profile_name(args.profile or resolve_profile())
    (profiles_dir() / prof).mkdir(parents=True, exist_ok=True)
    reg = load_accounts_registry()
    reg["profiles"].setdefault(prof, {})
    save_accounts_registry(reg)

    method = args.method
    if method == "cdp":
        cdp_script = Path(__file__).resolve().parent / "nblm_cdp.py"
        cmd = [str(venv_python()), str(cdp_script), "launch", "--profile", prof, "--headed"]
        r = subprocess.run(cmd)
        result = {
            "ok": r.returncode == 0,
            "profile": prof,
            "method": "cdp-headed",
            "next_step": f"After signing in, run: nblm-account sync {prof}",
        }
        _emit(result, args.json, [f"Launched headed CDP browser for '{prof}'. {result['next_step']}"])
        if r.returncode != 0:
            sys.exit(r.returncode)
        return

    # Default: notebooklm-py native browser login
    nblm_args = ["-p", prof, "login"]
    if args.browser:
        nblm_args += ["--browser", args.browser]
    r = _run_notebooklm(nblm_args, capture=args.json)
    auth_ok = is_profile_authenticated(prof)
    result = {
        "ok": r.returncode == 0 and auth_ok,
        "profile": prof,
        "method": "notebooklm-login",
        "authenticated": auth_ok,
        "returncode": r.returncode,
    }
    if r.returncode != 0 and args.json:
        result["error"] = (r.stderr or r.stdout or "").strip()[-500:]
    _emit(result, args.json, [f"Login for '{prof}': {'authenticated' if auth_ok else 'incomplete (rc=' + str(r.returncode) + ')'}"])
    if r.returncode != 0:
        sys.exit(r.returncode)


def cmd_sync(args: argparse.Namespace) -> None:
    prof = args.profile or resolve_profile()
    try:
        res = sync_auth(prof, keep=args.keep, prefer_refresh=not args.cdp_only)
    except RuntimeError as e:
        if args.json:
            _emit({"ok": False, "profile": prof, "error": str(e)}, True)
            sys.exit(1)
        raise SystemExit(str(e))
    lines = [f"Synced auth for '{res['profile']}' via {res['method']} -> {res['storage_path']}"]
    _emit(res, args.json, lines)


def cmd_status(args: argparse.Namespace) -> None:
    info = resolve_profile_info(args.cwd)
    prof = info["profile"]
    nblm_items = discover(include_browsers=False)
    auth_count = sum(1 for c in nblm_items if c["authenticated"])
    active_item = next((c for c in nblm_items if c["nblm_profile"] == prof), None)
    email = active_item["email"] if active_item else ""
    auth = active_item["authenticated"] if active_item else is_profile_authenticated(prof)
    needs_sel = (
        auth_count > 1
        and info["source"] == "fallback:default"
    ) or (
        auth_count > 1
        and info["project_root"] is not None
        and info["project_profile"] is None
        and info["source"] != "env:NBLM_PROFILE"
    )

    data = {
        "active_profile": prof,
        "resolved_from": info["source"],
        "default_profile": info["default_profile"],
        "project_root": info["project_root"],
        "project_profile": info["project_profile"],
        "email": email,
        "email_masked": mask_email(email),
        "authenticated": auth,
        "storage_path": str(storage_state_path(prof)),
        "profile_count": len(nblm_items),
        "authenticated_count": auth_count,
        "needs_selection": needs_sel,
    }
    lines = [
        f"Active profile : {prof} (from {info['source']})",
        f"Account email  : {email or '(unknown)'}",
        f"Authenticated  : {'yes' if auth else 'no'}",
        f"Default profile: {info['default_profile']}",
        f"Project binding: {info['project_profile'] or '(unbound)'}"
        + (f" [{info['project_root']}]" if info["project_root"] else ""),
        f"Profiles total : {len(nblm_items)} ({auth_count} authenticated)",
    ]
    if needs_sel:
        lines.append("Hint           : Multiple accounts available; run `nblm-account use <profile> --project` to bind.")
    _emit(data, args.json, lines)


def cmd_remove(args: argparse.Namespace) -> None:
    prof = validate_profile_name(args.profile)
    reg = load_accounts_registry()
    pdir = profiles_dir() / prof
    existed_in_reg = prof in reg["profiles"]
    existed_on_disk = pdir.is_dir()

    if not existed_in_reg and not existed_on_disk:
        raise SystemExit(f"Profile {prof!r} not found.")

    if existed_in_reg:
        del reg["profiles"][prof]
    if reg.get("default") == prof:
        remaining = [n for n in _existing_nblm_profile_names() if n != prof]
        reg["default"] = remaining[0] if remaining else ""
    save_accounts_registry(reg)

    deleted_paths: list[str] = []
    if args.delete_files:
        if pdir.is_dir():
            shutil.rmtree(pdir)
            deleted_paths.append(str(pdir))
        if prof != "default":
            cdp_dir = notebooklm_home() / "chrome-cdp-profiles" / prof
            if cdp_dir.is_dir():
                shutil.rmtree(cdp_dir, ignore_errors=True)
                deleted_paths.append(str(cdp_dir))

    result = {
        "ok": True,
        "removed": prof,
        "deleted_files": deleted_paths,
        "default": reg.get("default") or "default",
    }
    lines = [
        f"Removed profile '{prof}' from accounts registry."
        + (f" Deleted: {', '.join(deleted_paths)}" if deleted_paths else " (Pass --delete-files to also erase local cookies/CDP dir.)")
    ]
    _emit(result, args.json, lines)


# -------------------------------------------------------------------- main ---
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", dest="_sub_json", action="store_true", default=False, help="Output machine-readable JSON")

    ap = argparse.ArgumentParser(
        prog="nblm-account",
        description="Discover, select, bind, and sync NotebookLM accounts across Linux, macOS, and Windows.",
    )
    ap.add_argument("--json", dest="_top_json", action="store_true", default=False, help="Output machine-readable JSON")
    sp = ap.add_subparsers(dest="cmd", required=True)

    s = sp.add_parser("discover", parents=[common], help="Discover nblm profiles and browser Google accounts")
    s.add_argument("--no-browsers", action="store_true", help="Only list existing nblm profiles")
    s.add_argument("--all", action="store_true", help="Show raw un-deduped list of all profiles and browser entries")
    s.set_defaults(func=cmd_discover)

    s = sp.add_parser("list", parents=[common], help="List existing nblm profiles")
    s.add_argument("--cwd", default=None, help="Directory for resolving active project profile")
    s.set_defaults(func=cmd_list)

    s = sp.add_parser("use", parents=[common], help="Bind an account globally or to the current project")
    s.add_argument("target", nargs="?", default=None, help="Profile name, email, or candidate ID")
    s.add_argument("--project", action="store_true", help="Bind to the nearest project .notebooklm.json")
    s.add_argument("--cwd", default=None, help="Project directory (defaults to current working directory)")
    s.add_argument("--interactive", action="store_true", help="Prompt with a numbered menu when stdin is a TTY")
    s.set_defaults(func=cmd_use)

    s = sp.add_parser("default", parents=[common], help="Set global default profile in ~/.notebooklm/accounts.json")
    s.add_argument("profile", nargs="?", default=None, help="Profile name or email")
    s.add_argument("--interactive", action="store_true", help="Prompt with a numbered menu when stdin is a TTY")
    s.set_defaults(func=cmd_default)

    s = sp.add_parser("add", parents=[common], help="Register a browser account or new named profile")
    s.add_argument("--from-browser", default=None, help="Browser candidate ID (e.g. chrome:Default) or email")
    s.add_argument("--name", default=None, help="Explicit nblm profile name")
    s.add_argument("--sync", action="store_true", help="Immediately sync auth cookies after adding")
    s.add_argument("--interactive", action="store_true", help="Prompt with a numbered menu when stdin is a TTY")
    s.set_defaults(func=cmd_add)

    s = sp.add_parser("login", parents=[common], help="Log in to NotebookLM for a profile via browser")
    s.add_argument("profile", nargs="?", default=None, help="Profile name (defaults to active profile)")
    s.add_argument("--browser", default=None, help="Browser channel for notebooklm login (e.g. chrome, msedge)")
    s.add_argument("--method", choices=("notebooklm", "cdp"), default="notebooklm", help="Login backend")
    s.set_defaults(func=cmd_login)

    s = sp.add_parser("sync", parents=[common], help="Refresh/sync auth cookies for a profile")
    s.add_argument("profile", nargs="?", default=None, help="Profile name (defaults to active profile)")
    s.add_argument("--keep", action="store_true", help="Keep CDP browser running if sync launched it")
    s.add_argument("--cdp-only", action="store_true", help="Skip HTTP refresh and export directly from CDP")
    s.set_defaults(func=cmd_sync)

    s = sp.add_parser("status", parents=[common], help="Show active profile, binding source, and auth status")
    s.add_argument("--cwd", default=None, help="Directory for resolving project binding")
    s.set_defaults(func=cmd_status)

    s = sp.add_parser("remove", parents=[common], help="Remove a profile from accounts.json (and optionally disk)")
    s.add_argument("profile", help="Profile name to remove")
    s.add_argument("--delete-files", action="store_true", help="Also delete profile cookies and dedicated CDP dir")
    s.set_defaults(func=cmd_remove)

    return ap


def main(argv: list[str] | None = None) -> None:
    ap = build_parser()
    args = ap.parse_args(argv)
    args.json = bool(getattr(args, "_top_json", False) or getattr(args, "_sub_json", False))
    args.func(args)


if __name__ == "__main__":
    main()
