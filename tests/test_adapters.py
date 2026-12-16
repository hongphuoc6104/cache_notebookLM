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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import adapters  # noqa: E402
from adapters import common as acommon  # noqa: E402


LEGACY_UNMARKED_GEMINI_MD = """# User Global Instructions

1. Keep answers concise.

3. **NotebookLM Universal Cache & Knowledge Hub (`cache_notebookLM`)**:
   - **Mọi dự án trên máy này** phải dùng cache_notebookLM.
   - **Chứng thực**: nblm-memory verify.

4. **Another User Rule**:
   - Preserve this rule untouched.
"""


class AdapterInstallAndMergeTests(unittest.TestCase):
    def test_detect_installed_agents_ignores_antigravity_only_gemini_dir(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / ".gemini" / "config" / "plugins" / "notebooklm").mkdir(parents=True)
            (home / ".gemini" / "antigravity" / "brain").mkdir(parents=True)
            detected = adapters.detect_installed_agents(home, env={}, which_fn=lambda _: None)
            self.assertEqual(detected, [])

            (home / ".claude").mkdir()
            (home / ".codex").mkdir()
            (home / ".gemini" / "settings.json").write_text("{}", encoding="utf-8")
            detected2 = adapters.detect_installed_agents(home, env={}, which_fn=lambda _: None)
            self.assertEqual(detected2, ["claude", "codex", "gemini"])

    def test_each_adapter_dry_run_install_idempotency_json_merge_and_uninstall(self):
        cases = [
            (
                "claude",
                Path(".claude/skills/notebooklm"),
                Path(".claude/CLAUDE.md"),
                Path(".claude/settings.json"),
                "Stop",
            ),
            (
                "codex",
                Path(".codex/skills/notebooklm"),
                Path(".codex/AGENTS.md"),
                Path(".codex/hooks.json"),
                "Stop",
            ),
            (
                "gemini",
                Path(".gemini/skills/notebooklm"),
                Path(".gemini/GEMINI.md"),
                Path(".gemini/settings.json"),
                "AfterAgent",
            ),
        ]

        for agent, rel_skill, rel_rules, rel_settings, stop_event in cases:
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as td:
                home = Path(td)

                # 1. Dry-run must not write anything
                dry = adapters.install_agent(agent, home, REPO_ROOT, dry_run=True)
                self.assertTrue(dry["dry_run"])
                self.assertFalse((home / rel_skill).exists())
                self.assertFalse((home / rel_rules).exists())
                self.assertFalse((home / rel_settings).exists())

                # Pre-populate user settings + user hooks + user markdown
                settings_file = home / rel_settings
                settings_file.parent.mkdir(parents=True, exist_ok=True)
                user_hook = {"matcher": "", "hooks": [{"type": "command", "command": "echo user-hook"}]}
                settings_file.write_text(
                    json.dumps(
                        {
                            "theme": "solarized",
                            "mcpServers": {"demo": {"command": "demo-mcp"}},
                            "hooks": {"SessionStart": [user_hook]},
                        }
                    ),
                    encoding="utf-8",
                )

                rules_file = home / rel_rules
                if agent == "gemini":
                    rules_file.write_text(LEGACY_UNMARKED_GEMINI_MD, encoding="utf-8")
                else:
                    rules_file.write_text("# My Custom Rules\n\nAlways run linter.\n", encoding="utf-8")

                # 2. First install
                res1 = adapters.install_agent(agent, home, REPO_ROOT, dry_run=False)
                self.assertIn(res1["skill"]["action"], ("linked", "copied"))
                self.assertEqual(res1["rules"]["action"], "updated")
                self.assertEqual(res1["hooks"]["action"], "updated")
                self.assertTrue(((home / rel_skill) / "SKILL.md").is_file())

                rules_txt = rules_file.read_text(encoding="utf-8")
                self.assertEqual(rules_txt.count(acommon.BEGIN_MARKER), 1)
                self.assertEqual(rules_txt.count(acommon.END_MARKER), 1)
                if agent == "gemini":
                    self.assertNotIn("3. **NotebookLM Universal Cache", rules_txt)
                    self.assertIn("4. **Another User Rule**", rules_txt)
                else:
                    self.assertIn("Always run linter.", rules_txt)

                merged = json.loads(settings_file.read_text(encoding="utf-8"))
                self.assertEqual(merged["theme"], "solarized")
                self.assertEqual(merged["mcpServers"]["demo"]["command"], "demo-mcp")
                self.assertEqual(len(merged["hooks"]["SessionStart"]), 2)
                self.assertIn(stop_event, merged["hooks"])

                # 3. Second install is strictly idempotent
                res2 = adapters.install_agent(agent, home, REPO_ROOT, dry_run=False)
                self.assertEqual(res2["skill"]["action"], "unchanged")
                self.assertEqual(res2["rules"]["action"], "unchanged")
                self.assertEqual(res2["hooks"]["action"], "unchanged")

                # 4. Uninstall preserves user config, user hooks, and user rules
                if agent == "gemini":
                    # Simulate Antigravity installed -> shared GEMINI.md block kept
                    (home / ".gemini" / "config" / "plugins" / "notebooklm").mkdir(parents=True)
                un = adapters.uninstall_agent(agent, home, REPO_ROOT, dry_run=False)
                self.assertEqual(un["skill"]["action"], "removed")
                self.assertFalse((home / rel_skill).exists())

                after = json.loads(settings_file.read_text(encoding="utf-8"))
                self.assertEqual(after["theme"], "solarized")
                self.assertEqual(after["hooks"]["SessionStart"], [user_hook])
                self.assertNotIn(stop_event, after["hooks"])

                after_rules = rules_file.read_text(encoding="utf-8")
                if agent == "gemini":
                    self.assertEqual(un["rules"]["action"], "kept_shared_with_antigravity")
                    self.assertIn(acommon.BEGIN_MARKER, after_rules)
                else:
                    self.assertNotIn(acommon.BEGIN_MARKER, after_rules)
                    self.assertIn("Always run linter.", after_rules)

    def test_managed_copy_fallback_and_unmanaged_dir_protection(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = REPO_ROOT / "skills" / "notebooklm"

            # Windows-style managed copy fallback
            dst_copy = base / "copied_skill"
            r1 = acommon.install_skill(src, dst_copy, allow_symlink=False)
            self.assertEqual(r1["mode"], "copy")
            self.assertTrue((dst_copy / "SKILL.md").is_file())
            self.assertTrue((dst_copy / acommon.MANAGED_COPY_MARKER).is_file())
            r2 = acommon.install_skill(src, dst_copy, allow_symlink=False)
            self.assertEqual(r2["action"], "unchanged")
            u1 = acommon.uninstall_skill(dst_copy, src)
            self.assertEqual(u1["action"], "removed")
            self.assertFalse(dst_copy.exists())

            # Unmanaged user skill directory is never clobbered or deleted
            unmanaged = base / "user_skill"
            unmanaged.mkdir()
            (unmanaged / "SKILL.md").write_text("custom", encoding="utf-8")
            self.assertEqual(acommon.install_skill(src, unmanaged)["action"], "skipped_existing_unmanaged")
            self.assertEqual(acommon.uninstall_skill(unmanaged, src)["action"], "skipped_unmanaged")
            self.assertEqual((unmanaged / "SKILL.md").read_text(encoding="utf-8"), "custom")

    def test_resolve_hook_python_os_branches(self):
        with tempfile.TemporaryDirectory() as td:
            plug = Path(td)
            self.assertEqual(acommon.resolve_hook_python(plug, platform_name="win32"), "python")
            self.assertEqual(acommon.resolve_hook_python(plug, platform_name="linux"), "python3")
            win_py = plug / ".venv" / "Scripts" / "python.exe"
            win_py.parent.mkdir(parents=True)
            win_py.write_text("", encoding="utf-8")
            self.assertEqual(acommon.resolve_hook_python(plug, platform_name="win32"), str(win_py))


class AdapterHookShimsIoAndLatencyTests(unittest.TestCase):
    def test_claude_codex_gemini_hook_shims_shapes_and_speed(self):
        shims = [
            ("claude", REPO_ROOT / "adapters" / "claude" / "hooks.py", "post_tool", "stop", "block"),
            ("codex", REPO_ROOT / "adapters" / "codex" / "hooks.py", "post_tool", "stop", "block"),
            ("gemini", REPO_ROOT / "adapters" / "gemini" / "hooks.py", "after_tool", "after_agent", "deny"),
        ]

        for agent, script, tool_action, stop_action, expected_block_decision in shims:
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as td:
                base = Path(td)
                nb_home = base / "nbhome"
                nb_home.mkdir()

                proj = base / "proj"
                (proj / ".nblm" / "toolkit").mkdir(parents=True)
                (proj / ".nblm" / "brief.md").write_text("# Brief\nReady.", encoding="utf-8")
                (proj / ".notebooklm.json").write_text(
                    json.dumps(
                        {
                            "project": "AdapterProj",
                            "account": {"profile": "default"},
                            "notebooks": {"memory": {"id": "m1"}, "docs": {"id": "d1"}},
                        }
                    ),
                    encoding="utf-8",
                )
                transcript = base / "session.jsonl"
                transcript.write_text(
                    "".join(json.dumps({"tool": "Write", "line": i}) + "\n" for i in range(90)),
                    encoding="utf-8",
                )
                env = {**os.environ, "NOTEBOOKLM_HOME": str(nb_home), "PLUGIN_DATA": str(nb_home)}

                # Warmup
                subprocess.run([sys.executable, str(script), tool_action], input="{}", capture_output=True, text=True, env=env)

                # 1. SessionStart
                t0 = time.perf_counter()
                r_ss = subprocess.run(
                    [sys.executable, str(script), "session_start"],
                    input=json.dumps({"cwd": str(proj), "session_id": f"s-{agent}"}),
                    capture_output=True,
                    text=True,
                    env=env,
                )
                dt_ms = (time.perf_counter() - t0) * 1000
                self.assertEqual(r_ss.returncode, 0)
                out_ss = json.loads(r_ss.stdout)
                self.assertEqual(out_ss["hookSpecificOutput"]["hookEventName"], "SessionStart")
                self.assertIn("AdapterProj", out_ss["hookSpecificOutput"]["additionalContext"])
                self.assertLess(dt_ms, 50.0, msg=f"{agent} session_start took {dt_ms:.1f}ms")

                # 2. Stop / AfterAgent blocks before log, respects stop_hook_active loop guard
                t0 = time.perf_counter()
                r_st = subprocess.run(
                    [sys.executable, str(script), stop_action],
                    input=json.dumps(
                        {"cwd": str(proj), "session_id": f"s-{agent}", "transcript_path": str(transcript)}
                    ),
                    capture_output=True,
                    text=True,
                    env=env,
                )
                dt_stop_ms = (time.perf_counter() - t0) * 1000
                out_st = json.loads(r_st.stdout)
                self.assertEqual(out_st["decision"], expected_block_decision)
                self.assertTrue(out_st["reason"])
                self.assertLess(dt_stop_ms, 50.0, msg=f"{agent} {stop_action} took {dt_stop_ms:.1f}ms")

                r_guard = subprocess.run(
                    [sys.executable, str(script), stop_action],
                    input=json.dumps(
                        {
                            "cwd": str(proj),
                            "session_id": f"s-{agent}",
                            "transcript_path": str(transcript),
                            "stop_hook_active": True,
                        }
                    ),
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(json.loads(r_guard.stdout), {})

                # 3. Failed `nblm-memory log` must NOT clear the reminder
                subprocess.run(
                    [sys.executable, str(script), tool_action],
                    input=json.dumps(
                        {
                            "session_id": f"s-{agent}",
                            "transcript_path": str(transcript),
                            "tool_input": {"command": "nblm-memory log --topic t --text x"},
                            "tool_response": {"exit_code": 1},
                        }
                    ),
                    capture_output=True,
                    text=True,
                    env=env,
                )
                r_still = subprocess.run(
                    [sys.executable, str(script), stop_action],
                    input=json.dumps(
                        {"cwd": str(proj), "session_id": f"s-{agent}", "transcript_path": str(transcript)}
                    ),
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(json.loads(r_still.stdout)["decision"], expected_block_decision)

                # 4. Successful `nblm-memory log` clears the reminder
                r_ok = subprocess.run(
                    [sys.executable, str(script), tool_action],
                    input=json.dumps(
                        {
                            "session_id": f"s-{agent}",
                            "transcript_path": str(transcript),
                            "tool_input": {"command": "nblm-memory log --topic t --text x"},
                            "tool_response": {"exit_code": 0},
                        }
                    ),
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(json.loads(r_ok.stdout), {})

                r_after = subprocess.run(
                    [sys.executable, str(script), stop_action],
                    input=json.dumps(
                        {"cwd": str(proj), "session_id": f"s-{agent}", "transcript_path": str(transcript)}
                    ),
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(json.loads(r_after.stdout), {})

    def test_native_manifest_hooks_json_cross_os_fallback_chain(self):
        claude_hooks = json.loads((REPO_ROOT / "adapters" / "claude" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        gemini_hooks = json.loads(
            (REPO_ROOT / "adapters" / "gemini" / "hooks" / "hooks.json").read_text(encoding="utf-8")
        )["hooks"]

        for ev_blocks in (*claude_hooks.values(), *gemini_hooks.values()):
            cmd = ev_blocks[0]["hooks"][0]["command"]
            self.assertIn(".venv/bin/python", cmd)
            self.assertIn(r"\.venv\Scripts\python.exe", cmd)
            self.assertIn("py -3 ", cmd)
            self.assertIn("python3 ", cmd)
            self.assertIn("|| python ", cmd)

        # Verify actual shell execution through `${CLAUDE_PLUGIN_ROOT}` and `${extensionPath}` expansion
        with tempfile.TemporaryDirectory() as td:
            env = {**os.environ, "NOTEBOOKLM_HOME": td, "PLUGIN_DATA": td}
            c_cmd = claude_hooks["SessionStart"][0]["hooks"][0]["command"].replace(
                "${CLAUDE_PLUGIN_ROOT}", str(REPO_ROOT)
            )
            g_cmd = gemini_hooks["SessionStart"][0]["hooks"][0]["command"].replace(
                "${extensionPath}", str(REPO_ROOT / "adapters" / "gemini")
            )
            for label, cmd in (("claude_manifest", c_cmd), ("gemini_manifest", g_cmd)):
                r = subprocess.run(["/bin/sh", "-c", cmd], input="{}", capture_output=True, text=True, env=env)
                self.assertEqual(r.returncode, 0, msg=f"{label}: {r.stderr}")
                self.assertEqual(json.loads(r.stdout), {})



if __name__ == "__main__":
    unittest.main()
