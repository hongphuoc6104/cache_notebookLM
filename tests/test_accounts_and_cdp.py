from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = REPO_ROOT / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

import nblm_accounts as acc  # noqa: E402
import nblm_cdp as cdp  # noqa: E402


def _addr(local: str, domain: str = "example.invalid") -> str:
    return local + chr(64) + domain


def _write_fake_storage_state(nb_home: Path, profile: str, authenticated: bool = True) -> Path:
    p = nb_home / "profiles" / profile / "storage_state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    cookies = []
    if authenticated:
        cookies.append(
            {
                "name": "SID",
                "value": "FAKE_TEST_COOKIE_DO_NOT_USE",
                "domain": ".google.com",
                "path": "/",
            }
        )
    p.write_text(json.dumps({"cookies": cookies, "origins": []}), encoding="utf-8")
    return p


def _write_fake_browser_dir(base_dir: Path, profiles: dict[str, dict]) -> Path:
    base_dir.mkdir(parents=True, exist_ok=True)
    info_cache = {}
    for prof_dir, meta in profiles.items():
        pdir = base_dir / prof_dir
        pdir.mkdir(parents=True, exist_ok=True)
        info_cache[prof_dir] = {
            "name": meta.get("name", prof_dir),
            "user_name": meta.get("user_name", ""),
        }
        if "preferences_email" in meta:
            (pdir / "Preferences").write_text(
                json.dumps({"account_info": [{"email": meta["preferences_email"]}]}),
                encoding="utf-8",
            )
    (base_dir / "Local State").write_text(
        json.dumps({"profile": {"info_cache": info_cache}, "os_crypt": {"encrypted_key": "FAKE"}}),
        encoding="utf-8",
    )
    return base_dir


class AccountsPlatformBranchTests(unittest.TestCase):
    def test_normalize_platform(self):
        self.assertEqual(acc.normalize_platform("linux"), "linux")
        self.assertEqual(acc.normalize_platform("darwin"), "darwin")
        self.assertEqual(acc.normalize_platform("macOS"), "darwin")
        self.assertEqual(acc.normalize_platform("win32"), "windows")
        self.assertEqual(acc.normalize_platform("nt"), "windows")
        self.assertEqual(acc.normalize_platform("msys"), "windows")
        self.assertEqual(acc.normalize_platform("cygwin"), "windows")

    def test_browser_user_data_dirs_linux_macos_windows(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            xdg = Path(td) / "xdg"

            linux_dirs = acc.browser_user_data_dirs(
                platform_name="linux", env={"XDG_CONFIG_HOME": str(xdg)}, home=home
            )
            self.assertEqual(linux_dirs["chrome"][0], xdg / "google-chrome")
            self.assertEqual(linux_dirs["edge"][0], xdg / "microsoft-edge")
            self.assertEqual(linux_dirs["brave"][0], xdg / "BraveSoftware" / "Brave-Browser")
            self.assertEqual(linux_dirs["chromium"][0], xdg / "chromium")

            mac_dirs = acc.browser_user_data_dirs(platform_name="darwin", env={}, home=home)
            app_sup = home / "Library" / "Application Support"
            self.assertEqual(mac_dirs["chrome"][0], app_sup / "Google" / "Chrome")
            self.assertEqual(mac_dirs["edge"][0], app_sup / "Microsoft Edge")
            self.assertEqual(mac_dirs["brave"][0], app_sup / "BraveSoftware" / "Brave-Browser")
            self.assertEqual(mac_dirs["chromium"][0], app_sup / "Chromium")

            local_app = Path(td) / "LocalAppData"
            win_dirs = acc.browser_user_data_dirs(
                platform_name="win32", env={"LOCALAPPDATA": str(local_app)}, home=home
            )
            self.assertEqual(win_dirs["chrome"][0], local_app / "Google" / "Chrome" / "User Data")
            self.assertEqual(win_dirs["edge"][0], local_app / "Microsoft" / "Edge" / "User Data")
            self.assertEqual(
                win_dirs["brave"][0], local_app / "BraveSoftware" / "Brave-Browser" / "User Data"
            )
            self.assertEqual(win_dirs["chromium"][0], local_app / "Chromium" / "User Data")

    def test_find_browser_binary_across_oses(self):
        mac_bin = acc.find_browser_binary(
            "edge",
            platform_name="darwin",
            env={},
            home="/Users/tester",
            which_fn=lambda _: None,
            exists_fn=lambda p: p.endswith("Microsoft Edge"),
        )
        self.assertEqual(mac_bin, "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")

        win_bin = acc.find_browser_binary(
            "chrome",
            platform_name="win32",
            env={"PROGRAMFILES": "/fake/pf", "LOCALAPPDATA": "/fake/local"},
            home="/fake/home",
            which_fn=lambda _: None,
            exists_fn=lambda p: p.endswith("msedge.exe"),
            fallback_any=True,
        )
        self.assertIsNotNone(win_bin)
        self.assertTrue(win_bin.endswith("msedge.exe"))

        linux_bin = acc.find_browser_binary(
            "brave",
            platform_name="linux",
            env={},
            home="/home/tester",
            which_fn=lambda cmd: "/usr/bin/brave-browser" if cmd == "brave-browser" else None,
            exists_fn=lambda _: False,
        )
        self.assertEqual(linux_bin, "/usr/bin/brave-browser")

    def test_venv_python_posix_and_windows(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            posix_py = root / ".venv" / "bin" / "python"
            win_py = root / ".venv" / "Scripts" / "python.exe"
            posix_py.parent.mkdir(parents=True)
            win_py.parent.mkdir(parents=True)
            posix_py.write_text("", encoding="utf-8")
            win_py.write_text("", encoding="utf-8")

            self.assertEqual(acc.venv_python(root, "linux"), posix_py)
            self.assertEqual(acc.venv_python(root, "darwin"), posix_py)
            self.assertEqual(acc.venv_python(root, "win32"), win_py)


class AccountsDiscoveryAndPrecedenceTests(unittest.TestCase):
    def test_resolve_profile_precedence_and_binding(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            nb_home = base / ".notebooklm"
            env = {"NOTEBOOKLM_HOME": str(nb_home)}

            # 4. Fallback to "default"
            proj_dir = base / "workspace with spaces " / "subdir"
            proj_dir.mkdir(parents=True)
            self.assertEqual(acc.resolve_profile(proj_dir, env=env), "default")

            # 3. ~/.notebooklm/accounts.json default
            acc.set_default("global-prof", env=env)
            if os.name != "nt":
                mode = stat.S_IMODE((nb_home / "accounts.json").stat().st_mode)
                self.assertEqual(mode, 0o600)
            self.assertEqual(acc.resolve_profile(proj_dir, env=env), "global-prof")

            # 2. Nearest project .notebooklm.json
            proj_root = base / "workspace with spaces "
            (proj_root / ".notebooklm.json").write_text(
                json.dumps({"project": "demo", "notebooks": {}}), encoding="utf-8"
            )
            acc.bind_project(proj_root, "proj-prof")
            saved_cfg = json.loads((proj_root / ".notebooklm.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_cfg["project"], "demo")
            self.assertEqual(saved_cfg["account"], {"profile": "proj-prof"})
            self.assertNotIn("email", json.dumps(saved_cfg))
            self.assertEqual(acc.resolve_profile(proj_dir, env=env), "proj-prof")

            # 1. env NBLM_PROFILE wins over everything
            env_with_override = {**env, "NBLM_PROFILE": "env-prof"}
            self.assertEqual(acc.resolve_profile(proj_dir, env=env_with_override), "env-prof")

    def test_discover_nblm_and_browsers_never_exposes_cookies(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            nb_home = base / "nbhome"
            fake_home = base / "home"
            xdg = base / "xdg"

            _write_fake_storage_state(nb_home, "default", authenticated=True)
            _write_fake_storage_state(nb_home, "work", authenticated=False)
            acc.save_accounts_registry(
                {
                    "version": 1,
                    "default": "default",
                    "profiles": {
                        "default": {"email": _addr("alpha"), "browser": "chrome", "browser_profile": "Default"},
                        "work": {"email": _addr("work")},
                    },
                },
                env={"NOTEBOOKLM_HOME": str(nb_home)},
            )

            _write_fake_browser_dir(
                xdg / "google-chrome",
                {
                    "Default": {"user_name": _addr("alpha")},
                    "WorkSlot": {"user_name": "", "preferences_email": _addr("prefs")},
                    "NoEmailSlot": {"user_name": ""},
                },
            )
            _write_fake_browser_dir(
                xdg / "microsoft-edge",
                {
                    "Default": {"user_name": _addr("edgeuser")},
                    "DupSlot": {"user_name": _addr("prefs")},
                },
            )

            env = {"NOTEBOOKLM_HOME": str(nb_home), "XDG_CONFIG_HOME": str(xdg)}
            items = acc.discover(include_browsers=True, platform_name="linux", env=env, home=fake_home)
            serialized = json.dumps(items)
            self.assertNotIn("FAKE_TEST_COOKIE_DO_NOT_USE", serialized)
            self.assertNotIn("NoEmailSlot", serialized)

            expected_keys = {
                "id",
                "source",
                "sources",
                "browser_profile",
                "email",
                "nblm_profile",
                "authenticated",
                "label",
            }
            for it in items:
                self.assertEqual(set(it.keys()), expected_keys)
                self.assertTrue(it["label"])

            # Authenticated nblm profiles come first; chrome:Default merged into nblm:default;
            # chrome:WorkSlot and edge:DupSlot (same email) merged into one row with sources=['chrome', 'edge'].
            self.assertEqual(items[0]["id"], "nblm:default")
            self.assertTrue(items[0]["authenticated"])
            self.assertEqual(items[0]["sources"], ["nblm-profile", "chrome"])
            self.assertEqual(items[1]["id"], "nblm:work")
            self.assertFalse(items[1]["authenticated"])

            by_id = {it["id"]: it for it in items}
            self.assertNotIn("chrome:Default", by_id)
            self.assertEqual(by_id["chrome:WorkSlot"]["email"], _addr("prefs"))
            self.assertEqual(by_id["chrome:WorkSlot"]["sources"], ["chrome", "edge"])
            self.assertIsNone(by_id["chrome:WorkSlot"]["nblm_profile"])
            self.assertEqual(by_id["edge:Default"]["source"], "edge")

            # Raw un-deduped mode (--all / dedupe=False) preserves separate rows while still skipping emailless profiles
            raw_items = acc.discover(
                include_browsers=True, dedupe=False, platform_name="linux", env=env, home=fake_home
            )
            raw_by_id = {it["id"]: it for it in raw_items}
            self.assertIn("nblm:default", raw_by_id)
            self.assertIn("chrome:Default", raw_by_id)
            self.assertEqual(raw_by_id["chrome:Default"]["nblm_profile"], "default")
            self.assertNotIn("chrome:NoEmailSlot", raw_by_id)

    def test_cdp_settings_per_profile_isolation_and_os_gpu(self):
        with tempfile.TemporaryDirectory() as td:
            nb_home = Path(td) / "nbhome"
            env = {"NOTEBOOKLM_HOME": str(nb_home)}

            c_def = acc.cdp_settings("default", platform_name="linux", env=env, home=td)
            c_b1 = acc.cdp_settings("backup1", platform_name="linux", env=env, home=td)
            c_b2 = acc.cdp_settings("backup2", platform_name="darwin", env=env, home=td)
            c_b3 = acc.cdp_settings("backup3", platform_name="win32", env=env, home=td)

            self.assertEqual(c_def["port"], 9333)
            self.assertNotEqual(c_b1["port"], 9333)
            self.assertNotEqual(c_b2["port"], 9333)
            self.assertNotEqual(c_b1["user_data_dir"], c_def["user_data_dir"])
            self.assertNotEqual(c_b1["pid_file"], c_def["pid_file"])
            self.assertEqual(c_b2["gpu"], "none")
            self.assertEqual(c_b3["gpu"], "none")

    def test_cli_needs_selection_exits_3(self):
        with tempfile.TemporaryDirectory() as td:
            nb_home = Path(td) / "nbhome"
            _write_fake_storage_state(nb_home, "default", authenticated=True)
            _write_fake_storage_state(nb_home, "second", authenticated=True)

            env = {**os.environ, "NOTEBOOKLM_HOME": str(nb_home)}
            env.pop("NBLM_PROFILE", None)
            r = subprocess.run(
                [sys.executable, str(BIN_DIR / "nblm_accounts.py"), "use", "--json"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(r.returncode, 3, msg=f"stdout={r.stdout} stderr={r.stderr}")
            payload = json.loads(r.stdout)
            self.assertTrue(payload["needs_selection"])
            self.assertEqual(len(payload["candidates"]), 2)
            self.assertTrue(all(c.get("label") and c.get("sources") for c in payload["candidates"]))


class CdpCrossOsHelperTests(unittest.TestCase):
    def test_build_launch_command_os_branches(self):
        cfg_sample = {
            "chrome": "/usr/bin/google-chrome",
            "port": 9340,
            "user_data_dir": "/tmp/cdp-prof",
            "gpu": "nvidia",
        }
        linux_args, linux_env = cdp.build_launch_command(
            cfg_sample, headed=False, platform_name="linux", env={}, vk_icd_exists=True
        )
        self.assertIn("--password-store=gnome-libsecret", linux_args)
        self.assertIn("--headless=new", linux_args)
        self.assertIn("--use-angle=vulkan", linux_args)
        self.assertEqual(linux_env.get("__NV_PRIME_RENDER_OFFLOAD"), "1")
        self.assertIn("VK_ICD_FILENAMES", linux_env)

        mac_args, mac_env = cdp.build_launch_command(
            cfg_sample, headed=True, platform_name="darwin", env={}
        )
        self.assertNotIn("--password-store=gnome-libsecret", mac_args)
        self.assertNotIn("--use-angle=vulkan", mac_args)
        self.assertNotIn("--headless=new", mac_args)
        self.assertNotIn("__NV_PRIME_RENDER_OFFLOAD", mac_env)

        win_args, win_env = cdp.build_launch_command(
            cfg_sample, headed=False, platform_name="win32", env={}
        )
        self.assertNotIn("--password-store=gnome-libsecret", win_args)
        self.assertIn("--headless=new", win_args)
        self.assertNotIn("__NV_PRIME_RENDER_OFFLOAD", win_env)

    def test_popen_detached_kwargs_and_terminate_pid(self):
        self.assertEqual(cdp.popen_detached_kwargs("linux"), {"start_new_session": True})
        self.assertEqual(cdp.popen_detached_kwargs("darwin"), {"start_new_session": True})
        win_kw = cdp.popen_detached_kwargs("win32")
        self.assertIn("creationflags", win_kw)
        self.assertTrue(win_kw["creationflags"] > 0)

        with mock.patch.object(subprocess, "run") as m_run:
            m_run.return_value = subprocess.CompletedProcess(["taskkill"], 0, "", "")
            self.assertTrue(cdp.terminate_pid(12345, platform_name="win32"))
            m_run.assert_called_once()
            self.assertEqual(m_run.call_args[0][0][0], "taskkill")


if __name__ == "__main__":
    unittest.main()
