#!/usr/bin/env python3
"""Cross-OS environment & installation health check for cache_notebookLM.

Fast, read-only, zero network calls, zero browser launches, and zero PII/cookie
output (emails are always masked; notebook UUIDs and cookie values are never printed).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPTS_DIR.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))
if str(PLUGIN_DIR / "bin") not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR / "bin"))

import install as installer  # noqa: E402

REQUIRED_IMPORTS = ("notebooklm", "websocket", "markdownify", "bs4")


def check_venv_packages(venv_py: Path) -> dict[str, Any]:
    if not venv_py.is_file():
        return {"exists": False, "ok": False, "missing": list(REQUIRED_IMPORTS)}
    probe = (
        "import importlib.util, json; "
        f"mods = {list(REQUIRED_IMPORTS)!r}; "
        "missing = []; "
        "[missing.append(m) for m in mods if importlib.util.find_spec(m) is None]; "
        "import importlib.metadata as md; "
        "ver = md.version('notebooklm-py') if 'notebooklm' not in missing else None; "
        "print(json.dumps({'missing': missing, 'notebooklm_py': ver}))"
    )
    proc = subprocess.run([str(venv_py), "-c", probe], capture_output=True, text=True)
    if proc.returncode != 0:
        return {"exists": True, "ok": False, "error": (proc.stderr or proc.stdout).strip()[:200]}
    try:
        data = json.loads(proc.stdout.strip())
    except Exception:
        return {"exists": True, "ok": False, "error": "invalid_probe_output"}
    missing = data.get("missing") or []
    return {
        "exists": True,
        "ok": len(missing) == 0,
        "notebooklm_py": data.get("notebooklm_py"),
        "missing": missing,
    }


def check_shims(bin_dir: Path, *, platform_name: str | None = None) -> dict[str, Any]:
    kind = installer.detect_os(platform_name)
    present: list[str] = []
    missing: list[str] = []
    for name in installer.CLI_NAMES:
        shim = bin_dir / (f"{name}.cmd" if kind == "windows" else name)
        if shim.exists():
            present.append(name)
        else:
            missing.append(name)
    on_path = installer.is_dir_on_path(bin_dir, platform_name=kind)
    res: dict[str, Any] = {
        "bin_dir": str(bin_dir),
        "present": present,
        "missing": missing,
        "on_path": on_path,
        "ok": len(missing) == 0,
    }
    if not on_path:
        res["path_hint"] = installer.format_path_hint(bin_dir, platform_name=kind)
    return res


def check_hooks_and_rules(home: Path, plugin_dir: Path) -> dict[str, Any]:
    hooks_path = plugin_dir / "hooks.json"
    hooks_valid = False
    if hooks_path.is_file():
        try:
            parsed = json.loads(hooks_path.read_text(encoding="utf-8"))
            hooks_valid = isinstance(parsed, dict) and "notebooklm-memory" in parsed
        except Exception:
            hooks_valid = False

    gemini_md = installer.default_gemini_md(home)
    has_rule = False
    has_marked_block = False
    if gemini_md.is_file():
        txt = gemini_md.read_text(encoding="utf-8", errors="ignore")
        has_marked_block = installer.RULE_BEGIN in txt and installer.RULE_END in txt
        has_rule = has_marked_block or ("cache_notebookLM" in txt)

    detected_agents = installer.resolve_target_agents(
        ["auto"],
        home=home,
        plugin_dir=plugin_dir,
        repo_dir=plugin_dir,
    )
    return {
        "hooks_json_valid": hooks_valid,
        "gemini_md_has_rule": has_rule,
        "gemini_md_marked_block": has_marked_block,
        "detected_agents": detected_agents,
        "ok": hooks_valid,
    }


def check_browsers_and_accounts(cwd: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    browsers: dict[str, bool] = {}
    accounts_summary: dict[str, Any] = {"ok": False}
    try:
        import nblm_accounts  # type: ignore

        for b in ("chrome", "edge", "brave", "chromium"):
            browsers[b] = bool(nblm_accounts.find_browser_binary(b))

        info = nblm_accounts.resolve_profile_info(cwd=cwd)
        reg = nblm_accounts.load_accounts_registry()
        profiles_root = nblm_accounts.profiles_dir()
        prof_names: set[str] = set((reg.get("profiles") or {}).keys())
        if profiles_root.is_dir():
            for d in profiles_root.iterdir():
                if d.is_dir():
                    prof_names.add(d.name)
        auth_count = sum(1 for p in prof_names if nblm_accounts.is_profile_authenticated(p))
        active = info.get("profile") or "default"
        raw_email = ((reg.get("profiles") or {}).get(active) or {}).get("email") or info.get("email") or ""
        accounts_summary = {
            "ok": True,
            "active_profile": active,
            "resolved_from": info.get("source"),
            "authenticated": nblm_accounts.is_profile_authenticated(active),
            "email_masked": nblm_accounts.mask_email(raw_email) if raw_email else None,
            "profile_count": len(prof_names),
            "authenticated_count": auth_count,
            "needs_selection": auth_count > 1 and str(info.get("source") or "").startswith("fallback"),
        }
    except Exception as exc:
        accounts_summary = {"ok": False, "error": str(exc)[:200]}

    return {"available": [k for k, v in browsers.items() if v], "checked": browsers}, accounts_summary


def check_workspace(cwd: Path) -> dict[str, Any]:
    root: Path | None = None
    for p in (cwd.resolve(), *cwd.resolve().parents):
        if (p / ".notebooklm.json").is_file():
            root = p
            break
    if root is None:
        return {"bootstrapped": False, "has_brief": False, "account_profile": None}

    acct_prof: str | None = None
    try:
        cfg = json.loads((root / ".notebooklm.json").read_text(encoding="utf-8"))
        acct = cfg.get("account")
        if isinstance(acct, dict) and acct.get("profile"):
            acct_prof = str(acct["profile"])
    except Exception:
        pass
    return {
        "bootstrapped": True,
        "has_brief": (root / ".nblm" / "brief.md").is_file(),
        "account_profile": acct_prof,
    }


def run_doctor(*, cwd: Path | None = None, home: Path | None = None) -> dict[str, Any]:
    os_kind = installer.detect_os()
    resolved_home = installer.resolve_home(home)
    bin_dir = installer.default_bin_dir(resolved_home, platform_name=os_kind)
    vpy = installer.venv_python_path(PLUGIN_DIR, os_kind)
    target_cwd = (cwd or Path.cwd()).resolve()

    py_ok = sys.version_info >= (3, 9)
    venv_info = check_venv_packages(vpy)
    shims_info = check_shims(bin_dir, platform_name=os_kind)
    hooks_info = check_hooks_and_rules(resolved_home, PLUGIN_DIR)
    browsers_info, accounts_info = check_browsers_and_accounts(target_cwd)
    workspace_info = check_workspace(target_cwd)

    overall_ok = bool(py_ok and venv_info.get("ok") and shims_info.get("ok") and hooks_info.get("ok"))
    return {
        "ok": overall_ok,
        "platform": {
            "os": os_kind,
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "python_ok": py_ok,
            "plugin_dir": str(PLUGIN_DIR),
        },
        "virtualenv": venv_info,
        "shims": shims_info,
        "hooks_and_rules": hooks_info,
        "browsers": browsers_info,
        "accounts": accounts_info,
        "workspace": workspace_info,
    }


def _print_human(rep: dict[str, Any]) -> None:
    status = "OK" if rep["ok"] else "ISSUES FOUND"
    plat = rep["platform"]
    venv = rep["virtualenv"]
    shims = rep["shims"]
    hr = rep["hooks_and_rules"]
    br = rep["browsers"]
    acct = rep["accounts"]
    ws = rep["workspace"]

    print(f"[cache_notebookLM doctor] Status: {status}")
    print(f"  OS / Python     : {plat['os']} / Python {plat['python_version']}")
    print(
        f"  Virtualenv      : {'OK' if venv.get('ok') else 'MISSING'} "
        f"(notebooklm-py={venv.get('notebooklm_py') or 'n/a'})"
    )
    print(
        f"  CLI Shims       : {len(shims['present'])}/{len(installer.CLI_NAMES)} in {shims['bin_dir']} "
        f"({'on PATH' if shims['on_path'] else 'NOT on PATH'})"
    )
    print(
        f"  Hooks & Rules   : hooks.json={'OK' if hr['hooks_json_valid'] else 'INVALID'} | "
        f"GEMINI.md rule={'yes' if hr['gemini_md_has_rule'] else 'no'} | "
        f"agents={', '.join(hr['detected_agents'])}"
    )
    print(f"  Browsers        : {', '.join(br['available']) if br['available'] else 'none detected'}")
    if acct.get("ok"):
        masked = f" ({acct['email_masked']})" if acct.get("email_masked") else ""
        print(
            f"  Accounts        : active={acct['active_profile']}{masked} "
            f"[auth={'yes' if acct['authenticated'] else 'no'}, "
            f"{acct['authenticated_count']}/{acct['profile_count']} profiles authenticated]"
        )
        if acct.get("needs_selection"):
            print("  Account Notice  : >1 authenticated profile without explicit binding -> run 'nblm-account discover --json' and ask user.")
    else:
        print(f"  Accounts        : error ({acct.get('error')})")
    print(
        f"  Workspace       : bootstrapped={'yes' if ws['bootstrapped'] else 'no'} | "
        f"brief={'yes' if ws['has_brief'] else 'no'} | "
        f"bound_profile={ws['account_profile'] or 'none'}"
    )
    if shims.get("path_hint"):
        print(f"\n[PATH hint] {shims['path_hint']}")


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="doctor.py", description="Check cache_notebookLM environment health.")
    p.add_argument("--cwd", type=Path, default=None, help="Workspace directory to inspect.")
    p.add_argument("--home", type=Path, default=None, help="Override HOME directory.")
    p.add_argument("--json", action="store_true", help="Output JSON diagnostics.")
    args = p.parse_args(argv)

    rep = run_doctor(cwd=args.cwd, home=args.home)
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        _print_human(rep)
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
