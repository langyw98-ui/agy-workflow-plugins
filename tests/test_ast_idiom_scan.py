from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "plugins" / "framework-idiom-review" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import ast_idiom_scan  # noqa: E402


class AstIdiomScanTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name)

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

    def test_detects_all_seven_idiom_rules(self) -> None:
        self.write(
            "articles/selectors.py",
            """from django.db import connection, models
from django import forms
import third_party_mod
from external_pkg._internal import secret_fn


class HelpPanel:
    pass


class Page:
    pass


class ArticlePage(Page):
    pass


class StringTranslation:
    pass


@hooks.register("register_admin_urls", order=-1)
def preempt_hook():
    return []


class SampleService:
    @classmethod
    def ok_classmethod(cls):
        return cls._x

    def ok_methods(self, other, items):
        self._helper()
        super()._y()
        _ = other.__str__()
        _ = other._private_attr
        _ = getattr(self, "_prefetched_objects_cache", {})
        secret_fn()
        third_party_mod.fn = lambda: None
        setattr(third_party_mod, "other", 1)
        ArticlePage.objects.raw("SELECT 1")
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM foo")
        StringTranslation.objects.filter(id=1).update(text="x")
        ArticlePage.objects.filter(slug="draft")
        for item in items:
            ArticlePage.objects.live().filter(id=item)
        for p in ArticlePage.objects.live():
            _ = p
        _ = ArticlePage.objects.live().filter(slug="ok")
        _ = ArticlePage.objects.public()


class CustomHelpPanel(HelpPanel):
    def render_custom(self):
        return "custom"


class ArticleForm(forms.Form):
    url = models.URLField()
    safe_url = models.URLField(assume_scheme="https")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.data = self.data.copy()
""",
        )

        result = ast_idiom_scan.scan_repository(self.repo, mode="full")
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["provider"], "ast-idiom")
        self.assertEqual(result["layer"], "L2-ast")
        self.assertEqual(result["mode"], "full")
        self.assertEqual(result["status"], "ok")

        findings = result["findings"]
        rule_ids = {f["rule_id"] for f in findings}
        expected_rules = {
            "WAGTAIL_HOOK_PREEMPT",
            "PRIVATE_API_ACCESS",
            "MONKEY_PATCH",
            "RAW_SQL_OR_BYPASS_ORM",
            "PUBLIC_PAGE_QUERY_MISSING_LIVE",
            "LOOP_ORM_QUERY",
            "NON_IDIOMATIC_PANEL_OR_FIELD",
        }
        self.assertTrue(expected_rules.issubset(rule_ids), f"Missing rules: {expected_rules - rule_ids}")

        # Verify severity mapping
        by_rule: dict[str, list[dict]] = {}
        for f in findings:
            by_rule.setdefault(f["rule_id"], []).append(f)
            self.assertNotIn("\\", f["file"])
            self.assertEqual(f["file"], "articles/selectors.py")

        self.assertEqual(by_rule["WAGTAIL_HOOK_PREEMPT"][0]["severity"], "P1")
        self.assertEqual(by_rule["MONKEY_PATCH"][0]["severity"], "P1")
        self.assertEqual(by_rule["RAW_SQL_OR_BYPASS_ORM"][0]["severity"], "P1")
        self.assertEqual(by_rule["PUBLIC_PAGE_QUERY_MISSING_LIVE"][0]["severity"], "P1")
        self.assertEqual(by_rule["LOOP_ORM_QUERY"][0]["severity"], "P1")
        self.assertEqual(by_rule["NON_IDIOMATIC_PANEL_OR_FIELD"][0]["severity"], "P2")

        # Verify no false positives for self._helper(), cls._x, super()._y(), __str__()
        private_snippets = "\n".join(f["snippet"] for f in by_rule["PRIVATE_API_ACCESS"])
        self.assertNotIn("self._helper", private_snippets)
        self.assertNotIn("super()._y", private_snippets)
        self.assertNotIn("__str__", private_snippets)
        # Positive PRIVATE_API_ACCESS hits: other._private_attr, getattr(self, "_prefetched_objects_cache", {}), _internal import
        self.assertGreaterEqual(len(by_rule["PRIVATE_API_ACCESS"]), 3)

        # Verify ArticlePage.objects.live().filter(...) and .public() were not flagged
        missing_live_lines = [f["line"] for f in by_rule["PUBLIC_PAGE_QUERY_MISSING_LIVE"]]
        self.assertEqual(len(missing_live_lines), 1)

        # Verify LOOP_ORM_QUERY only hit the loop body query, not `for p in ArticlePage.objects.live():`
        self.assertEqual(len(by_rule["LOOP_ORM_QUERY"]), 1)

        # Verify NON_IDIOMATIC_PANEL_OR_FIELD hits all 3 subcases and skips assume_scheme="https"
        non_idiomatic_snippets = "\n".join(f["snippet"] for f in by_rule["NON_IDIOMATIC_PANEL_OR_FIELD"])
        self.assertNotIn("assume_scheme", non_idiomatic_snippets)
        self.assertEqual(len(by_rule["NON_IDIOMATIC_PANEL_OR_FIELD"]), 3)

    def test_dead_code_candidate_and_django_whitelist(self) -> None:
        self.write(
            "core/models.py",
            """from wagtail import hooks
from wagtail.models import Page

LEGACY_FLAG = 1
ACTIVE_LIMIT = 10


def _unused_helper():
    return 42


def used_helper():
    return ACTIVE_LIMIT


@hooks.register("construct_main_menu")
def modify_menu(request, menu_items):
    return menu_items


class MyPage(Page):
    def get_context(self, request, *args, **kwargs):
        return super().get_context(request, *args, **kwargs)

    @property
    def hero_summary(self):
        return "summary"
""",
        )
        self.write(
            "core/views.py",
            """from core.models import MyPage, used_helper


def index(request):
    return used_helper(), MyPage
""",
        )
        self.write(
            "core/urls.py",
            """from django.urls import path
from core.views import index

urlpatterns = [path("", index, name="index")]
""",
        )
        self.write(
            "templates/home.html",
            """<h1>{{ page.hero_summary }}</h1>""",
        )

        result = ast_idiom_scan.scan_repository(self.repo, mode="full")
        dead_findings = [f for f in result["findings"] if f["rule_id"] == "DEAD_CODE_CANDIDATE"]
        dead_symbols = {f["symbol"] for f in dead_findings}
        self.assertEqual(dead_symbols, {"_unused_helper", "LEGACY_FLAG"})
        for f in dead_findings:
            self.assertEqual(f["severity"], "P2")

    def test_inline_waiver_comment(self) -> None:
        self.write(
            "app/hooks.py",
            """@hooks.register("before_edit_page", order=-1)  # ast-audit: ignore=WAGTAIL_HOOK_PREEMPT reason="Spec已确认"
def custom_hook(request, page):
    return None


def raw_reader(cursor):
    # ast-audit: ignore=RAW_SQL_OR_BYPASS_ORM 历史迁移兼容
    return cursor.execute("SELECT 1")
""",
        )

        result = ast_idiom_scan.scan_repository(
            self.repo,
            mode="full",
            disabled_rules={"DEAD_CODE_CANDIDATE"},
        )
        findings = result["findings"]
        self.assertEqual(len(findings), 2)
        for f in findings:
            self.assertTrue(f["waived"])
        reasons = {f["rule_id"]: f["waive_reason"] for f in findings}
        self.assertEqual(reasons["WAGTAIL_HOOK_PREEMPT"], "Spec已确认")
        self.assertEqual(reasons["RAW_SQL_OR_BYPASS_ORM"], "历史迁移兼容")
        self.assertEqual(result["summary"]["total"], 2)
        self.assertEqual(result["summary"]["active"], 0)
        self.assertEqual(result["summary"]["waived"], 2)
        self.assertEqual(result["summary"]["by_severity"], {"P0": 0, "P1": 0, "P2": 0})

    def test_incremental_mode_respects_git_diff_and_non_git_fallback(self) -> None:
        # 1. Git repository incremental mode
        self.git("init", "-q", "-b", "main")
        self.write(
            "legacy.py",
            """@hooks.register("x", order=-1)
def old_bad():
    pass
""",
        )
        self.git("add", "legacy.py")
        self.git("commit", "-q", "-m", "initial")

        self.write(
            "feature.py",
            """def run_patch(mod):
    pass


import some_mod
some_mod.target = 123
""",
        )
        self.git("add", "feature.py")
        self.git("commit", "-q", "-m", "add feature")

        result = ast_idiom_scan.scan_repository(self.repo, mode="incremental")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["mode"], "incremental")
        files = {f["file"] for f in result["findings"]}
        self.assertEqual(files, {"feature.py"})

        # 2. Non-git directory fallback
        with tempfile.TemporaryDirectory() as non_git_tmp:
            non_git_dir = Path(non_git_tmp)
            (non_git_dir / "sample.py").write_text("x = 1\n", encoding="utf-8")
            fallback_res = ast_idiom_scan.scan_repository(non_git_dir, mode="incremental")
            self.assertEqual(fallback_res["status"], "ok")
            self.assertEqual(fallback_res["mode"], "incremental")
            self.assertIsInstance(fallback_res["findings"], list)

    def test_handles_syntax_error_and_non_utf8_files(self) -> None:
        self.write("bad_syntax.py", "def broken(:\n    pass\n")
        self.write_bytes("bad_encoding.py", b"\xff\xfe\x00\x80def nope(): pass\n")
        self.write(
            "good.py",
            """import ext_mod
ext_mod.patched = True
""",
        )

        result = ast_idiom_scan.scan_repository(
            self.repo,
            mode="full",
            disabled_rules={"DEAD_CODE_CANDIDATE"},
        )
        self.assertEqual(result["status"], "ok")
        self.assertGreaterEqual(len(result["warnings"]), 2)
        self.assertEqual(len(result["findings"]), 1)
        self.assertEqual(result["findings"][0]["file"], "good.py")
        self.assertEqual(result["findings"][0]["rule_id"], "MONKEY_PATCH")

    def test_cli_json_and_markdown_output(self) -> None:
        self.write(
            "app/mod.py",
            """import ext_mod
ext_mod.patched = True
""",
        )
        script = SCRIPTS_DIR / "ast_idiom_scan.py"
        proc_json = subprocess.run(
            [sys.executable, str(script), "--repo", str(self.repo), "--mode", "full", "--format", "json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        data = json.loads(proc_json.stdout)
        self.assertEqual(data["provider"], "ast-idiom")

        proc_md = subprocess.run(
            [sys.executable, str(script), "--repo", str(self.repo), "--mode", "full", "--format", "markdown"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("MONKEY_PATCH", proc_md.stdout)

    def test_prunes_dot_hidden_dirs_and_handles_external_symlink(self) -> None:
        from unittest import mock

        self.write(
            ".uv-cache/archive/ruff/_find_ruff.py",
            """def broken(obj):
    return obj._framework
""",
        )
        self.write(
            ".ruff_cache/cached.py",
            """import ext_mod
ext_mod.x = 1
""",
        )
        self.write(
            "app/models.py",
            """from django.db import models


class CleanModel(models.Model):
    name = models.CharField(max_length=50)
""",
        )

        # Simulate an external symlink pointing outside repo_root
        with tempfile.TemporaryDirectory() as outside_tmp:
            outside_file = Path(outside_tmp) / "outside.py"
            outside_file.write_text("x = 1\n", encoding="utf-8")
            link_path = self.repo / "app" / "ext_link.py"
            created_real_symlink = False
            try:
                link_path.symlink_to(outside_file)
                created_real_symlink = True
            except OSError:
                pass

            if not created_real_symlink:
                # Fallback mock: pretend app/ext_link.py resolves outside repo_root
                self.write("app/ext_link.py", "import ext_mod\next_mod.y = 2\n")
                orig_resolve = Path.resolve

                def fake_resolve(path_obj: Path, *args, **kwargs):
                    if path_obj.name == "ext_link.py":
                        return outside_file
                    return orig_resolve(path_obj, *args, **kwargs)

                with mock.patch.object(Path, "resolve", fake_resolve):
                    result = ast_idiom_scan.scan_repository(self.repo, mode="full")
            else:
                result = ast_idiom_scan.scan_repository(self.repo, mode="full")

        self.assertEqual(result["status"], "ok")
        files = {f["file"] for f in result["findings"]}
        self.assertFalse(any(p.startswith(".") for p in files), f"Unexpected hidden files: {files}")
        self.assertNotIn("app/ext_link.py", files)

    def test_exempts_django_meta_wagtail_attrs_and_string_references(self) -> None:
        self.write(
            "config/settings.py",
            """MIDDLEWARE = [
    "articles.middleware.WagtailAdminDefaultLanguageMiddleware",
]
TRANSLATOR_CLASS = "articles.translator.OpenAIMachineTranslator"
""",
        )
        self.write(
            "articles/middleware.py",
            """class WagtailAdminDefaultLanguageMiddleware:
    def __call__(self, request):
        return request
""",
        )
        self.write(
            "articles/translator.py",
            """class OpenAIMachineTranslator:
    def translate(self, text):
        return text
""",
        )
        self.write(
            "articles/models.py",
            """from django.db import models


class ArticlePage(models.Model):
    @property
    def translations_summary(self):
        return "2 langs"

    def inspect_meta(self, other):
        _ = self._meta.fields
        _ = other._meta.model_name
        _ = getattr(other, "_meta", None)
        return other._real_private
""",
        )
        self.write(
            "articles/wagtail_hooks.py",
            """from articles.models import ArticlePage

COLUMNS = ["translations_summary"]


class ArticleMenu:
    @property
    def registered_menu_items(self):
        return []

    @property
    def media(self):
        return None


class TaxonomyViewSet:
    @property
    def permission_policy(self):
        return None
""",
        )

        result = ast_idiom_scan.scan_repository(self.repo, mode="full")
        findings = result["findings"]

        private_hits = [f for f in findings if f["rule_id"] == "PRIVATE_API_ACCESS"]
        self.assertEqual(len(private_hits), 1)
        self.assertIn("_real_private", private_hits[0]["snippet"])

        dead_hits = [f for f in findings if f["rule_id"] == "DEAD_CODE_CANDIDATE"]
        dead_symbols = {f["symbol"] for f in dead_hits}
        for expected_exempt in (
            "WagtailAdminDefaultLanguageMiddleware",
            "OpenAIMachineTranslator",
            "ArticlePage.translations_summary",
            "ArticleMenu.registered_menu_items",
            "ArticleMenu.media",
            "TaxonomyViewSet.permission_policy",
        ):
            self.assertNotIn(expected_exempt, dead_symbols)


if __name__ == "__main__":
    unittest.main()
