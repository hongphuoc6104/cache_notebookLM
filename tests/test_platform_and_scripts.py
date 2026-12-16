from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = REPO_ROOT / "bin"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(BIN_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import bootstrap_project  # noqa: E402
import doctor  # noqa: E402
import install as installer  # noqa: E402
import nblm_wrap as wrap  # noqa: E402
import setup_account  # noqa: E402


class NblmWrapTests(unittest.TestCase):
    def test_inspect_cli_args_distinguishes_root_and_subcommand_p(self):
        # Subcommand `-p` (e.g., `share add ... -p viewer`) must NOT be mistaken for root `-p <profile>`
        argv_sub = ["share", "add", "nb123", "user" + chr(64) + "example.invalid", "-p", "viewer"]
        info_sub = wrap.inspect_cli_args(argv_sub)
        self.assertFalse(info_sub["has_explicit_target"])
        self.assertEqual(
            wrap.build_notebooklm_argv(argv_sub, "proj-prof"),
            ["-p", "proj-prof", *argv_sub],
        )

        # Root `-p` or `--profile` or `--storage` IS respected
        self.assertEqual(
            wrap.build_notebooklm_argv(["-p", "explicit", "list"], "proj-prof"),
            ["-p", "explicit", "list"],
        )
        self.assertEqual(
            wrap.build_notebooklm_argv(["--profile=explicit", "list"], "proj-prof"),
            ["--profile=explicit", "list"],
        )
        self.assertEqual(
            wrap.build_notebooklm_argv(["--storage", "/tmp/s.json", "list"], "proj-prof"),
            ["--storage", "/tmp/s.json", "list"],
        )
        self.assertEqual(
            wrap.build_notebooklm_argv(["--help"], "proj-prof"),
            ["--help"],
        )

    def test_run_wrapped_retries_once_on_auth_error(self):
        calls: list[list[str]] = []
        synced: list[str] = []

        def fake_runner(cmd: list[str], stdin_data: bytes | None):
            calls.append(cmd)
            if len(calls) == 1:
                return subprocess.CompletedProcess(cmd, 1, b"", b"HTTP 401 Unauthorized cookie expired")
            return subprocess.CompletedProcess(cmd, 0, b'{"notebooks": []}\n', b"")

        rc = wrap.run_wrapped(
            ["list", "--json"],
            resolve_fn=lambda _cwd: "backup1",
            sync_fn=lambda prof: (synced.append(prof) or {"ok": True}),
            runner=fake_runner,
            stdin_is_tty=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(synced, ["backup1"])
        self.assertEqual(len(calls), 2)
        self.assertIn("-p", calls[0])
        self.assertIn("backup1", calls[0])

    def test_venv_python_path_os_branches(self):
        p = Path("/opt/plugin")
        self.assertEqual(wrap.venv_python_path(p, "linux"), p / ".venv" / "bin" / "python")
        self.assertEqual(wrap.venv_python_path(p, "darwin"), p / ".venv" / "bin" / "python")
        self.assertEqual(wrap.venv_python_path(p, "win32"), p / ".venv" / "Scripts" / "python.exe")


class InstallerCrossOsAndIdempotencyTests(unittest.TestCase):
    def test_installer_os_branch_pure_helpers(self):
        self.assertEqual(installer.detect_os("win32", "posix"), "windows")
        self.assertEqual(installer.detect_os("darwin", "posix"), "macos")
        self.assertEqual(installer.detect_os("linux", "posix"), "linux")

        win_home = installer.resolve_home(
            None, env={"USERPROFILE": r"C:\Users\Alice"}, platform_name="win32"
        )
        self.assertEqual(str(win_home), r"C:\Users\Alice")

        pdir = Path("/fake/plugin")
        self.assertEqual(installer.venv_python_path(pdir, "win32"), pdir / ".venv" / "Scripts" / "python.exe")
        self.assertEqual(installer.venv_python_path(pdir, "linux"), pdir / ".venv" / "bin" / "python")

        win_bin = Path(r"C:\Users\Alice\.local\bin")
        self.assertTrue(
            installer.is_dir_on_path(
                win_bin,
                env={"Path": r"C:\Windows\System32;c:\users\alice\.local\bin;"},
                platform_name="win32",
            )
        )
        self.assertIn("SetEnvironmentVariable", installer.format_path_hint(win_bin, env={}, platform_name="win32"))
        self.assertIn(".zshrc", installer.format_path_hint(Path("/Users/a/.local/bin"), env={}, platform_name="darwin"))
        self.assertIn(
            "fish_add_path",
            installer.format_path_hint(Path("/home/a/.local/bin"), env={"SHELL": "/usr/bin/fish"}, platform_name="linux"),
        )

        shim_cmd = installer.build_windows_cmd_shim(Path(r"C:\Users\Alice\.gemini\config\plugins\notebooklm"), "nblm-account")
        self.assertIn("nblm-account.cmd", shim_cmd)
        self.assertIn("exit /b %ERRORLEVEL%", shim_cmd)

    def test_global_rule_upsert_legacy_migration_and_remove(self):
        legacy = (
            "# Rules\n\n1. **First**: Keep concise.\n\n"
            "3. **NotebookLM Universal Cache & Knowledge Hub (`cache_notebookLM`)**:\n"
            "   - **Mọi dự án trên máy này** phải dùng cache.\n"
            "   - **Chứng thực**: verify.\n\n"
            "4. **Fourth**: Keep safe.\n"
        )
        migrated = installer.upsert_global_rule_text(legacy, "Rule body v4")
        self.assertEqual(migrated.count(installer.RULE_BEGIN), 1)
        self.assertEqual(migrated.count(installer.RULE_END), 1)
        self.assertNotIn("3. **NotebookLM Universal Cache", migrated)
        self.assertIn("1. **First**: Keep concise.", migrated)
        self.assertIn("4. **Fourth**: Keep safe.", migrated)

        # Idempotent on second call
        self.assertEqual(installer.upsert_global_rule_text(migrated, "Rule body v4"), migrated)

        # Clean removal preserves surrounding user content
        removed = installer.remove_global_rule_text(migrated)
        self.assertNotIn(installer.RULE_BEGIN, removed)
        self.assertIn("1. **First**: Keep concise.", removed)
        self.assertIn("4. **Fourth**: Keep safe.", removed)

    def test_run_install_twice_in_temp_home_idempotent_all_agents_and_windows_shims(self):
        with tempfile.TemporaryDirectory() as td:
            temp_home = Path(td) / "home"
            temp_home.mkdir()
            gemini_md = temp_home / ".gemini" / "GEMINI.md"
            gemini_md.parent.mkdir(parents=True)
            gemini_md.write_text(
                "# User Header\n\n"
                "3. **NotebookLM Universal Cache & Knowledge Hub (`cache_notebookLM`)**:\n"
                "   - Old unmarked rule bullet.\n",
                encoding="utf-8",
            )

            # Dry-run must not create plugin_dir or shims
            dry = installer.run_install(
                home=temp_home,
                agents=["all"],
                skip_venv=True,
                dry_run=True,
                repo_dir=REPO_ROOT,
            )
            self.assertTrue(dry["dry_run"])
            self.assertFalse((temp_home / ".local" / "bin").exists())

            # First real install for all 4 agents (antigravity, claude, codex, gemini)
            rep1 = installer.run_install(
                home=temp_home,
                agents=["all"],
                skip_venv=True,
                dry_run=False,
                repo_dir=REPO_ROOT,
            )
            self.assertEqual(rep1["agents"], ["antigravity", "claude", "codex", "gemini"])
            for cli in installer.CLI_NAMES:
                self.assertTrue((temp_home / ".local" / "bin" / cli).exists(), msg=cli)
            md_text = gemini_md.read_text(encoding="utf-8")
            self.assertIn("# User Header", md_text)
            self.assertEqual(md_text.count(installer.RULE_BEGIN), 1)
            self.assertNotIn("3. **NotebookLM Universal Cache", md_text)

            # Second install must be strictly idempotent
            rep2 = installer.run_install(
                home=temp_home,
                agents=["all"],
                skip_venv=True,
                dry_run=False,
                repo_dir=REPO_ROOT,
            )
            self.assertEqual(rep2["global_rule"]["status"], "unchanged")
            for s in rep2["shims"]:
                self.assertEqual(s["action"], "unchanged")
            for ad in rep2["adapters"]:
                self.assertEqual(ad["skill"]["action"], "unchanged")
                self.assertEqual(ad["rules"]["action"], "unchanged")
                self.assertEqual(ad["hooks"]["action"], "unchanged")

            # Verify Windows shim generation branch in isolated bin_dir
            win_bin = Path(td) / "win_bin"
            win_shims = installer.install_cli_shims(
                Path(rep1["plugin_dir"]), win_bin, platform_name="win32", dry_run=False
            )
            self.assertEqual(len(win_shims), 4)
            for cli in installer.CLI_NAMES:
                self.assertTrue((win_bin / f"{cli}.cmd").is_file())


class HooksJsonAndReadyScriptsTests(unittest.TestCase):
    def test_hooks_json_commands_valid_and_fast(self):
        hooks_cfg = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
        nb_hooks = hooks_cfg["notebooklm-memory"]
        cmds = [
            ("session_start", nb_hooks["SessionStart"][0]["command"]),
            ("post_tool", nb_hooks["PostToolUse"][0]["hooks"][0]["command"]),
            ("stop", nb_hooks["Stop"][0]["command"]),
        ]
        with tempfile.TemporaryDirectory() as td:
            env = {**os.environ, "NOTEBOOKLM_HOME": td, "PLUGIN_DATA": td}
            # Warmup
            subprocess.run(["/bin/sh", "-c", cmds[1][1]], cwd=str(REPO_ROOT), input="{}", capture_output=True, text=True, env=env)
            for name, cmd_str in cmds:
                t0 = time.perf_counter()
                r = subprocess.run(
                    ["/bin/sh", "-c", cmd_str],
                    cwd=str(REPO_ROOT),
                    input="{}",
                    capture_output=True,
                    text=True,
                    env=env,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000
                self.assertEqual(r.returncode, 0, msg=f"{name} failed: {r.stderr}")
                parsed = json.loads(r.stdout)
                self.assertIsInstance(parsed, dict)
                self.assertLess(elapsed_ms, 50.0, msg=f"hooks.json {name} took {elapsed_ms:.1f}ms")

    def test_ready_made_scripts_arg_translation_and_exit_3(self):
        self.assertEqual(setup_account.translate_args([], stdin_is_tty=False), ["use", "--json"])
        self.assertEqual(setup_account.translate_args([], stdin_is_tty=True), ["use", "--interactive"])
        self.assertEqual(setup_account.translate_args(["--discover", "--json"], stdin_is_tty=False), ["discover", "--json"])
        self.assertEqual(setup_account.translate_args(["status", "--json"], stdin_is_tty=False), ["status", "--json"])

        cwd, rest = bootstrap_project.split_cwd_arg(["--cwd", "/tmp/demo ", "--project", "Demo"])
        self.assertEqual(rest, ["--project", "Demo"])
        self.assertTrue(str(cwd).endswith("demo "))

        with tempfile.TemporaryDirectory() as td:
            nb_home = Path(td) / "nbhome"
            for prof in ("default", "second"):
                p = nb_home / "profiles" / prof / "storage_state.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(
                    json.dumps({"cookies": [{"name": "SID", "value": "FAKE", "domain": ".google.com"}]}),
                    encoding="utf-8",
                )
            proj = Path(td) / "ws "
            proj.mkdir()
            env = {**os.environ, "NOTEBOOKLM_HOME": str(nb_home)}
            env.pop("NBLM_PROFILE", None)

            r_setup = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "setup_account.py")],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(r_setup.returncode, 3)
            self.assertTrue(json.loads(r_setup.stdout)["needs_selection"])

            r_boot = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "bootstrap_project.py"), "--cwd", str(proj), "--offline-only"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(r_boot.returncode, 3)
            self.assertTrue(json.loads(r_boot.stdout)["needs_selection"])

            rep = doctor.run_doctor(cwd=proj, home=Path(td))
            self.assertIn("platform", rep)
            self.assertIn("accounts", rep)
            self.assertNotIn("FAKE", json.dumps(rep))


if __name__ == "__main__":
    unittest.main()
