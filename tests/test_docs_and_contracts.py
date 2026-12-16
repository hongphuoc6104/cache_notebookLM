from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = REPO_ROOT / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

import nblm_accounts as acc  # noqa: E402
import nblm_cdp as cdp  # noqa: E402


class ManifestsDocsAndContractTests(unittest.TestCase):
    def test_plugin_json_strict_schema_and_v3(self):
        data = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        allowed_keys = {
            "name",
            "displayName",
            "description",
            "version",
            "logo",
            "repository",
            "suggestedPrompts",
        }
        self.assertEqual(set(data.keys()), allowed_keys)
        self.assertEqual(data["version"], "3.0.0")
        self.assertTrue((REPO_ROOT / data["logo"]).is_file())

    def test_claude_and_gemini_manifests_resolve_real_paths(self):
        claude_manifest = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertTrue((REPO_ROOT / claude_manifest["skills"] / "notebooklm" / "SKILL.md").is_file())
        self.assertTrue((REPO_ROOT / claude_manifest["hooks"]).is_file())

        gemini_dir = REPO_ROOT / "adapters" / "gemini"
        gemini_manifest = json.loads((gemini_dir / "gemini-extension.json").read_text(encoding="utf-8"))
        self.assertTrue((gemini_dir / gemini_manifest["contextFileName"]).resolve().is_file())
        self.assertTrue(((gemini_dir / gemini_manifest["skills"]).resolve() / "notebooklm" / "SKILL.md").is_file())

    def test_global_rule_agents_md_and_skill_progressive_disclosure(self):
        global_rule = (REPO_ROOT / "rules" / "global_rule.md").read_text(encoding="utf-8").strip()
        self.assertTrue(global_rule)
        self.assertNotIn("<!-- cache_notebookLM:", global_rule)
        self.assertLessEqual(len(global_rule.split()), 135)

        agents_md = (REPO_ROOT / "rules" / "AGENTS.md").read_text(encoding="utf-8")
        bullets = [ln for ln in agents_md.splitlines() if ln.lstrip().startswith("- ")]
        self.assertGreaterEqual(len(bullets), 3)
        self.assertLessEqual(len(bullets), 6)

        skill_md = (REPO_ROOT / "skills" / "notebooklm" / "SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(skill_md.splitlines()), 140)
        for ref_name in (
            "accounts_and_platforms.md",
            "cli_reference.md",
            "official_features_playbook.md",
            "multi_agent_protocol.md",
        ):
            self.assertIn(ref_name, skill_md)
            self.assertTrue((REPO_ROOT / "skills" / "notebooklm" / "references" / ref_name).is_file())

    def test_cli_subcommands_match_documented_contract(self):
        acc_parser = acc.build_parser()
        subparsers_actions = [a for a in acc_parser._actions if hasattr(a, "choices") and isinstance(a.choices, dict)]
        self.assertTrue(subparsers_actions)
        sub_names = set(subparsers_actions[0].choices.keys())
        expected = {"discover", "list", "use", "default", "add", "login", "sync", "status", "remove"}
        self.assertEqual(sub_names, expected)

        cdp_parser = cdp.build_parser()
        cdp_subs = [a for a in cdp_parser._actions if hasattr(a, "choices") and isinstance(a.choices, dict)]
        self.assertIn("sync-auth", cdp_subs[0].choices)
        self.assertIn("stop", cdp_subs[0].choices)
        self.assertIn("list-profiles", cdp_subs[0].choices)

    def test_public_repo_leak_audit(self):
        email_re = re.compile(r"[A-Za-z0-9._%+-]+" + chr(64) + r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
        uuid_re = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
        prof_n_re = re.compile(r"\bProfile\s+\d+\b")
        token_re = re.compile(
            r"\b(gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z\-_]{35}|sk-(?:proj-|ant-)?[A-Za-z0-9\-_]{20,})\b"
        )

        leaks: list[str] = []
        for fp in sorted(REPO_ROOT.rglob("*")):
            if not fp.is_file():
                continue
            rel = fp.relative_to(REPO_ROOT)
            if rel.parts[0] in (".git", ".venv") or "__pycache__" in rel.parts:
                continue
            text = fp.read_text(encoding="utf-8", errors="ignore")
            for lineno, line in enumerate(text.splitlines(), 1):
                if email_re.search(line):
                    leaks.append(f"{rel}:{lineno}: email pattern")
                if uuid_re.search(line):
                    leaks.append(f"{rel}:{lineno}: uuid pattern")
                if prof_n_re.search(line):
                    leaks.append(f"{rel}:{lineno}: Chrome Profile N pattern")
                if token_re.search(line):
                    leaks.append(f"{rel}:{lineno}: token pattern")
        self.assertEqual(leaks, [], msg="Public repo leak audit failed:\n" + "\n".join(leaks))


if __name__ == "__main__":
    unittest.main()
