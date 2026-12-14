#!/usr/bin/env python3
"""NotebookLM CDP bridge.

Drives a dedicated Chrome instance (cloned from a real Chrome profile) over the
Chrome DevTools Protocol, so the agent can:
  * reuse the Google login of a given Chrome profile (no password handling),
  * export the Google cookies to notebooklm-py's storage_state.json (sync-auth),
  * fall back to raw DOM automation of notebooklm.google.com (eval/text/click/
    type/screenshot) for anything the RPC engine does not cover.

Chrome >= 136 refuses --remote-debugging-port on the default user-data-dir, so
the source profile is copied once into ~/.notebooklm/chrome-cdp/Default.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websocket  # websocket-client

HOME = Path(os.environ.get("NOTEBOOKLM_HOME", Path.home() / ".notebooklm"))
CFG_FILE = HOME / "cdp_config.json"
DEFAULTS = {
    "source_user_data_dir": str(Path.home() / ".config/google-chrome"),
    "source_profile": "Default",
    "account": "",
    "user_data_dir": str(HOME / "chrome-cdp"),
    "port": 9333,
    "chrome": shutil.which("google-chrome") or "google-chrome",
    "nblm_profile": "default",
    "gpu": "nvidia",  # nvidia | auto | none
}
NB_URL = "https://notebooklm.google.com/"
COOKIE_DOMAINS = ("google.com", "googleusercontent.com", "youtube.com", "google.com.vn")
CLONE_EXCLUDE = {
    "Cache", "Code Cache", "GPUCache", "Service Worker", "DawnCache", "DawnGraphiteCache",
    "DawnWebGPUCache", "GrShaderCache", "ShaderCache", "Media Cache", "blob_storage",
    "File System", "IndexedDB", "optimization_guide_model_store", "Download Service",
    "SingletonLock", "SingletonCookie", "SingletonSocket", "LOCK",
}


# ----------------------------------------------------------------- config ---
def auto_detect_profile(source_dir: Path) -> tuple[str, str]:
    """Pick Default if signed in, else the first Chrome profile with a Google email."""
    ls_path = source_dir / "Local State"
    if not ls_path.exists():
        return "Default", ""
    try:
        info = json.loads(ls_path.read_text()).get("profile", {}).get("info_cache", {})
    except Exception:
        return "Default", ""
    default_email = (info.get("Default") or {}).get("user_name") or ""
    if default_email:
        return "Default", default_email
    for prof_dir, meta in info.items():
        email = (meta or {}).get("user_name") or ""
        if email:
            return prof_dir, email
    return "Default", ""


def cfg() -> dict:
    c = dict(DEFAULTS)
    if CFG_FILE.exists():
        c.update(json.loads(CFG_FILE.read_text()))
    else:
        prof, email = auto_detect_profile(Path(c["source_user_data_dir"]))
        c["source_profile"] = prof
        c["account"] = email
    return c


def save_cfg(c: dict) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    CFG_FILE.write_text(json.dumps(c, indent=2, ensure_ascii=False))


def out(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


# -------------------------------------------------------------------- CDP ---
def http_json(path: str, method: str = "GET"):
    c = cfg()
    req = urllib.request.Request(f"http://127.0.0.1:{c['port']}{path}", method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode() or "null")


def alive() -> bool:
    try:
        http_json("/json/version")
        return True
    except Exception:
        return False


class CDP:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=60, suppress_origin=True)
        self.i = 0

    def call(self, method: str, params: dict | None = None, session: str | None = None):
        self.i += 1
        msg = {"id": self.i, "method": method, "params": params or {}}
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


def browser() -> CDP:
    return CDP(http_json("/json/version")["webSocketDebuggerUrl"])


def pages():
    return [t for t in http_json("/json/list") if t.get("type") == "page"]


NB_HOSTS = ("notebooklm.google.com", "notebook.google.com")


def find_tab(match: str | None = None, create: bool = True):
    wants = (match,) if match else NB_HOSTS
    for t in pages():
        if any(w in t.get("url", "") for w in wants):
            return t
    match = match or NB_HOSTS[0]
    if not create:
        raise SystemExit(f"No tab matching {match!r}")
    url = match if match.startswith("http") else NB_URL
    from urllib.parse import quote
    t = http_json(f"/json/new?{quote(url, safe='')}", method="PUT")
    time.sleep(3)
    return t


def tab_eval(js: str, match: str | None = None, await_promise: bool = True):
    t = find_tab(match)
    c = CDP(t["webSocketDebuggerUrl"])
    try:
        r = c.call("Runtime.evaluate", {"expression": js, "returnByValue": True,
                                         "awaitPromise": await_promise})
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"].get("text") or r["exceptionDetails"])
        return r.get("result", {}).get("value")
    finally:
        c.close()


# --------------------------------------------------------------- commands ---
def cmd_config(a):
    c = cfg()
    for kv in a.set or []:
        k, v = kv.split("=", 1)
        c[k] = int(v) if k == "port" else v
    save_cfg(c)
    out(c)


def cmd_list_profiles(a):
    c = cfg()
    ls = json.loads((Path(c["source_user_data_dir"]) / "Local State").read_text())
    rows = [{"dir": k, "email": v.get("user_name"), "name": v.get("name")}
            for k, v in ls["profile"]["info_cache"].items()]
    if a.filter:
        rows = [r for r in rows if a.filter.lower() in json.dumps(r, ensure_ascii=False).lower()]
    out(rows)


def cmd_clone(a):
    c = cfg()
    if a.source:
        c["source_profile"] = a.source
        save_cfg(c)
    if alive():
        raise SystemExit("CDP Chrome is running - run `stop` first.")
    src = Path(c["source_user_data_dir"]) / c["source_profile"]
    dst_root = Path(c["user_data_dir"])
    dst = dst_root / "Default"
    if not src.is_dir():
        raise SystemExit(f"Source profile not found: {src}")
    if dst.exists():
        shutil.rmtree(dst)
    dst_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, ignore=lambda d, names: [n for n in names if n in CLONE_EXCLUDE],
                    symlinks=True, ignore_dangling_symlinks=True)
    # Minimal Local State: keeps the os_crypt key section so cookies decrypt.
    ls = json.loads((Path(c["source_user_data_dir"]) / "Local State").read_text())
    keep = {k: ls[k] for k in ("os_crypt",) if k in ls}
    keep["profile"] = {"info_cache": {"Default": ls["profile"]["info_cache"].get(c["source_profile"], {})},
                       "last_used": "Default"}
    (dst_root / "Local State").write_text(json.dumps(keep))
    out({"cloned": str(src), "to": str(dst), "account": c.get("account")})


GPU_FLAGS = ["--ignore-gpu-blocklist", "--enable-gpu-rasterization", "--enable-zero-copy",
             "--use-gl=angle", "--use-angle=vulkan",
             "--enable-features=Vulkan,VulkanFromANGLE,DefaultANGLEVulkan,CanvasOopRasterization"]
NVIDIA_ENV = {"__NV_PRIME_RENDER_OFFLOAD": "1", "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
              "__VK_LAYER_NV_optimus": "NVIDIA_only", "DRI_PRIME": "1",
              "VK_ICD_FILENAMES": "/usr/share/vulkan/icd.d/nvidia_icd.json"}


def cmd_launch(a):
    c = cfg()
    if alive():
        out({"status": "already-running", "port": c["port"]})
        return
    if not (Path(c["user_data_dir"]) / "Default").exists():
        cmd_clone(argparse.Namespace(source=None))
    headed = getattr(a, "headed", False)
    args = [c["chrome"], f"--remote-debugging-port={c['port']}", "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={c['user_data_dir']}", "--profile-directory=Default",
            "--no-first-run", "--no-default-browser-check", "--password-store=gnome-libsecret",
            "--remote-allow-origins=http://127.0.0.1", "--disable-background-networking",
            "--disable-notifications", "--mute-audio"]
    env = dict(os.environ)
    if c.get("gpu", "nvidia") != "none":
        args += GPU_FLAGS
        if c.get("gpu") == "nvidia":
            env.update({k: v for k, v in NVIDIA_ENV.items()
                        if k != "VK_ICD_FILENAMES" or Path(v).exists()})
    if not headed:
        # Background mode: no window, no taskbar entry, GPU still used for rendering.
        args += ["--headless=new", "--window-size=1400,1000", "--hide-scrollbars"]
    args.append(NB_URL)
    HOME.mkdir(parents=True, exist_ok=True)
    log = open(HOME / "chrome-cdp.log", "ab")
    p = subprocess.Popen(args, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                         env=env, start_new_session=True)
    (HOME / "chrome-cdp.pid").write_text(str(p.pid))
    for _ in range(40):
        if alive():
            break
        time.sleep(0.5)
    out({"status": "started" if alive() else "failed", "pid": p.pid, "port": c["port"],
         "mode": "headed" if headed else "headless", "gpu": c.get("gpu")})


def cmd_gpu(a):
    """Report which GPU the CDP Chrome renders with."""
    if not alive():
        raise SystemExit("CDP Chrome not running")
    b = browser()
    try:
        info = b.call("SystemInfo.getInfo")
    finally:
        b.close()
    g = info.get("gpu", {})
    devs = [{k: d.get(k) for k in ("vendorString", "deviceString", "driverVendor", "driverVersion")}
            for d in g.get("devices", [])]
    feats = {k: v for k, v in (g.get("featureStatus") or {}).items()
             if k in ("gpu_compositing", "rasterization", "webgl", "vulkan", "webgpu")}
    renderer = None
    try:
        renderer = tab_eval("(()=>{const g=document.createElement('canvas').getContext('webgl');"
                            "const e=g&&g.getExtension('WEBGL_debug_renderer_info');"
                            "return e?g.getParameter(e.UNMASKED_RENDERER_WEBGL):null})()")
    except Exception:
        pass
    out({"devices": devs, "features": feats, "webgl_renderer": renderer})


def cmd_stop(a):
    if alive():
        try:
            b = browser()
            b.call("Browser.close")
        except Exception:
            pass
    pidf = HOME / "chrome-cdp.pid"
    if pidf.exists():
        try:
            os.killpg(int(pidf.read_text()), signal.SIGTERM)
        except Exception:
            pass
        pidf.unlink(missing_ok=True)
    out({"status": "stopped"})


def login_state(match=None) -> dict:
    js = r"""(() => {
      const u = location.href;
      const acct = [...document.querySelectorAll('a[aria-label*="@"],[aria-label*="Google Account"]')]
          .map(e => e.getAttribute('aria-label')).join(' | ');
      return {url: u, title: document.title,
              logged_in: /^https:\/\/notebook(lm)?\.google\.com/.test(u) && !u.includes('accounts.google'),
              account_hint: acct.slice(0, 200)};
    })()"""
    return tab_eval(js, match)


def cmd_status(a):
    c = cfg()
    if not alive():
        out({"cdp": False, "port": c["port"], "hint": "run: nblm-cdp launch"})
        return
    out({"cdp": True, "port": c["port"], "account": c.get("account"),
         "version": http_json("/json/version").get("Browser"),
         "notebooklm": login_state(), "tabs": [{"title": t["title"], "url": t["url"]} for t in pages()]})


def storage_path(c) -> Path:
    return HOME / "profiles" / c["nblm_profile"] / "storage_state.json"


def cmd_sync_auth(a):
    c = cfg()
    launched = False
    if not alive():
        cmd_launch(argparse.Namespace(headed=False))
        launched = True
        time.sleep(4)
    find_tab()  # make sure a NotebookLM tab exists (refreshes cookies)
    b = browser()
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
            "name": ck["name"], "value": ck["value"], "domain": ck["domain"], "path": ck["path"],
            "expires": ck.get("expires", -1) if not ck.get("session") else -1,
            "httpOnly": ck.get("httpOnly", False), "secure": ck.get("secure", False),
            "sameSite": ck.get("sameSite", "Lax"),
        })
    names = {x["name"] for x in cookies}
    if "SID" not in names:
        raise SystemExit("No SID cookie - profile is not logged in to Google. "
                         "Run `nblm-cdp launch` (headed) and log in, then retry.")
    p = storage_path(c)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"cookies": cookies, "origins": []}, indent=1))
    os.chmod(p, 0o600)
    out({"written": str(p), "cookies": len(cookies), "has_SID": True,
         "has_1PSIDTS": "__Secure-1PSIDTS" in names})
    if launched and not a.keep:
        cmd_stop(None)  # free resources: Chrome only needed for the cookie export


def cmd_tabs(a):
    out([{"id": t["id"], "title": t["title"], "url": t["url"]} for t in pages()])


def cmd_open(a):
    from urllib.parse import quote
    t = http_json(f"/json/new?{quote(a.url, safe='')}", method="PUT")
    out({"id": t["id"], "url": a.url})


def cmd_eval(a):
    js = Path(a.js[1:]).read_text() if a.js.startswith("@") else a.js
    out(tab_eval(js, a.tab))


def cmd_text(a):
    js = f"(document.querySelector({json.dumps(a.selector)})||document.body).innerText"
    txt = tab_eval(js, a.tab) or ""
    print(txt[: a.max])


def cmd_click(a):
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
    out(tab_eval(js, a.tab))


def cmd_type(a):
    t = find_tab(a.tab)
    c = CDP(t["webSocketDebuggerUrl"])
    try:
        if a.selector:
            c.call("Runtime.evaluate", {"expression":
                   f"document.querySelector({json.dumps(a.selector)}).focus()"})
        c.call("Input.insertText", {"text": a.text})
        if a.enter:
            for typ in ("keyDown", "keyUp"):
                c.call("Input.dispatchKeyEvent", {"type": typ, "key": "Enter", "code": "Enter",
                                                   "windowsVirtualKeyCode": 13})
    finally:
        c.close()
    out({"typed": len(a.text), "enter": a.enter})


def cmd_screenshot(a):
    t = find_tab(a.tab)
    c = CDP(t["webSocketDebuggerUrl"])
    try:
        data = c.call("Page.captureScreenshot", {"format": "png"})["data"]
    finally:
        c.close()
    Path(a.out).write_bytes(base64.b64decode(data))
    out({"saved": a.out})


def main():
    ap = argparse.ArgumentParser(prog="nblm-cdp", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("config", help="show / set config (key=value)"); s.add_argument("--set", nargs="*"); s.set_defaults(f=cmd_config)
    s = sp.add_parser("list-profiles", help="list Chrome profiles"); s.add_argument("filter", nargs="?"); s.set_defaults(f=cmd_list_profiles)
    s = sp.add_parser("clone-profile", help="copy source Chrome profile into CDP user-data-dir"); s.add_argument("--source"); s.set_defaults(f=cmd_clone)
    s = sp.add_parser("launch", help="start CDP Chrome (headless+GPU by default)"); s.add_argument("--headed", action="store_true", help="show window (for manual login)"); s.add_argument("--headless", action="store_true", help=argparse.SUPPRESS); s.set_defaults(f=cmd_launch)
    s = sp.add_parser("gpu", help="show GPU used by CDP Chrome"); s.set_defaults(f=cmd_gpu)
    s = sp.add_parser("stop", help="close CDP Chrome"); s.set_defaults(f=cmd_stop)
    s = sp.add_parser("status", help="CDP + login status"); s.set_defaults(f=cmd_status)
    s = sp.add_parser("sync-auth", help="export Google cookies -> notebooklm-py storage_state.json"); s.add_argument("--keep", action="store_true", help="keep Chrome running if sync launched it"); s.add_argument("--headless", action="store_true", help=argparse.SUPPRESS); s.set_defaults(f=cmd_sync_auth)
    s = sp.add_parser("tabs"); s.set_defaults(f=cmd_tabs)
    s = sp.add_parser("open"); s.add_argument("url"); s.set_defaults(f=cmd_open)
    s = sp.add_parser("eval", help="run JS in NotebookLM tab (or @file.js)"); s.add_argument("js"); s.add_argument("--tab"); s.set_defaults(f=cmd_eval)
    s = sp.add_parser("text", help="innerText of page/selector"); s.add_argument("--selector", default="body"); s.add_argument("--max", type=int, default=20000); s.add_argument("--tab"); s.set_defaults(f=cmd_text)
    s = sp.add_parser("click", help="click by CSS selector or visible text"); s.add_argument("target"); s.add_argument("--tab"); s.set_defaults(f=cmd_click)
    s = sp.add_parser("type", help="insert text (optionally into selector, press Enter)"); s.add_argument("text"); s.add_argument("--selector"); s.add_argument("--enter", action="store_true"); s.add_argument("--tab"); s.set_defaults(f=cmd_type)
    s = sp.add_parser("screenshot"); s.add_argument("out"); s.add_argument("--tab"); s.set_defaults(f=cmd_screenshot)
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
