from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "plugins" / "post-deploy-acceptance" / "scripts"
SCRIPT_PATH = SCRIPTS_DIR / "check_acceptance_assets.py"
sys.path.insert(0, str(SCRIPTS_DIR))

import check_acceptance_assets  # noqa: E402


class CheckAcceptanceAssetsAstTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name)
        self.git("init", "-q", "-b", "main")

    def write(self, rel_path: str, content: str) -> Path:
        target = self.repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def write_bytes(self, rel_path: str, data: bytes) -> Path:
        target = self.repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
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

    def _run_hook(self, command_line: str = "git push", *, builtin_only: bool = True) -> dict:
        cmd = [sys.executable, str(SCRIPT_PATH)]
        if builtin_only:
            cmd.append("--builtin-only")
        payload = {
            "cwd": str(self.repo),
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": command_line},
            },
        }
        proc = subprocess.run(
            cmd,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return json.loads(proc.stdout)

    def _setup_single_feedback(self, asset_type: str, asset_ref: str) -> None:
        self.write("e2e/manifest.json", json.dumps({"schema_version": 1}))
        self.write(
            "docs/superpowers/evidence/01-acceptance-feedback.md",
            (
                "### BUG-001：验收测试沉淀校验\n"
                "- **状态**：已修复\n"
                f"- **沉淀类型**：{asset_type}\n"
                f"- **资产引用**：`{asset_ref}`\n"
            ),
        )

    def test_rejects_hollow_pass_ellipsis_and_unconditional_skip(self) -> None:
        self.write(
            "tests/test_hollow.py",
            """import pytest
import unittest


def test_only_pass():
    pass


def test_docstring_and_ellipsis():
    \"\"\"Placeholder test.\"\"\"
    ...


def test_bare_return():
    return


def test_no_assertions():
    x = 1
    y = x + 2


@pytest.mark.skip(reason="todo later")
def test_unconditional_pytest_skip():
    assert 1 == 1


@unittest.skip("not implemented")
def test_unconditional_unittest_skip():
    assert 1 == 1


def _empty_helper():
    x = 42


def test_calls_hollow_helper():
    _empty_helper()
""",
        )

        hollow_cases = [
            ("unit_only", "tests/test_hollow.py::test_only_pass"),
            ("unit_only", "tests/test_hollow.py::test_docstring_and_ellipsis"),
            ("unit_only", "tests/test_hollow.py::test_bare_return"),
            ("unit_only", "tests/test_hollow.py::test_no_assertions"),
            ("e2e_case", "tests/test_hollow.py::test_unconditional_pytest_skip"),
            ("unit_only", "tests/test_hollow.py::test_unconditional_unittest_skip"),
            ("unit_only", "tests/test_hollow.py::test_calls_hollow_helper"),
        ]
        for asset_type, asset_ref in hollow_cases:
            with self.subTest(asset_ref=asset_ref):
                self._setup_single_feedback(asset_type, asset_ref)
                decision = self._run_hook()
                self.assertEqual(decision["decision"], "deny", f"Expected deny for {asset_ref}")
                self.assertTrue(decision.get("reason"))

    def test_allows_real_assertions_pytest_raises_expect_and_helper_assert(self) -> None:
        self.write(
            "tests/test_valid.py",
            """import pytest
import unittest
from playwright.sync_api import expect


def assert_valid_response(resp):
    assert resp["ok"] is True


def _local_helper_with_assert(val):
    assert val > 0


def test_plain_assert():
    result = 2 + 2
    assert result == 4


def test_pytest_raises():
    with pytest.raises(ValueError):
        int("bad")


class MyUnitTest(unittest.TestCase):
    def test_self_assert_equal(self):
        self.assertEqual(1 + 1, 2)

    def _check_positive(self, value):
        self.assertGreater(value, 0)

    def test_calls_same_class_helper(self):
        self._check_positive(5)


def test_playwright_expect(page):
    expect(page.locator("h1")).to_be_visible()


def test_django_num_queries(django_assert_num_queries):
    with django_assert_num_queries(1):
        pass


def test_calls_assert_prefix_helper():
    assert_valid_response({"ok": True})


def test_calls_same_file_helper():
    _local_helper_with_assert(3)


@pytest.mark.skipif(True, reason="conditional env")
def test_conditional_skipif():
    assert True


@unittest.skipIf(True, "os specific")
def test_conditional_unittest_skipif():
    assert True


@unittest.skipUnless(False, "cond")
def test_conditional_unittest_skipunless():
    assert True


def test_pytest_warns_and_fail_and_django_helpers():
    with pytest.warns(UserWarning):
        pass
    assertContains(None, "ok")
""",
        )

        valid_cases = [
            ("unit_only", "tests/test_valid.py::test_plain_assert"),
            ("unit_only", "tests/test_valid.py::test_pytest_raises"),
            ("unit_only", "tests/test_valid.py::MyUnitTest::test_self_assert_equal"),
            ("unit_only", "tests/test_valid.py::MyUnitTest::test_calls_same_class_helper"),
            ("e2e_case", "tests/test_valid.py::test_playwright_expect"),
            ("unit_only", "tests/test_valid.py::test_django_num_queries"),
            ("unit_only", "tests/test_valid.py::test_calls_assert_prefix_helper"),
            ("unit_only", "tests/test_valid.py::test_calls_same_file_helper"),
            ("unit_only", "tests/test_valid.py::test_conditional_skipif"),
            ("unit_only", "tests/test_valid.py::test_conditional_unittest_skipif"),
            ("unit_only", "tests/test_valid.py::test_conditional_unittest_skipunless"),
            ("unit_only", "tests/test_valid.py::test_pytest_warns_and_fail_and_django_helpers"),
        ]
        for asset_type, asset_ref in valid_cases:
            with self.subTest(asset_ref=asset_ref):
                self._setup_single_feedback(asset_type, asset_ref)
                decision = self._run_hook()
                self.assertEqual(
                    decision["decision"],
                    "allow",
                    f"Expected allow for {asset_ref}, got: {decision}",
                )

    def test_audit_all_tests_cli_outputs_unified_schema(self) -> None:
        self.write(
            "tests/test_sample.py",
            """import pytest


def test_empty():
    pass


# ast-audit: ignore=HOLLOW_TEST_CASE reason="待下期补全"
def test_waived_above():
    ...


def test_waived_inline():  # ast-audit: ignore=HOLLOW_TEST_CASE "历史占位"
    return


async def test_async_no_assert():
    value = 1


class TestSuite:
    def test_method_hollow(self):
        \"\"\"Only docstring.\"\"\"
        pass

    def test_method_real(self):
        assert 1 == 1
""",
        )
        self.write(
            "e2e/test_flow.py",
            """import pytest


@pytest.mark.skip
def test_skipped_e2e():
    assert True
""",
        )
        # Ignored directories
        self.write("e2e/runs/run_001/test_ignored.py", "def test_ignored():\n    pass\n")
        self.write("tests/__pycache__/test_cached.py", "def test_cached():\n    pass\n")
        # Broken files should be recorded in warnings without crashing
        self.write("tests/test_bad_syntax.py", "def broken(:\n    pass\n")
        self.write_bytes("tests/test_bad_encoding.py", b"\xff\xfe\x00\x80def test_x(): pass\n")

        # Direct Python API check
        api_result = check_acceptance_assets.audit_all_tests(self.repo)
        self.assertEqual(api_result["schema_version"], 1)
        self.assertEqual(api_result["provider"], "ast-test-quality")
        self.assertEqual(api_result["layer"], "L2-ast")
        self.assertEqual(api_result["mode"], "full")
        self.assertEqual(api_result["status"], "ok")

        # CLI JSON output check
        proc_json = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--audit-all-tests",
                "--repo",
                str(self.repo),
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        data = json.loads(proc_json.stdout)
        self.assertEqual(data["provider"], "ast-test-quality")
        self.assertEqual(data["layer"], "L2-ast")
        self.assertEqual(data["summary"]["total"], 6)
        self.assertEqual(data["summary"]["active"], 4)
        self.assertEqual(data["summary"]["waived"], 2)
        self.assertEqual(data["summary"]["by_severity"], {"P0": 0, "P1": 4, "P2": 0})
        self.assertGreaterEqual(len(data["warnings"]), 2)

        symbols = {(f["file"], f["symbol"]): f for f in data["findings"]}
        self.assertIn(("tests/test_sample.py", "test_empty"), symbols)
        self.assertIn(("tests/test_sample.py", "test_waived_above"), symbols)
        self.assertIn(("tests/test_sample.py", "test_waived_inline"), symbols)
        self.assertIn(("tests/test_sample.py", "test_async_no_assert"), symbols)
        self.assertIn(("tests/test_sample.py", "TestSuite.test_method_hollow"), symbols)
        self.assertIn(("e2e/test_flow.py", "test_skipped_e2e"), symbols)

        self.assertNotIn(("tests/test_sample.py", "TestSuite.test_method_real"), symbols)
        self.assertNotIn(("e2e/runs/run_001/test_ignored.py", "test_ignored"), symbols)
        self.assertNotIn(("tests/__pycache__/test_cached.py", "test_cached"), symbols)

        self.assertTrue(symbols[("tests/test_sample.py", "test_waived_above")]["waived"])
        self.assertEqual(
            symbols[("tests/test_sample.py", "test_waived_above")]["waive_reason"],
            "待下期补全",
        )
        self.assertTrue(symbols[("tests/test_sample.py", "test_waived_inline")]["waived"])
        self.assertEqual(
            symbols[("tests/test_sample.py", "test_waived_inline")]["waive_reason"],
            "历史占位",
        )

        sample_finding = symbols[("tests/test_sample.py", "test_empty")]
        self.assertEqual(sample_finding["rule_id"], "HOLLOW_TEST_CASE")
        self.assertEqual(sample_finding["severity"], "P1")
        self.assertEqual(sample_finding["provider"], "ast-test-quality")
        self.assertEqual(sample_finding["layer"], "L2-ast")
        self.assertEqual(sample_finding["snippet"], "def test_empty():")
        self.assertFalse(sample_finding["waived"])

        # CLI Markdown output check
        proc_md = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--audit-all-tests",
                "--repo",
                str(self.repo),
                "--format",
                "markdown",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("HOLLOW_TEST_CASE", proc_md.stdout)
        self.assertIn("test_empty", proc_md.stdout)
        self.assertIn("待下期补全", proc_md.stdout)

    def test_backward_compatible_skip_env_and_no_manifest(self) -> None:
        self.assertEqual(self._run_hook("git push")["decision"], "allow")
        self.write("tests/test_hollow.py", "def test_empty():\n    pass\n")
        self._setup_single_feedback("unit_only", "tests/test_hollow.py::test_empty")
        self.assertEqual(self._run_hook("git push")["decision"], "deny")
        self.assertEqual(
            self._run_hook("SKIP_ACCEPTANCE_ASSET_AUDIT=1 git push")["decision"],
            "allow",
        )


if __name__ == "__main__":
    unittest.main()
