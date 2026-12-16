from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = REPO_ROOT / "bin"
HOOKS_DIR = REPO_ROOT / "hooks"
for p in (str(BIN_DIR), str(HOOKS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import memory_hooks as mh  # noqa: E402
import nblm_memory as nm  # noqa: E402


class CoreSecurityAndCrossOsTests(unittest.TestCase):
    def test_source_cap_300(self):
        self.assertEqual(nm.SOURCE_HARD_LIMIT, 300)
        self.assertEqual(nm.SOURCE_SOFT_WARN, 250)

    def test_redact_secrets_and_forbidden_files(self):
        gh_tok = "ghp_" + ("A1b2C3d4" * 4)
        g_key = "AIza" + ("0123456789abcdefABCDEF_-0123456789a")
        sk_key = "sk-proj-" + ("x9Y8z7W6v5U4t3S2r1Q0p9O8")
        slack_tok = "xoxb-1234567890-abcdefghij"
        pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBALFAKEKEY==\n-----END RSA PRIVATE KEY-----"
        raw = (
            f"token={gh_tok}\ngoogle={g_key}\nopenai={sk_key}\nslack={slack_tok}\n"
            f"Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.fake.sig\n"
            f"Cookie: SID=fakeSidVal123; __Secure-1PSIDTS=fake1PsidTs456\n{pem}"
        )
        cleaned = nm.redact_secrets(raw)
        self.assertNotIn(gh_tok, cleaned)
        self.assertNotIn(g_key, cleaned)
        self.assertNotIn(sk_key, cleaned)
        self.assertNotIn(slack_tok, cleaned)
        self.assertNotIn("fakeSidVal123", cleaned)
        self.assertNotIn("fake1PsidTs456", cleaned)
        self.assertNotIn("MIIBOgIBAAJBALFAKEKEY", cleaned)
        self.assertIn("[REDACTED_GH_TOKEN]", cleaned)
        self.assertIn("[REDACTED_GOOGLE_KEY]", cleaned)
        self.assertIn("[REDACTED_API_KEY]", cleaned)
        self.assertIn("[REDACTED_SLACK_TOKEN]", cleaned)
        self.assertIn("[REDACTED_BEARER]", cleaned)
        self.assertIn("SID=[REDACTED_COOKIE]", cleaned)
        self.assertIn("[REDACTED_PRIVATE_KEY]", cleaned)

        for bad in ("storage_state.json", "cdp_config.json", ".env", ".env.staging", "id_ed25519", "cert.pem", "priv.key"):
            self.assertTrue(nm.is_forbidden_file(Path(bad)), msg=bad)
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "storage_state.json"
            f.write_text("{}", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                nm.convert_file_to_text(f)

    def test_mask_email(self):
        at = chr(64)
        self.assertEqual(nm.mask_email(f"researcher{at}example.invalid"), f"re***r{at}example.invalid")
        self.assertEqual(nm.mask_email(f"ab{at}example.invalid"), f"a*{at}example.invalid")
        self.assertEqual(nm.mask_email(f"a{at}example.invalid"), f"*{at}example.invalid")
        self.assertIsNone(nm.mask_email(""))
        self.assertIsNone(nm.mask_email(None))

    def test_project_lock_posix_and_windows_branch(self):
        with tempfile.TemporaryDirectory() as td:
            # Trailing space + Unicode path
            proj = Path(td) / "dự án mẫu "
            proj.mkdir(parents=True)
            with nm.project_lock(proj):
                self.assertTrue((proj / ".nblm" / ".lock").is_file())

            # Simulate Windows msvcrt branch (fcntl=None)
            calls: list[tuple[int, int]] = []

            class FakeMsvcrt:
                LK_NBLCK = 2
                LK_UNLCK = 0

                def __init__(self):
                    self.fail_once = True

                def locking(self, fd: int, mode: int, nbytes: int):
                    calls.append((mode, nbytes))
                    if mode == self.LK_NBLCK and self.fail_once:
                        self.fail_once = False
                        raise OSError("locked")

            fake_ms = FakeMsvcrt()
            proj_win = Path(td) / "win_proj"
            proj_win.mkdir()
            with mock.patch.object(nm, "fcntl", None), mock.patch.object(nm, "msvcrt", fake_ms):
                with nm.project_lock(proj_win):
                    self.assertGreaterEqual((proj_win / ".nblm" / ".lock").stat().st_size, 1)
            self.assertEqual(calls, [(2, 1), (2, 1), (0, 1)])

    def test_antigravity_brain_roots_and_discovery_across_oses(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            local_app = Path(td) / "LocalApp"
            win_roots = nm._antigravity_brain_roots(
                home=home, env={"LOCALAPPDATA": str(local_app)}, platform_name="win32"
            )
            self.assertIn(local_app / "antigravity" / "brain", win_roots)
            self.assertIn(home / ".gemini" / "antigravity" / "brain", win_roots)

            mac_roots = nm._antigravity_brain_roots(home=home, env={}, platform_name="darwin")
            self.assertIn(home / "Library" / "Application Support" / "antigravity" / "brain", mac_roots)

            # Verify transcript discovery with trailing space + Unicode workspace
            proj = Path(td) / "luận văn thử "
            proj.mkdir(parents=True)
            conv_dir = home / ".gemini" / "antigravity-ide" / "brain" / "conv-1234"
            tr = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            tr.parent.mkdir(parents=True)
            tr.write_text(json.dumps({"cwd": str(proj), "text": "hello"}) + "\n", encoding="utf-8")

            found = nm._find_latest_brain_dir(proj, home=home, env={}, platform_name="linux")
            self.assertEqual(found, conv_dir)

    def test_claude_transcript_slug_discovery_and_parsing(self):
        self.assertEqual(nm._claude_project_slug(Path("/home/u/Desktop/luận văn ")), "-home-u-Desktop-lu-n-v-n-")
        self.assertEqual(nm._claude_project_slug(r"C:\Users\An\proj x"), "C--Users-An-proj-x")
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            proj = Path(td) / "luận văn thử "
            proj.mkdir(parents=True)
            sdir = home / ".claude" / "projects" / nm._claude_project_slug(proj)
            sdir.mkdir(parents=True)
            old, new = sdir / "old-sess.jsonl", sdir / "new-sess.jsonl"
            old.write_text("{}\n", encoding="utf-8")
            new.write_text("{}\n", encoding="utf-8")
            os.utime(old, (1, 1))
            self.assertEqual(nm._find_latest_claude_transcript(proj, home=home, env={}), new)
            self.assertTrue(nm._is_claude_transcript(new))
            cfg_env = {"CLAUDE_CONFIG_DIR": str(home / ".claude")}
            self.assertEqual(nm._find_latest_claude_transcript(proj, home=Path(td) / "x", env=cfg_env), new)

            # Fallback when the slug dir is missing: match the recorded cwd inside the transcript
            proj2 = Path(td) / "p2"
            proj2.mkdir()
            self.assertIsNone(nm._find_latest_claude_transcript(proj2, home=home, env={}))
            other = home / ".claude" / "projects" / "weird-slug"
            other.mkdir()
            sess = other / "s.jsonl"
            sess.write_text(json.dumps({"type": "user", "cwd": str(proj2)}) + "\n", encoding="utf-8")
            self.assertEqual(nm._find_latest_claude_transcript(proj2, home=home, env={}), sess)

        self.assertEqual(
            nm._claude_turn({"type": "user", "timestamp": "2026-12-17T05:00:00Z",
                             "message": {"role": "user", "content": "<system-reminder>x</system-reminder>hỏi gì đó"}}),
            ("user", "hỏi gì đó", "2026-12-17 05:00"),
        )
        self.assertEqual(
            nm._claude_turn({"type": "assistant", "message": {"content": [
                {"type": "thinking", "thinking": "secret"}, {"type": "text", "text": "trả lời"},
                {"type": "tool_use", "name": "Bash"}]}})[1],
            "trả lời",
        )
        self.assertIsNone(nm._claude_turn({"type": "user", "message": {"content": [{"type": "tool_result", "content": "out"}]}}))
        self.assertIsNone(nm._claude_turn({"type": "assistant", "isSidechain": True, "message": {"content": "sub"}}))
        self.assertIsNone(nm._claude_turn({"type": "attachment"}))

    def test_bootstrap_and_account_passthrough_exit_code_3(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            nb_home = base / "nbhome"
            for prof in ("default", "second"):
                sp = nb_home / "profiles" / prof / "storage_state.json"
                sp.parent.mkdir(parents=True, exist_ok=True)
                sp.write_text(
                    json.dumps({"cookies": [{"name": "SID", "value": "FAKE", "domain": ".google.com"}]}),
                    encoding="utf-8",
                )

            proj = base / "uninitialized_proj "
            proj.mkdir()
            env = {**os.environ, "NOTEBOOKLM_HOME": str(nb_home)}
            env.pop("NBLM_PROFILE", None)

            # 1. bootstrap without --account exits 3 and does NOT write .notebooklm.json
            r = subprocess.run(
                [sys.executable, str(BIN_DIR / "nblm_memory.py"), "bootstrap", "--offline-only"],
                cwd=str(proj),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(r.returncode, 3, msg=f"stdout={r.stdout} stderr={r.stderr}")
            out = json.loads(r.stdout)
            self.assertTrue(out["needs_selection"])
            self.assertEqual(len(out["candidates"]), 2)
            self.assertFalse((proj / ".notebooklm.json").exists())

            # 2. nblm-memory account use (no arg, non-TTY) preserves exit code 3
            r2 = subprocess.run(
                [sys.executable, str(BIN_DIR / "nblm_memory.py"), "account", "use", "--json"],
                cwd=str(proj),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(r2.returncode, 3)
            self.assertTrue(json.loads(r2.stdout)["needs_selection"])


class HooksContractAndLatencyTests(unittest.TestCase):
    def _assert_valid_protojson_shape(self, action: str, obj: dict):
        self.assertIsInstance(obj, dict)
        if action in ("session_start", "post_tool"):
            if obj == {}:
                return
            self.assertEqual(set(obj.keys()), {"injectSteps"})
            self.assertIsInstance(obj["injectSteps"], list)
            for step in obj["injectSteps"]:
                self.assertEqual(set(step.keys()), {"systemMessage"})
                self.assertEqual(set(step["systemMessage"].keys()), {"systemMessage"})
                self.assertIsInstance(step["systemMessage"]["systemMessage"], str)
        elif action == "stop":
            self.assertIn(obj.get("decision"), ("allow", "continue"))
            self.assertTrue(set(obj.keys()).issubset({"decision", "reason"}))

    def test_hooks_protojson_shapes_account_hint_and_speed(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            nb_home = base / "nbhome"
            nb_home.mkdir()
            at = chr(64)
            (nb_home / "accounts.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "default": "default",
                        "profiles": {
                            "default": {"email": f"a{at}example.invalid"},
                            "p2": {"email": f"b{at}example.invalid"},
                        },
                    }
                ),
                encoding="utf-8",
            )

            proj = base / "proj_space "
            (proj / ".nblm").mkdir(parents=True)
            (proj / ".nblm" / "toolkit").mkdir()
            (proj / ".nblm" / "brief.md").write_text("# Brief\nCached summary.", encoding="utf-8")
            (proj / ".notebooklm.json").write_text(
                json.dumps({"project": "DemoProj", "notebooks": {"memory": {"id": "m1"}, "docs": {"id": "d1"}}}),
                encoding="utf-8",
            )

            transcript = base / "transcript.jsonl"
            transcript.write_text(
                "".join(json.dumps({"text": f"line {i} write_file"}) + "\n" for i in range(95)),
                encoding="utf-8",
            )

            env = {**os.environ, "NOTEBOOKLM_HOME": str(nb_home), "PLUGIN_DATA": str(nb_home)}
            hook_script = str(HOOKS_DIR / "memory_hooks.py")

            # Warmup run to avoid cold-cache jitter, then assert <50 ms on each hook
            subprocess.run(
                [sys.executable, hook_script, "post_tool"],
                input="{}",
                capture_output=True,
                text=True,
                env=env,
            )

            # 1. session_start (unbound project + >1 profile -> injects brief + account hint)
            t0 = time.perf_counter()
            r_start = subprocess.run(
                [sys.executable, hook_script, "session_start"],
                input=json.dumps({"cwd": str(proj), "conversationId": "c1"}),
                capture_output=True,
                text=True,
                env=env,
            )
            dt_start_ms = (time.perf_counter() - t0) * 1000
            self.assertEqual(r_start.returncode, 0)
            out_start = json.loads(r_start.stdout)
            self._assert_valid_protojson_shape("session_start", out_start)
            injected_msg = out_start["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("nblm-memory account discover --json", injected_msg)
            self.assertLess(dt_start_ms, 50.0, msg=f"session_start took {dt_start_ms:.1f}ms")

            # Once account is bound, hint disappears
            (proj / ".notebooklm.json").write_text(
                json.dumps(
                    {
                        "project": "DemoProj",
                        "account": {"profile": "p2"},
                        "notebooks": {"memory": {"id": "m1"}, "docs": {"id": "d1"}},
                    }
                ),
                encoding="utf-8",
            )
            msg_bound = mh.session_context({"cwd": str(proj)}, update_state=False)
            self.assertIsNotNone(msg_bound)
            self.assertNotIn("nblm-memory account discover --json", msg_bound)

            # 2. stop before logging -> decision=continue
            t0 = time.perf_counter()
            r_stop1 = subprocess.run(
                [sys.executable, hook_script, "stop"],
                input=json.dumps(
                    {
                        "cwd": str(proj),
                        "conversationId": "c1",
                        "terminationReason": "NO_TOOL_CALL",
                        "fullyIdle": True,
                        "transcriptPath": str(transcript),
                    }
                ),
                capture_output=True,
                text=True,
                env=env,
            )
            dt_stop_ms = (time.perf_counter() - t0) * 1000
            self.assertEqual(r_stop1.returncode, 0)
            out_stop1 = json.loads(r_stop1.stdout)
            self._assert_valid_protojson_shape("stop", out_stop1)
            self.assertEqual(out_stop1["decision"], "continue")
            self.assertLess(dt_stop_ms, 50.0, msg=f"stop took {dt_stop_ms:.1f}ms")

            # 3. post_tool recording `nblm-memory.cmd log` -> updates state so stop returns allow
            t0 = time.perf_counter()
            r_post = subprocess.run(
                [sys.executable, hook_script, "post_tool"],
                input=json.dumps(
                    {
                        "conversationId": "c1",
                        "transcriptPath": str(transcript),
                        "toolCall": {"args": {"CommandLine": "nblm-memory.cmd log --topic test --text ok"}},
                    }
                ),
                capture_output=True,
                text=True,
                env=env,
            )
            dt_post_ms = (time.perf_counter() - t0) * 1000
            self.assertEqual(r_post.returncode, 0)
            out_post = json.loads(r_post.stdout)
            self._assert_valid_protojson_shape("post_tool", out_post)
            self.assertEqual(out_post, {})
            self.assertLess(dt_post_ms, 50.0, msg=f"post_tool took {dt_post_ms:.1f}ms")

            r_stop2 = subprocess.run(
                [sys.executable, hook_script, "stop"],
                input=json.dumps(
                    {
                        "cwd": str(proj),
                        "conversationId": "c1",
                        "terminationReason": "NO_TOOL_CALL",
                        "fullyIdle": True,
                        "transcriptPath": str(transcript),
                    }
                ),
                capture_output=True,
                text=True,
                env=env,
            )
            out_stop2 = json.loads(r_stop2.stdout)
            self._assert_valid_protojson_shape("stop", out_stop2)
            self.assertEqual(out_stop2["decision"], "allow")


if __name__ == "__main__":
    unittest.main()
