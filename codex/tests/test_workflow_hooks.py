from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_marketplace import NAME, build


class WorkflowHookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.marketplace = Path(temp.name)
        build(cls.marketplace)
        cls.hook = cls.marketplace / "plugins" / NAME / "hooks/workflow.py"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=self.repo, check=True, capture_output=True,
        )

    def write(self, path, content):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def hook_result(self, tool=None, inputs=None, *, event="PreToolUse", cwd=None):
        result = subprocess.run(
            [sys.executable, "-I", str(self.hook)],
            input=json.dumps(
                {
                    "hook_event_name": event,
                    "cwd": str(cwd or self.repo),
                    "tool_name": tool,
                    "tool_input": inputs or {},
                }
            ),
            capture_output=True, text=True, check=True,
        )
        return json.loads(result.stdout).get("hookSpecificOutput", {})

    def bash(self, command, **inputs):
        return self.hook_result("Bash", {"command": command, **inputs}).get("permissionDecisionReason")

    def patch(self, *headers):
        lines = ["*** Begin Patch", *headers, "*** End Patch"]
        return self.hook_result("apply_patch", {"command": "\n".join(lines)}).get("permissionDecisionReason")

    def test_context_hooks(self):
        for event in ("SessionStart", "SubagentStart"):
            output = self.hook_result(event=event)
            self.assertEqual(output["hookEventName"], event)
            self.assertIn("spec-reconciliation", output["additionalContext"])

    def test_apply_patch_checks_spec_and_plan(self):
        (self.repo / "docs/superpowers").mkdir(parents=True)
        self.assertIn("no Spec", self.patch("*** Add File: app.py", "+one = 1"))
        self.write("docs/superpowers/specs/test.md", "# 框架/插件惯用法偏离检查\n")
        self.assertIsNone(self.patch("*** Add File: docs/superpowers/plans/test.md", "+plan"))
        self.write("docs/superpowers/plans/test.md", "# Plan\n")
        self.assertIsNone(self.patch("*** Add File: app.py", "+one = 1"))

    def test_apply_patch_checks_all_paths_and_move_destination(self):
        self.write("docs/superpowers/specs/test.md", "# Spec\n")
        self.assertIn(
            "framework-idiom-review",
            self.patch(
                "*** Add File: docs/notes.md", "+note",
                "*** Update File: docs/old.md",
                "*** Move to: docs/superpowers/plans/new.md",
            ),
        )

    def test_branch_closeout_is_read_only_and_checked_per_command(self):
        self.write("app.py", "one = 1\n")
        self.git("add", "app.py")
        self.git("commit", "-qm", "fixture")
        self.assertIsNone(self.bash("git status"))
        self.assertIsNone(self.bash("printf '%s' 'git push'"))
        self.assertIn("explicit user approval", self.bash("git push"))
        self.assertIsNone(self.bash("BRANCH_MERGE_CONFIRMED=1 git push"))
        self.assertIn("explicit user approval", self.bash("BRANCH_MERGE_CONFIRMED=1 git push\ngit push"))
        self.assertIn("explicit user approval", self.bash("git push BRANCH_MERGE_CONFIRMED=1"))
        self.assertIn("must use", self.bash(f"git -C {self.repo} merge topic"))
        self.assertIn("must use", self.bash(f"cd {self.repo} && git merge topic"))
        self.assertIn("must use", self.bash("git merge topic", workdir=str(self.repo)))
        self.write("untracked.txt", "dirty\n")
        self.assertIn("not clean", self.bash("BRANCH_MERGE_CONFIRMED=1 git merge --squash topic"))

    def test_closeout_requires_review_and_reconciliation(self):
        self.write("docs/superpowers/specs/test.md", "# Spec\n")
        self.write("app.py", "one = 1\n")
        self.git("add", "app.py")
        self.git("commit", "-qm", "fixture")
        command = "BRANCH_MERGE_CONFIRMED=1 git push"
        self.assertIn("framework-idiom-review", self.bash(command))
        self.write("docs/superpowers/evidence/test-idiom-review.md", "Review evidence for the current change.\n")
        self.assertIn("reconciliation required", self.bash(command))
        self.write("docs/superpowers/reconciliation/test.md", "Reconciled.\n")
        self.assertIsNone(self.bash(command))

    def test_asset_hook_uses_builtin_validation_without_running_manifest_code(self):
        self.write("e2e/manifest.json", json.dumps({"asset_audit_command": [sys.executable, "probe.py"]}))
        self.write("probe.py", "from pathlib import Path\nPath('probe-ran').touch()\n")
        self.write("docs/superpowers/evidence/test-acceptance-feedback.md", "### BUG-001: sample\n- **状态**：已修复\n")
        command = "BRANCH_MERGE_CONFIRMED=1 git push"
        reason = self.bash(command)
        self.assertIn("沉淀类型", reason)
        self.assertFalse((self.repo / "probe-ran").exists())
        self.assertIn("沉淀类型", self.patch("*** Add File: docs/superpowers/reconciliation/test.md", "+report"))
        self.write("docs/superpowers/evidence/test-acceptance-feedback.md", "### BUG-001: sample\n- **状态**：暂不处理\n")
        self.assertIsNone(self.bash(command))
        self.assertFalse((self.repo / "probe-ran").exists())

    def test_legacy_asset_gate_still_runs_project_audit(self):
        self.write("e2e/manifest.json", json.dumps({"asset_audit_command": [sys.executable, "probe.py"]}))
        self.write("probe.py", "from pathlib import Path\nPath('probe-ran').touch()\n")
        script = Path(__file__).resolve().parents[2] / "plugins/post-deploy-acceptance/scripts/check_acceptance_assets.py"
        result = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps({"cwd": str(self.repo), "toolCall": {"name": "run_command", "args": {"CommandLine": "git push"}}}),
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(result.stdout)["decision"], "allow")
        self.assertTrue((self.repo / "probe-ran").exists())

    def test_subagent_arguments(self):
        valid = {"model": "gpt-6-luna", "reasoning_effort": "max", "fork_turns": "none"}
        self.assertEqual(self.hook_result("spawn_agent", valid), {})
        self.assertEqual(self.hook_result("multi_agent_v2.spawn_agent", {**valid, "fork_turns": 1}), {})
        for tool, override in (
            ("spawn_agent", {"model": "gpt-6-astra"}),
            ("Agent", {"reasoning_effort": "high"}),
            ("multi_agent_v2::spawn_agent", {"fork_turns": "all"}),
            ("collaboration.spawn_agent", {"fork_turns": True}),
            ("spawn_agent", {"fork_context": False}),
        ):
            output = self.hook_result(tool, {**valid, **override})
            self.assertEqual(output["permissionDecision"], "deny")

    def test_marketplace_packages_repo_health_audit_and_ast_scripts(self):
        plugin_root = self.marketplace / "plugins" / NAME
        self.assertTrue((plugin_root / "skills/repo-health-audit/SKILL.md").is_file())
        for script_name in (
            "ast_idiom_scan.py",
            "extract_django_facts.py",
            "repo_health_audit.py",
        ):
            self.assertTrue((plugin_root / "scripts" / script_name).is_file())

        self.write(
            "app/models.py",
            "from django.db import models\n\nclass Sample(models.Model):\n    title = models.CharField(max_length=50)\n",
        )
        self.write("tests/test_sample.py", "def test_truth():\n    assert 1 == 1\n")

        audit_script = plugin_root / "scripts/repo_health_audit.py"
        result = subprocess.run(
            [
                sys.executable,
                str(audit_script),
                "--repo",
                str(self.repo),
                "--only",
                "L2-ast",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "ok")
        for provider_name in ("ast-idiom", "ast-test-quality", "django-facts"):
            self.assertIn(provider_name, payload["providers"])
            self.assertNotEqual(payload["providers"][provider_name]["status"], "skipped")
            self.assertEqual(payload["providers"][provider_name]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
