#!/usr/bin/env python3
"""NotebookLM CDP bridge (cross-OS, multi-profile).

Drives a dedicated Chromium-family browser instance (cloned from a real Chrome,
Edge, Brave, or Chromium profile) over the Chrome DevTools Protocol, so the
agent can:
  * reuse the Google login of a given browser profile (no password handling),
  * export the Google cookies to notebooklm-py's per-profile storage_state.json
    (`sync-auth --profile <p>`),
  * fall back to raw DOM automation of notebooklm.google.com (eval/text/click/
    type/screenshot) for anything the RPC engine does not cover.

Chrome >= 136 refuses --remote-debugging-port on the default user-data-dir, so
each nblm profile gets its own cloned CDP user-data-dir and debugging port via
`nblm_accounts.cdp_settings(profile)`. Existing ~/.notebooklm/cdp_config.json
remains backward-compatible and maps to profile "default".
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

import nblm_accounts as acc  # noqa: E402

try:
    import websocket  # type: ignore  # websocket-client (optional for pure/unit helpers)
except ImportError:
    websocket = None  # type: ignore

HOME = acc.notebooklm_home()
CFG_FILE = HOME / "cdp_config.json"
NB_URL = "https://notebooklm.google.com/"
NB_HOSTS = ("notebooklm.google.com", "notebook.google.com")
COOKIE_DOMAINS = ("google.com", "googleusercontent.com", "youtube.com", "google.com.vn")
CLONE_EXCLUDE = {
    "Cache", "Code Cache", "GPUCache", "Service Worker", "DawnCache", "DawnGraphiteCache",
    "DawnWebGPUCache", "GrShaderCache", "ShaderCache", "Media Cache", "blob_storage",
    "File System", "IndexedDB", "optimization_guide_model_store", "Download Service",
    "SingletonLock", "SingletonCookie", "SingletonSocket", "LOCK", "lockfile",
}

GPU_FLAGS = [
    "--ignore-gpu-blocklist",
    "--enable-gpu-rasterization",
    "--enable-zero-copy",
    "--use-gl=angle",
    "--use-angle=vulkan",
    "--enable-features=Vulkan,VulkanFromANGLE,DefaultANGLEVulkan,CanvasOopRasterization",
]
NVIDIA_ENV = {
    "__NV_PRIME_RENDER_OFFLOAD": "1",
    "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
    "__VK_LAYER_NV_optimus": "NVIDIA_only",
    "DRI_PRIME": "1",
    "VK_ICD_FILENAMES": "/usr/share/vulkan/icd.d/nvidia_icd.json",
}


# ----------------------------------------------------------------- config ---
def auto_detect_profile(source_dir: Path) -> tuple[str, str]:
    """Pick Default if signed in, else the first Chromium profile with a Google email."""
    ls_path = source_dir / "Local State"
    if not ls_path.is_file():
        return "Default", ""
    try:
        info = json.loads(ls_path.read_text(encoding="utf-8", errors="replace")).get("profile", {}).get("info_cache", {})
    except Exception:
        return "Default", ""
    if not isinstance(info, dict):
        return "Default", ""
    default_email = (info.get("Default") or {}).get("user_name") or ""
    if default_email:
        return "Default", str(default_email)
    for prof_dir, meta in info.items():
        email = (meta or {}).get("user_name") or ""
        if email:
            return str(prof_dir), str(email)
    return "Default", ""


def _resolve_target_profile(profile: str | None = None) -> str:
    if profile:
        return acc.validate_profile_name(profile)
    env_prof = (os.environ.get("NBLM_PROFILE") or "").strip()
    if env_prof:
        return acc.validate_profile_name(env_prof)
    return acc.resolve_profile()


def cfg(
    profile: str | None = None,
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> dict[str, Any]:
    """Return effective CDP config for `profile` (defaulting to active profile)."""
    prof = _resolve_target_profile(profile) if env is None else (profile or "default")
    c = acc.cdp_settings(prof, platform_name=platform_name, env=env, home=home)
    # If unconfigured on a fresh install, fill source_profile/account from Local State.
    if not c.get("account") and c.get("source_profile") == "Default":
        src_dir = Path(c["source_user_data_dir"])
        det_prof, det_email = auto_detect_profile(src_dir)
        if det_email:
            c["source_profile"] = det_prof
            c["account"] = det_email
    return c


def save_cfg(c: dict[str, Any], profile: str | None = None) -> None:
    prof = profile or str(c.get("nblm_profile") or "default")
    acc.save_profile_cdp_settings(prof, c)


def out(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


# ------------------------------------------------------- cross-OS helpers ---
def build_launch_command(
    c: Mapping[str, Any],
    *,
    headed: bool = False,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    vk_icd_exists: bool | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build Chromium launch argv and env for Linux, macOS, or Windows (pure/testable)."""
    plat = acc.normalize_platform(platform_name)
    args = [
        str(c["chrome"]),
        f"--remote-debugging-port={c['port']}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={c['user_data_dir']}",
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=http://127.0.0.1",
        "--disable-background-networking",
        "--disable-notifications",
        "--mute-audio",
    ]
    run_env = dict(os.environ if env is None else env)

    if plat == "linux":
        args.append("--password-store=gnome-libsecret")
        gpu_mode = str(c.get("gpu") or "auto").lower()
        if gpu_mode != "none":
            args += GPU_FLAGS
            if gpu_mode == "nvidia":
                for k, v in NVIDIA_ENV.items():
                    if k == "VK_ICD_FILENAMES":
                        has_icd = Path(v).exists() if vk_icd_exists is None else vk_icd_exists
                        if not has_icd:
                            continue
                    run_env[k] = v

    if not headed:
        args += ["--headless=new", "--window-size=1400,1000", "--hide-scrollbars"]
    args.append(NB_URL)
    return args, run_env


def popen_detached_kwargs(platform_name: str | None = None) -> dict[str, Any]:
    """Return OS-appropriate subprocess.Popen detachment kwargs."""
    plat = acc.normalize_platform(platform_name)
    if plat == "windows":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) | getattr(
            subprocess, "DETACHED_PROCESS", 0x00000008
        )
        return {"creationflags": flags}
    return {"start_new_session": True}


def terminate_pid(pid: int, *, platform_name: str | None = None) -> bool:
    """Terminate a detached CDP browser process tree on POSIX or Windows."""
    plat = acc.normalize_platform(platform_name)
    if plat == "windows":
        try:
            r = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if r.returncode == 0:
                return True
        except Exception:
            pass
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except Exception:
            return False

    # POSIX: try process group first, then direct PID
    killpg = getattr(os, "killpg", None)
    if killpg is not None:
        try:
            killpg(pid, signal.SIGTERM)
            return True
        except Exception:
            pass
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except Exception:
        return False


# -------------------------------------------------------------------- CDP ---
def http_json(path: str, method: str = "GET", *, port: int | None = None, profile: str | None = None):
    p = port if port is not None else cfg(profile)["port"]
    req = urllib.request.Request(f"http://127.0.0.1:{p}{path}", method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8") or "null")


def alive(port: int | None = None, profile: str | None = None) -> bool:
    try:
        http_json("/json/version", port=port, profile=profile)
        return True
    except Exception:
        return False


class CDP:
    def __init__(self, ws_url: str):
        if websocket is None:
            raise RuntimeError(
                "websocket-client is not installed. Run via the plugin venv or `pip install websocket-client`."
            )
        self.ws = websocket.create_connection(ws_url, timeout=60, suppress_origin=True)
        self.i = 0

    def call(self, method: str, params: dict | None = None, session: str | None = None):
        self.i += 1
        msg: dict[str, Any] = {"id": self.i, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send(json.dumps(msg))
        while True:
            r = json.loads(self.ws.recv())
            if r.get("id") == self.i:
                if "error" in r:
                    raise RuntimeError(f"{method}: {r['error']}")
                return r.get("result", {})

    def close(self):
        self.ws.close()


def browser(port: int | None = None, profile: str | None = None) -> CDP:
    return CDP(http_json("/json/version", port=port, profile=profile)["webSocketDebuggerUrl"])


def pages(port: int | None = None, profile: str | None = None):
    return [t for t in http_json("/json/list", port=port, profile=profile) if t.get("type") == "page"]


def find_tab(match: str | None = None, create: bool = True, *, port: int | None = None, profile: str | None = None):
    wants = (match,) if match else NB_HOSTS
    for t in pages(port=port, profile=profile):
        if any(w in t.get("url", "") for w in wants):
            return t
    match = match or NB_HOSTS[0]
    if not create:
        raise SystemExit(f"No tab matching {match!r}")
    url = match if match.startswith("http") else NB_URL
    t = http_json(f"/json/new?{quote(url, safe='')}", method="PUT", port=port, profile=profile)
    time.sleep(3)
    return t


def tab_eval(js: str, match: str | None = None, await_promise: bool = True, *, port: int | None = None, profile: str | None = None):
    t = find_tab(match, port=port, profile=profile)
    c = CDP(t["webSocketDebuggerUrl"])
    try:
        r = c.call(
            "Runtime.evaluate",
            {"expression": js, "returnByValue": True, "awaitPromise": await_promise},
        )
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"].get("text") or r["exceptionDetails"])
        return r.get("result", {}).get("value")
    finally:
        c.close()


# --------------------------------------------------------------- commands ---
def _arg_profile(a: argparse.Namespace) -> str | None:
    return getattr(a, "_sub_profile", None) or getattr(a, "_top_profile", None)


def cmd_config(a: argparse.Namespace) -> None:
    prof = _arg_profile(a)
    c = cfg(prof)
    updates: dict[str, Any] = {}
    for kv in a.set or []:
        k, v = kv.split("=", 1)
        val: Any = int(v) if k == "port" else v
        c[k] = val
        updates[k] = val
    if updates:
        c = acc.save_profile_cdp_settings(c["nblm_profile"], updates)
    out(c)


def cmd_list_profiles(a: argparse.Namespace) -> None:
    prof = _arg_profile(a)
    browser_opt = getattr(a, "browser", None)
    rows: list[dict[str, Any]] = []

    if browser_opt == "all":
        for entry in acc._discover_browser_entries():
            rows.append({
                "browser": entry["browser"],
                "dir": entry["browser_profile"],
                "email": entry["email"],
                "name": entry.get("display_name") or "",
                "user_data_dir": entry["user_data_dir"],
            })
    else:
        if browser_opt:
            _, src_dir = acc._default_source_browser_dir(browser_opt)
        else:
            src_dir = Path(cfg(prof)["source_user_data_dir"])
        ls_path = src_dir / "Local State"
        if not ls_path.is_file():
            raise SystemExit(f"Browser Local State not found: {ls_path}")
        ls = json.loads(ls_path.read_text(encoding="utf-8", errors="replace"))
        for k, v in (ls.get("profile", {}).get("info_cache") or {}).items():
            if not isinstance(v, dict):
                continue
            rows.append({"dir": k, "email": v.get("user_name"), "name": v.get("name")})

    if a.filter:
        flt = a.filter.lower()
        rows = [r for r in rows if flt in json.dumps(r, ensure_ascii=False).lower()]
    out(rows)


def _clone_profile(c: dict[str, Any]) -> dict[str, Any]:
    if alive(port=c["port"]):
        raise SystemExit(
            f"CDP Chrome for profile '{c['nblm_profile']}' is running on port {c['port']} - run `stop` first."
        )
    src_root = Path(c["source_user_data_dir"])
    src = src_root / c["source_profile"]
    dst_root = Path(c["user_data_dir"])
    dst = dst_root / "Default"
    if not src.is_dir():
        raise SystemExit(f"Source profile not found: {src}")
    if dst.exists():
        shutil.rmtree(dst)
    dst_root.mkdir(parents=True, exist_ok=True)

    use_symlinks = os.name != "nt"
    try:
        shutil.copytree(
            src,
            dst,
            ignore=lambda d, names: [n for n in names if n in CLONE_EXCLUDE],
            symlinks=use_symlinks,
            ignore_dangling_symlinks=True,
        )
    except shutil.Error as err:
        # On Windows, an open browser may lock Cookies/Network files.
        raise SystemExit(
            f"Failed to copy browser profile {src} (files may be locked by a running browser): {err}. "
            f"Close the browser or run `nblm-account login {c['nblm_profile']}`."
        )

    ls_path = src_root / "Local State"
    if ls_path.is_file():
        ls = json.loads(ls_path.read_text(encoding="utf-8", errors="replace"))
        keep: dict[str, Any] = {k: ls[k] for k in ("os_crypt",) if k in ls}
        info_cache = (ls.get("profile") or {}).get("info_cache") or {}
        keep["profile"] = {
            "info_cache": {"Default": info_cache.get(c["source_profile"], {})},
            "last_used": "Default",
        }
        (dst_root / "Local State").write_text(json.dumps(keep), encoding="utf-8")

    return {"cloned": str(src), "to": str(dst), "profile": c["nblm_profile"], "account": c.get("account")}


def cmd_clone(a: argparse.Namespace) -> None:
    prof = _arg_profile(a)
    c = cfg(prof)
    if a.source:
        c["source_profile"] = a.source
        c = acc.save_profile_cdp_settings(c["nblm_profile"], {"source_profile": a.source})
    out(_clone_profile(c))


def _launch_profile(c: dict[str, Any], *, headed: bool = False) -> dict[str, Any]:
    if alive(port=c["port"]):
        return {"status": "already-running", "profile": c["nblm_profile"], "port": c["port"]}
    if not (Path(c["user_data_dir"]) / "Default").exists():
        _clone_profile(c)

    args, run_env = build_launch_command(c, headed=headed)
    log_path = Path(c["log_file"])
    pid_path = Path(c["pid_file"])
    log_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.parent.mkdir(parents=True, exist_ok=True)

    with log_path.open("ab") as log:
        p = subprocess.Popen(
            args,
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            env=run_env,
            **popen_detached_kwargs(),
        )
    pid_path.write_text(str(p.pid), encoding="utf-8")
    for _ in range(40):
        if alive(port=c["port"]):
            break
        time.sleep(0.5)
    return {
        "status": "started" if alive(port=c["port"]) else "failed",
        "profile": c["nblm_profile"],
        "pid": p.pid,
        "port": c["port"],
        "mode": "headed" if headed else "headless",
        "gpu": c.get("gpu"),
    }


def cmd_launch(a: argparse.Namespace) -> None:
    prof = _arg_profile(a)
    c = cfg(prof)
    out(_launch_profile(c, headed=getattr(a, "headed", False)))


def cmd_gpu(a: argparse.Namespace) -> None:
    """Report which GPU the CDP Chrome renders with."""
    c = cfg(_arg_profile(a))
    if not alive(port=c["port"]):
        raise SystemExit(f"CDP Chrome not running on port {c['port']}")
    b = browser(port=c["port"])
    try:
        info = b.call("SystemInfo.getInfo")
    finally:
        b.close()
    g = info.get("gpu", {})
    devs = [
        {k: d.get(k) for k in ("vendorString", "deviceString", "driverVendor", "driverVersion")}
        for d in g.get("devices", [])
    ]
    feats = {
        k: v
        for k, v in (g.get("featureStatus") or {}).items()
        if k in ("gpu_compositing", "rasterization", "webgl", "vulkan", "webgpu")
    }
    renderer = None
    try:
        renderer = tab_eval(
            "(()=>{const g=document.createElement('canvas').getContext('webgl');"
            "const e=g&&g.getExtension('WEBGL_debug_renderer_info');"
            "return e?g.getParameter(e.UNMASKED_RENDERER_WEBGL):null})()",
            port=c["port"],
        )
    except Exception:
        pass
    out({"profile": c["nblm_profile"], "devices": devs, "features": feats, "webgl_renderer": renderer})


def _stop_profile(c: Mapping[str, Any]) -> None:
    if alive(port=c["port"]):
        try:
            b = browser(port=c["port"])
            b.call("Browser.close")
            b.close()
        except Exception:
            pass
    pidf = Path(c["pid_file"])
    if pidf.is_file():
        try:
            pid = int(pidf.read_text(encoding="utf-8").strip())
            terminate_pid(pid)
        except Exception:
            pass
        pidf.unlink(missing_ok=True)


def cmd_stop(a: argparse.Namespace | None) -> None:
    if a is not None and getattr(a, "all", False):
        stopped = []
        for prof in acc._existing_nblm_profile_names() or ["default"]:
            c = cfg(prof)
            _stop_profile(c)
            stopped.append(prof)
        out({"status": "stopped", "profiles": stopped})
        return
    prof = _arg_profile(a) if a is not None else None
    c = cfg(prof)
    _stop_profile(c)
    out({"status": "stopped", "profile": c["nblm_profile"], "port": c["port"]})


def login_state(match: str | None = None, *, port: int | None = None) -> dict:
    js = r"""(() => {
      const u = location.href;
      const acct = [...document.querySelectorAll('a[aria-label*="@"],[aria-label*="Google Account"]')]
          .map(e => e.getAttribute('aria-label')).join(' | ');
      return {url: u, title: document.title,
              logged_in: /^https:\/\/notebook(lm)?\.google\.com/.test(u) && !u.includes('accounts.google'),
              account_hint: acct.slice(0, 200)};
    })()"""
    return tab_eval(js, match, port=port)


def cmd_status(a: argparse.Namespace) -> None:
    c = cfg(_arg_profile(a))
    if not alive(port=c["port"]):
        out({
            "cdp": False,
            "profile": c["nblm_profile"],
            "port": c["port"],
            "hint": f"run: nblm-cdp launch --profile {c['nblm_profile']}",
        })
        return
    out({
        "cdp": True,
        "profile": c["nblm_profile"],
        "port": c["port"],
        "account": c.get("account"),
        "version": http_json("/json/version", port=c["port"]).get("Browser"),
        "notebooklm": login_state(port=c["port"]),
        "tabs": [{"title": t["title"], "url": t["url"]} for t in pages(port=c["port"])],
    })


def storage_path(c: Mapping[str, Any]) -> Path:
    if c.get("storage_path"):
        return Path(c["storage_path"])
    return acc.storage_state_path(str(c["nblm_profile"]))


def cmd_sync_auth(a: argparse.Namespace) -> None:
    prof = _arg_profile(a)
    c = cfg(prof)
    launched = False
    if not alive(port=c["port"]):
        _launch_profile(c, headed=False)
        launched = True
        time.sleep(4)
    try:
        find_tab(port=c["port"])  # make sure a NotebookLM tab exists (refreshes cookies)
        b = browser(port=c["port"])
        try:
            raw = b.call("Storage.getCookies")["cookies"]
        finally:
            b.close()
        cookies = []
        for ck in raw:
            d = ck["domain"].lstrip(".")
            if not any(d == x or d.endswith("." + x) for x in COOKIE_DOMAINS):
                continue
            cookies.append({
                "name": ck["name"],
                "value": ck["value"],
                "domain": ck["domain"],
                "path": ck["path"],
                "expires": ck.get("expires", -1) if not ck.get("session") else -1,
                "httpOnly": ck.get("httpOnly", False),
                "secure": ck.get("secure", False),
                "sameSite": ck.get("sameSite", "Lax"),
            })
        names = {x["name"] for x in cookies}
        if "SID" not in names:
            raise SystemExit(
                f"No SID cookie for profile '{c['nblm_profile']}' - profile is not logged in to Google. "
                f"Run `nblm-cdp launch --profile {c['nblm_profile']} --headed` (or `nblm-account login {c['nblm_profile']}`) and retry."
            )
        p = storage_path(c)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"cookies": cookies, "origins": []}, indent=1), encoding="utf-8")
        if os.name != "nt":
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
        out({
            "written": str(p),
            "profile": c["nblm_profile"],
            "cookies": len(cookies),
            "has_SID": True,
            "has_1PSIDTS": "__Secure-1PSIDTS" in names,
        })
    finally:
        if launched and not getattr(a, "keep", False):
            _stop_profile(c)  # free resources: Chrome only needed for the cookie export


def cmd_tabs(a: argparse.Namespace) -> None:
    c = cfg(_arg_profile(a))
    out([{"id": t["id"], "title": t["title"], "url": t["url"]} for t in pages(port=c["port"])])


def cmd_open(a: argparse.Namespace) -> None:
    c = cfg(_arg_profile(a))
    t = http_json(f"/json/new?{quote(a.url, safe='')}", method="PUT", port=c["port"])
    out({"id": t["id"], "url": a.url})


def cmd_eval(a: argparse.Namespace) -> None:
    c = cfg(_arg_profile(a))
    js = Path(a.js[1:]).read_text(encoding="utf-8") if a.js.startswith("@") else a.js
    out(tab_eval(js, a.tab, port=c["port"]))


def cmd_text(a: argparse.Namespace) -> None:
    c = cfg(_arg_profile(a))
    js = f"(document.querySelector({json.dumps(a.selector)})||document.body).innerText"
    txt = tab_eval(js, a.tab, port=c["port"]) or ""
    print(txt[: a.max])


def cmd_click(a: argparse.Namespace) -> None:
    c = cfg(_arg_profile(a))
    js = f"""(() => {{
      const want = {json.dumps(a.target)};
      let el = null;
      try {{ el = document.querySelector(want); }} catch (e) {{}}
      if (!el) el = [...document.querySelectorAll('button,a,[role=button],[role=tab],[role=menuitem],mat-option,span,div')]
          .find(e => (e.innerText||e.getAttribute('aria-label')||'').trim() === want)
        || [...document.querySelectorAll('button,a,[role=button],[role=tab],[role=menuitem]')]
          .find(e => (e.innerText||e.getAttribute('aria-label')||'').includes(want));
      if (!el) return {{clicked: false}};
      el.scrollIntoView({{block: 'center'}}); el.click();
      return {{clicked: true, tag: el.tagName, text: (el.innerText||'').slice(0, 80)}};
    }})()"""
    out(tab_eval(js, a.tab, port=c["port"]))


def cmd_type(a: argparse.Namespace) -> None:
    c = cfg(_arg_profile(a))
    t = find_tab(a.tab, port=c["port"])
    conn = CDP(t["webSocketDebuggerUrl"])
    try:
        if a.selector:
            conn.call(
                "Runtime.evaluate",
                {"expression": f"document.querySelector({json.dumps(a.selector)}).focus()"},
            )
        conn.call("Input.insertText", {"text": a.text})
        if a.enter:
            for typ in ("keyDown", "keyUp"):
                conn.call(
                    "Input.dispatchKeyEvent",
                    {"type": typ, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
                )
    finally:
        conn.close()
    out({"typed": len(a.text), "enter": a.enter})


def cmd_screenshot(a: argparse.Namespace) -> None:
    c = cfg(_arg_profile(a))
    t = find_tab(a.tab, port=c["port"])
    conn = CDP(t["webSocketDebuggerUrl"])
    try:
        data = conn.call("Page.captureScreenshot", {"format": "png"})["data"]
    finally:
        conn.close()
    Path(a.out).write_bytes(base64.b64decode(data))
    out({"saved": a.out})


def build_parser() -> argparse.ArgumentParser:
    prof_parent = argparse.ArgumentParser(add_help=False)
    prof_parent.add_argument("-p", "--profile", dest="_sub_profile", default=None, help="nblm profile name")

    ap = argparse.ArgumentParser(
        prog="nblm-cdp",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("-p", "--profile", dest="_top_profile", default=None, help="nblm profile name")
    sp = ap.add_subparsers(dest="cmd", required=True)

    s = sp.add_parser("config", parents=[prof_parent], help="show / set config (key=value)")
    s.add_argument("--set", nargs="*")
    s.set_defaults(f=cmd_config)

    s = sp.add_parser("list-profiles", parents=[prof_parent], help="list Chromium-family browser profiles")
    s.add_argument("filter", nargs="?")
    s.add_argument("--browser", choices=("chrome", "edge", "brave", "chromium", "all"), default=None)
    s.set_defaults(f=cmd_list_profiles)

    s = sp.add_parser("clone-profile", parents=[prof_parent], help="copy source browser profile into CDP user-data-dir")
    s.add_argument("--source")
    s.set_defaults(f=cmd_clone)

    s = sp.add_parser("launch", parents=[prof_parent], help="start CDP browser (headless by default)")
    s.add_argument("--headed", action="store_true", help="show window (for manual login)")
    s.add_argument("--headless", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(f=cmd_launch)

    s = sp.add_parser("gpu", parents=[prof_parent], help="show GPU used by CDP browser")
    s.set_defaults(f=cmd_gpu)

    s = sp.add_parser("stop", parents=[prof_parent], help="close CDP browser")
    s.add_argument("--all", action="store_true", help="stop CDP browsers for all profiles")
    s.set_defaults(f=cmd_stop)

    s = sp.add_parser("status", parents=[prof_parent], help="CDP + login status")
    s.set_defaults(f=cmd_status)

    s = sp.add_parser("sync-auth", parents=[prof_parent], help="export Google cookies -> per-profile storage_state.json")
    s.add_argument("--keep", action="store_true", help="keep browser running if sync launched it")
    s.add_argument("--headless", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(f=cmd_sync_auth)

    s = sp.add_parser("tabs", parents=[prof_parent])
    s.set_defaults(f=cmd_tabs)

    s = sp.add_parser("open", parents=[prof_parent])
    s.add_argument("url")
    s.set_defaults(f=cmd_open)

    s = sp.add_parser("eval", parents=[prof_parent], help="run JS in NotebookLM tab (or @file.js)")
    s.add_argument("js")
    s.add_argument("--tab")
    s.set_defaults(f=cmd_eval)

    s = sp.add_parser("text", parents=[prof_parent], help="innerText of page/selector")
    s.add_argument("--selector", default="body")
    s.add_argument("--max", type=int, default=20000)
    s.add_argument("--tab")
    s.set_defaults(f=cmd_text)

    s = sp.add_parser("click", parents=[prof_parent], help="click by CSS selector or visible text")
    s.add_argument("target")
    s.add_argument("--tab")
    s.set_defaults(f=cmd_click)

    s = sp.add_parser("type", parents=[prof_parent], help="insert text (optionally into selector, press Enter)")
    s.add_argument("text")
    s.add_argument("--selector")
    s.add_argument("--enter", action="store_true")
    s.add_argument("--tab")
    s.set_defaults(f=cmd_type)

    s = sp.add_parser("screenshot", parents=[prof_parent])
    s.add_argument("out")
    s.add_argument("--tab")
    s.set_defaults(f=cmd_screenshot)

    return ap


def main(argv: list[str] | None = None) -> None:
    ap = build_parser()
    a = ap.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
