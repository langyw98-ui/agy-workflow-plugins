from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugins" / "repo-health-audit"
SCRIPTS_DIR = PLUGIN_DIR / "scripts"
SCRIPT_PATH = SCRIPTS_DIR / "repo_health_audit.py"
sys.path.insert(0, str(SCRIPTS_DIR))


class RepoHealthAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name)

    def write(self, rel_path: str, content: str) -> Path:
        target = self.repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            cwd=self.repo,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def test_runs_l2_l3_l4_providers_and_aggregates_unified_report(self) -> None:
        import repo_health_audit  # noqa: E402

        self.git("init", "-q", "-b", "main")
        self.write("articles/__init__.py", "")
        self.write(
            "articles/models.py",
            """from django.db import models
from wagtail.models import Page


class ArticlePage(Page):
    slug_code = models.CharField(max_length=64, unique=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("slug_code",), name="uniq_article_slug_code")
        ]
""",
        )
        self.write(
            "articles/selectors.py",
            """from articles.models import ArticlePage

SECRET_TOKEN = "sk-AbCdEfGhIjKlMnOpQrStUvWxYz12"


def get_articles():
    # ast-audit: ignore=RAW_SQL_OR_BYPASS_ORM reason="legacy readonly query"
    _ = ArticlePage.objects.raw("SELECT 1")
    return ArticlePage.objects.filter(slug_code="hello")
""",
        )
        self.write(
            "tests/test_sample.py",
            """def test_empty_placeholder():
    pass
""",
        )
        self.write(".env", "DJANGO_SECRET_KEY=dev-only\n")
        self.write(".env.example", "DJANGO_SECRET_KEY=change-me\n")
        self.write("docs/baseline/PRD.md", "# 产品需求文档\n")
        self.write(
            "docs/README.md",
            """# 文档索引

- [产品需求](./baseline/PRD.md)
- [缺失文档](./missing-guide.md)
- [官网](https://example.com)
- [章节](#top)
""",
        )
        self.git("add", ".")
        self.git("commit", "-q", "-m", "init fixture")

        result = repo_health_audit.run_audit(self.repo)
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["contract_error"])

        # L2 django-facts snapshot
        facts = result["facts_snapshot"]
        self.assertTrue(facts)
        model_names = [m["name"] for m in facts.get("models", [])]
        self.assertIn("ArticlePage", model_names)

        # L4 baseline docs
        self.assertIn("docs/baseline/PRD.md", result["baseline_docs"])

        # Active & waived findings
        active_rules = {f["rule_id"] for f in result["findings"]}
        self.assertIn("PUBLIC_PAGE_QUERY_MISSING_LIVE", active_rules)
        self.assertIn("HOLLOW_TEST_CASE", active_rules)
        self.assertIn("TRACKED_SENSITIVE_FILE", active_rules)
        self.assertIn("HARDCODED_SECRET_CANDIDATE", active_rules)
        self.assertIn("BROKEN_DOC_LINK", active_rules)

        tracked_files = {
            f["file"] for f in result["findings"] if f["rule_id"] == "TRACKED_SENSITIVE_FILE"
        }
        self.assertIn(".env", tracked_files)
        self.assertNotIn(".env.example", tracked_files)

        waived_rules = {f["rule_id"] for f in result["waived_findings"]}
        self.assertIn("RAW_SQL_OR_BYPASS_ORM", waived_rules)

        self.assertEqual(result["summary"]["total_active"], len(result["findings"]))
        self.assertEqual(result["summary"]["total_waived"], len(result["waived_findings"]))
        self.assertGreaterEqual(result["summary"]["by_severity"]["P0"], 2)

        # CLI --format markdown & --out
        out_md = self.repo / "reports" / "health.md"
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--repo",
                str(self.repo),
                "--format",
                "markdown",
                "--out",
                str(out_md),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertTrue(out_md.is_file())
        md_text = out_md.read_text(encoding="utf-8")
        self.assertEqual(proc.stdout.strip(), md_text.strip())
        self.assertIn("PUBLIC_PAGE_QUERY_MISSING_LIVE", md_text)
        self.assertIn("docs/baseline/PRD.md", md_text)
        self.assertIn("ArticlePage", md_text)

    def test_only_and_skip_filtering(self) -> None:
        import repo_health_audit  # noqa: E402

        self.git("init", "-q", "-b", "main")
        self.write("app/__init__.py", "")
        self.write(
            "app/selectors.py",
            """class ArticlePage:
    objects = None


def bad():
    return ArticlePage.objects.filter(x=1)
""",
        )
        self.write("tests/test_empty.py", "def test_nothing():\n    pass\n")
        self.write(".env", "SECRET=1\n")
        self.write("docs/README.md", "[broken](./does-not-exist.md)\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "fixture")

        only_l3 = repo_health_audit.run_audit(self.repo, only={"L3-hygiene"})
        self.assertEqual(only_l3["providers"]["repo-hygiene"]["status"], "ok")
        self.assertEqual(only_l3["providers"]["ast-idiom"]["status"], "skipped")
        self.assertEqual(only_l3["providers"]["docs-health"]["status"], "skipped")
        self.assertTrue(only_l3["findings"])
        self.assertTrue(all(f["layer"] == "L3-hygiene" for f in only_l3["findings"]))

        skip_l4_and_test = repo_health_audit.run_audit(
            self.repo, skip={"L4-docs", "ast-test-quality"}
        )
        self.assertEqual(skip_l4_and_test["providers"]["docs-health"]["status"], "skipped")
        self.assertEqual(
            skip_l4_and_test["providers"]["ast-test-quality"]["status"], "skipped"
        )
        self.assertEqual(skip_l4_and_test["providers"]["ast-idiom"]["status"], "ok")
        layers = {f["layer"] for f in skip_l4_and_test["findings"]}
        self.assertNotIn("L4-docs", layers)
        rules = {f["rule_id"] for f in skip_l4_and_test["findings"]}
        self.assertNotIn("HOLLOW_TEST_CASE", rules)

        # CLI CSV flags
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--repo",
                str(self.repo),
                "--only",
                "L2-ast,L4-docs",
                "--skip",
                "ast-test-quality",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        cli_data = json.loads(proc.stdout)
        self.assertEqual(cli_data["providers"]["docs-health"]["status"], "ok")
        self.assertEqual(cli_data["providers"]["ast-test-quality"]["status"], "skipped")
        self.assertEqual(cli_data["providers"]["repo-hygiene"]["status"], "skipped")

    def test_project_contract_extra_checks_and_disabled_rules(self) -> None:
        import repo_health_audit  # noqa: E402

        self.write("legacy/bad.py", "import mod\nmod.x = 1\n")
        self.write("tests/test_hollow.py", "def test_pass():\n    pass\n")
        self.write("docs/README.md", "[broken](./missing.md)\n")

        heavy_marker = self.repo / "heavy_ran.marker"
        extra_unified_code = (
            "import json; "
            "print(json.dumps({'findings': [{"
            "'rule_id': 'CUSTOM_RULE', 'severity': 'P1', "
            "'file': 'app.py', 'line': 3, 'symbol': 'fn', "
            "'message': 'custom issue', 'snippet': 'fn()', "
            "'waived': False, 'waive_reason': ''}]}))"
        )
        heavy_code = (
            "from pathlib import Path; "
            f"Path({str(heavy_marker)!r}).write_text('ran', encoding='utf-8')"
        )

        contract = {
            "schema_version": 1,
            "exclude_paths": ["legacy/**"],
            "disabled_providers": ["ast-test-quality"],
            "disabled_rules": ["BROKEN_DOC_LINK"],
            "extra_checks": [
                {
                    "name": "custom-unified",
                    "layer": "L1-native",
                    "command": [sys.executable, "-c", extra_unified_code],
                    "format": "unified-json",
                    "timeout_seconds": 15,
                },
                {
                    "name": "custom-exit-fail",
                    "layer": "L1-native",
                    "command": [sys.executable, "-c", "import sys; sys.exit(2)"],
                    "format": "exit-code",
                    "timeout_seconds": 15,
                },
            ],
            "optional_heavy_checks": [
                {
                    "name": "heavy-suite",
                    "layer": "L1-native",
                    "command": [sys.executable, "-c", heavy_code],
                    "format": "exit-code",
                    "timeout_seconds": 15,
                }
            ],
        }
        self.write(".repo-health-audit.json", json.dumps(contract, ensure_ascii=False))

        res_default = repo_health_audit.run_audit(self.repo)
        self.assertFalse(heavy_marker.exists())
        self.assertEqual(res_default["providers"]["heavy-suite"]["status"], "skipped")
        self.assertEqual(res_default["providers"]["ast-test-quality"]["status"], "skipped")
        self.assertEqual(res_default["providers"]["custom-unified"]["status"], "ok")

        rules = {f["rule_id"] for f in res_default["findings"]}
        self.assertIn("CUSTOM_RULE", rules)
        self.assertNotIn("BROKEN_DOC_LINK", rules)
        self.assertNotIn("HOLLOW_TEST_CASE", rules)
        files = {f["file"] for f in res_default["findings"]}
        self.assertNotIn("legacy/bad.py", files)

        exit_fail_findings = [
            f for f in res_default["findings"] if f["provider"] == "custom-exit-fail"
        ]
        self.assertEqual(len(exit_fail_findings), 1)
        self.assertEqual(exit_fail_findings[0]["severity"], "P1")

        res_heavy = repo_health_audit.run_audit(self.repo, include_heavy=True)
        self.assertTrue(heavy_marker.exists())
        self.assertEqual(res_heavy["providers"]["heavy-suite"]["status"], "ok")

    def test_invalid_contract_and_failing_extra_check_do_not_crash(self) -> None:
        import repo_health_audit  # noqa: E402

        # 1. Malformed contract JSON still runs remaining layers
        self.write(".repo-health-audit.json", "{invalid-json")
        self.write("docs/README.md", "[broken](./missing.md)\n")

        res_bad_json = repo_health_audit.run_audit(self.repo)
        self.assertEqual(res_bad_json["status"], "ok")
        self.assertTrue(res_bad_json["contract_error"])
        self.assertTrue(res_bad_json["warnings"])
        self.assertIn("BROKEN_DOC_LINK", {f["rule_id"] for f in res_bad_json["findings"]})

        # 2. Missing command, timeout, and malformed unified-json output
        contract = {
            "schema_version": 1,
            "extra_checks": [
                {
                    "name": "missing-cmd",
                    "layer": "L1-native",
                    "command": ["nonexistent_binary_for_test_99999"],
                    "format": "exit-code",
                    "timeout_seconds": 5,
                },
                {
                    "name": "slow-cmd",
                    "layer": "L1-native",
                    "command": [sys.executable, "-c", "import time; time.sleep(5)"],
                    "format": "exit-code",
                    "timeout_seconds": 0.2,
                },
                {
                    "name": "bad-json-cmd",
                    "layer": "L1-native",
                    "command": [sys.executable, "-c", "print('not valid json')"],
                    "format": "unified-json",
                    "timeout_seconds": 5,
                },
            ],
        }
        self.write(".repo-health-audit.json", json.dumps(contract))
        res_bad_checks = repo_health_audit.run_audit(self.repo)
        self.assertEqual(res_bad_checks["status"], "ok")
        self.assertEqual(res_bad_checks["providers"]["missing-cmd"]["status"], "error")
        self.assertEqual(res_bad_checks["providers"]["slow-cmd"]["status"], "error")
        self.assertEqual(res_bad_checks["providers"]["bad-json-cmd"]["status"], "error")
        self.assertIn("BROKEN_DOC_LINK", {f["rule_id"] for f in res_bad_checks["findings"]})

    def test_plugin_json_valid(self) -> None:
        plugin_json = PLUGIN_DIR / "plugin.json"
        self.assertTrue(plugin_json.is_file())
        data = json.loads(plugin_json.read_text(encoding="utf-8"))
        self.assertEqual(data["name"], "repo-health-audit")
        self.assertTrue(data["description"].strip())
        self.assertTrue(data["version"].strip())

        self.assertFalse((PLUGIN_DIR / "hooks.json").exists())
        self.assertFalse((PLUGIN_DIR / "hooks" / "hooks.json").exists())
        self.assertTrue((PLUGIN_DIR / "rules" / "AGENTS.md").is_file())
        self.assertTrue((PLUGIN_DIR / "skills" / "repo-health-audit" / "SKILL.md").is_file())

    def test_hygiene_excludes_snapshots_dot_dirs_example_docs_and_case_insensitive_waivers(self) -> None:
        import repo_health_audit  # noqa: E402

        self.git("init", "-q", "-b", "main")
        self.write(
            "docs/learning/lessons/01-m0-runnable-site-skeleton/snapshots/.env.example.md",
            "# env example\nSECRET_TOKEN = 'sk-AbCdEfGhIjKlMnOpQrStUvWxYz12'\n",
        )
        self.write(".env.example.md", "# root env example\n")
        self.write(".env.example.local", "DJANGO_SECRET_KEY=placeholder\n")
        self.write(".env.template.txt", "DJANGO_SECRET_KEY=placeholder\n")
        self.write(".env.production", "DJANGO_SECRET_KEY=real-prod-secret\n")
        self.write(
            ".uv-cache/archive/token.py",
            'LEAK = "sk-AbCdEfGhIjKlMnOpQrStUvWxYz12"\n',
        )
        self.write(
            "app/config.py",
            '# ast-audit: ignore=hardcoded_secret_candidate reason="lowercase waiver"\n'
            'TEST_KEY = "sk-AbCdEfGhIjKlMnOpQrStUvWxYz12"\n',
        )
        self.write("docs/README.md", "[broken](./missing.md)\n")
        self.write(
            ".repo-health-audit.json",
            json.dumps({"disabled_rules": ["broken_doc_link"]}),
        )
        self.git("add", "-f", ".env.production", ".env.example.md", ".env.example.local", ".env.template.txt", "docs/learning/lessons/01-m0-runnable-site-skeleton/snapshots/.env.example.md", "app/config.py", "docs/README.md", ".repo-health-audit.json")
        self.git("commit", "-q", "-m", "hygiene regression")

        result = repo_health_audit.run_audit(self.repo, only={"L3-hygiene", "L4-docs"})
        active_tracked = {
            f["file"] for f in result["findings"] if f["rule_id"] == "TRACKED_SENSITIVE_FILE"
        }
        self.assertEqual(active_tracked, {".env.production"})

        active_secrets = [
            f for f in result["findings"] if f["rule_id"] == "HARDCODED_SECRET_CANDIDATE"
        ]
        self.assertEqual(active_secrets, [])

        waived_rules = {f["rule_id"] for f in result["waived_findings"]}
        self.assertIn("HARDCODED_SECRET_CANDIDATE", waived_rules)

        active_doc_links = [
            f for f in result["findings"] if f["rule_id"] == "BROKEN_DOC_LINK"
        ]
        self.assertEqual(active_doc_links, [])

    def test_git_hotspots_ranks_existing_files_respects_excludes_and_skips_non_git(self) -> None:
        import repo_health_audit  # noqa: E402

        # Non-git directory gracefully skips git-hotspots
        self.write("app/main.py", "x = 1\n")
        res_non_git = repo_health_audit.run_audit(self.repo, only={"git-hotspots"})
        self.assertEqual(res_non_git["providers"]["git-hotspots"]["status"], "skipped")
        self.assertEqual(res_non_git["git_hotspots"], [])

        # Git repository ranks existing files by commit frequency and filters deleted/excluded files
        self.git("init", "-q", "-b", "main")
        self.write(".repo-health-audit.json", json.dumps({"exclude_paths": ["ignored/**"]}))
        self.write("app/hot.py", "v = 1\n")
        self.write("app/cold.py", "v = 1\n")
        self.write("app/deleted.py", "v = 1\n")
        self.write("ignored/noisy.py", "v = 1\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "c1")

        self.write("app/hot.py", "v = 2\n")
        self.write("ignored/noisy.py", "v = 2\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "c2")

        self.write("app/hot.py", "v = 3\n")
        (self.repo / "app/deleted.py").unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c3")

        res_git = repo_health_audit.run_audit(self.repo, only={"git-hotspots"})
        self.assertEqual(res_git["providers"]["git-hotspots"]["status"], "ok")
        self.assertEqual(res_git["findings"], [])

        hotspots = res_git["git_hotspots"]
        self.assertGreaterEqual(len(hotspots), 2)
        self.assertEqual(hotspots[0], {"file": "app/hot.py", "commits": 3})
        hotspot_files = {item["file"] for item in hotspots}
        self.assertIn("app/cold.py", hotspot_files)
        self.assertNotIn("app/deleted.py", hotspot_files)
        self.assertNotIn("ignored/noisy.py", hotspot_files)

        md = repo_health_audit.format_markdown(res_git)
        self.assertIn("L3 Git 修改热点 Top 10", md)
        self.assertIn("`app/hot.py`", md)


if __name__ == "__main__":
    unittest.main()
