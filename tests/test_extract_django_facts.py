from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "plugins" / "spec-reconciliation" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import extract_django_facts  # noqa: E402


class ExtractDjangoFactsTests(unittest.TestCase):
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

    def test_extracts_models_fields_and_unique_constraints(self) -> None:
        self.write("articles/__init__.py", "")
        self.write(
            "articles/models.py",
            """from django.db import models
from modelcluster.models import ClusterableModel
from wagtail.models import Page, TranslatableMixin


class ArticleCategory(TranslatableMixin, models.Model):
    slug = models.SlugField(max_length=120, unique=False, null=False, blank=False)
    title = models.CharField(max_length=200, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("slug", "locale"),
                name="uniq_slug_locale",
            )
        ]
        indexes = [
            models.Index(fields=["title"], name="idx_category_title")
        ]


class ArticlePage(Page):
    category = models.ForeignKey(
        ArticleCategory,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    summary = models.TextField(default="", blank=True)


class EditorialBundle(ClusterableModel):
    code = models.CharField(max_length=64, unique=True)
    region = models.CharField(max_length=32)

    class Meta:
        unique_together = (("code", "region"),)
""",
        )
        # Ignored directories must not pollute models or directory_tree
        self.write(
            "articles/migrations/0001_initial.py",
            """from django.db import models


class MigrationModel(models.Model):
    name = models.CharField(max_length=50)
""",
        )
        self.write(
            "articles/tests/test_models.py",
            """from django.db import models


class TestOnlyModel(models.Model):
    x = models.IntegerField()
""",
        )
        self.write(
            "articles/schemas.py",
            """from pydantic import BaseModel, Field


class ArticleSchema(BaseModel):
    title: str = Field(...)
""",
        )

        result = extract_django_facts.extract_django_facts(self.repo)
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["provider"], "django-facts")
        self.assertEqual(result["layer"], "L2-ast")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["warnings"], [])

        # Excluded dirs must not appear in directory_tree
        tree_joined = "\n".join(result["directory_tree"])
        self.assertIn("articles/", result["directory_tree"])
        self.assertIn("articles/models.py", result["directory_tree"])
        self.assertNotIn("migrations", tree_joined)
        self.assertNotIn("tests/", tree_joined)

        models_by_name = {m["name"]: m for m in result["models"]}
        self.assertEqual(
            set(models_by_name.keys()),
            {"ArticleCategory", "ArticlePage", "EditorialBundle"},
        )

        cat = models_by_name["ArticleCategory"]
        self.assertEqual(cat["app"], "articles")
        self.assertEqual(cat["file"], "articles/models.py")
        self.assertEqual(cat["bases"], ["TranslatableMixin", "models.Model"])

        cat_fields = {f["name"]: f for f in cat["fields"]}
        self.assertIn("slug", cat_fields)
        self.assertEqual(cat_fields["slug"]["field_type"], "models.SlugField")
        self.assertEqual(
            cat_fields["slug"]["options"],
            {"max_length": "120", "unique": "False", "null": "False", "blank": "False"},
        )
        self.assertEqual(cat_fields["title"]["options"]["db_index"], "True")

        self.assertEqual(
            cat["meta"]["constraints"],
            [
                {
                    "type": "UniqueConstraint",
                    "fields": ["slug", "locale"],
                    "name": "uniq_slug_locale",
                    "condition": "",
                }
            ],
        )
        self.assertEqual(
            cat["meta"]["indexes"],
            [{"type": "Index", "fields": ["title"], "name": "idx_category_title"}],
        )

        page = models_by_name["ArticlePage"]
        self.assertEqual(page["bases"], ["Page"])
        page_fields = {f["name"]: f for f in page["fields"]}
        self.assertEqual(page_fields["category"]["field_type"], "models.ForeignKey")
        self.assertEqual(page_fields["category"]["options"]["to"], "ArticleCategory")
        self.assertEqual(page_fields["category"]["options"]["on_delete"], "models.PROTECT")
        self.assertEqual(page_fields["category"]["options"]["null"], "True")
        self.assertEqual(page_fields["summary"]["options"]["default"], "''")

        bundle = models_by_name["EditorialBundle"]
        self.assertEqual(bundle["meta"]["unique_together"], [["code", "region"]])

    def test_extracts_urls_permissions_and_role_constants(self) -> None:
        self.write("config/__init__.py", "")
        self.write(
            "config/urls.py",
            """from django.urls import include, path, re_path
from wagtail.admin import urls as wagtailadmin_urls

urlpatterns = [
    path("admin/", include(wagtailadmin_urls)),
]
urlpatterns += [
    re_path(r"^api/v1/health/$", health_view, name="api-health"),
]
""",
        )
        self.write("articles/__init__.py", "")
        self.write(
            "articles/urls.py",
            """from django.urls import path
from . import views

urlpatterns = [
    path("edit/<int:pk>/", views.edit_view, name="article-edit"),
]
""",
        )
        self.write(
            "articles/views.py",
            """from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth.mixins import LoginRequiredMixin
from wagtail.viewsets.model import ModelViewSet


@login_required
@permission_required("articles.change_articlepage")
def edit_view(request, pk):
    return None


class ReviewQueueView(LoginRequiredMixin, SuperuserOnlyMixin):
    pass


class ConfigViewSet(ModelViewSet):
    permission_policy = ModelPermissionPolicy(ArticleCategory)
""",
        )
        self.write(
            "articles/permissions.py",
            """EDITOR_GROUP_NAME = "Editors"
REVIEWER_GROUP_NAME = "Reviewers"
ROLE_CAPABILITIES = ("publish", "translate")
helper_var = "ignored"
""",
        )

        result = extract_django_facts.extract_django_facts(self.repo)
        self.assertEqual(result["status"], "ok")

        # URLs
        urls = result["urls"]
        self.assertEqual(len(urls), 3)
        routes = {(u["file"], u["func"], u["route"], u["name"]): u for u in urls}
        self.assertIn(("config/urls.py", "path", "admin/", ""), routes)
        self.assertIn(("config/urls.py", "re_path", "^api/v1/health/$", "api-health"), routes)
        self.assertIn(("articles/urls.py", "path", "edit/<int:pk>/", "article-edit"), routes)
        self.assertIn("wagtailadmin_urls", routes[("config/urls.py", "path", "admin/", "")]["view"])

        # Permissions
        perms = result["permissions"]
        perm_keys = {(p["file"], p["target"], p["kind"]) for p in perms}
        self.assertIn(("articles/views.py", "edit_view", "decorator"), perm_keys)
        self.assertIn(("articles/views.py", "ReviewQueueView", "mixin"), perm_keys)
        self.assertIn(("articles/views.py", "ConfigViewSet", "permission_policy"), perm_keys)

        dec_details = [p["detail"] for p in perms if p["target"] == "edit_view"]
        self.assertTrue(any("login_required" in d for d in dec_details))
        self.assertTrue(any("articles.change_articlepage" in d for d in dec_details))

        mixin_details = [p["detail"] for p in perms if p["target"] == "ReviewQueueView"]
        self.assertIn("LoginRequiredMixin", mixin_details)
        self.assertIn("SuperuserOnlyMixin", mixin_details)

        policy_details = [p["detail"] for p in perms if p["target"] == "ConfigViewSet"]
        self.assertTrue(any("ModelPermissionPolicy" in d for d in policy_details))

        # Role constants
        consts = {c["name"]: c for c in result["role_constants"]}
        self.assertEqual(
            set(consts.keys()),
            {"EDITOR_GROUP_NAME", "REVIEWER_GROUP_NAME", "ROLE_CAPABILITIES"},
        )
        self.assertEqual(consts["EDITOR_GROUP_NAME"]["file"], "articles/permissions.py")
        self.assertEqual(consts["EDITOR_GROUP_NAME"]["value"], "'Editors'")

        # --apps filtering only scans requested apps
        filtered = extract_django_facts.extract_django_facts(self.repo, apps=["articles"])
        self.assertTrue(all(u["file"].startswith("articles/") for u in filtered["urls"]))

    def test_markdown_format_and_bad_file_resilience(self) -> None:
        self.write("broken_app/__init__.py", "")
        self.write("broken_app/models.py", "class Broken(models.Model:\n    pass\n")
        self.write_bytes("broken_app/views.py", b"\xff\xfe\x00\x80def bad(): pass\n")
        self.write("healthy_app/__init__.py", "")
        self.write(
            "healthy_app/models.py",
            """from django.db import models


class HealthyItem(models.Model):
    name = models.CharField(max_length=100)
""",
        )
        self.write(
            "healthy_app/permissions.py",
            """ADMIN_ROLE = "Admins"
""",
        )

        script = SCRIPTS_DIR / "extract_django_facts.py"
        proc_json = subprocess.run(
            [sys.executable, str(script), "--repo", str(self.repo), "--format", "json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        data = json.loads(proc_json.stdout)
        self.assertEqual(data["status"], "ok")
        self.assertGreaterEqual(len(data["warnings"]), 2)
        self.assertEqual([m["name"] for m in data["models"]], ["HealthyItem"])
        for m in data["models"]:
            self.assertNotIn("\\", m["file"])

        proc_md = subprocess.run(
            [sys.executable, str(script), "--repo", str(self.repo), "--format", "markdown"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        md = proc_md.stdout
        self.assertIn("HealthyItem", md)
        self.assertIn("ADMIN_ROLE", md)
        self.assertIn("healthy_app/models.py", md)
        self.assertIn("告警", md)

    def test_prunes_dot_hidden_dirs_and_skips_external_symlinks(self) -> None:
        from unittest import mock

        self.write(
            ".uv-cache/archive/pkg/models.py",
            """from django.db import models


class CachedNoiseModel(models.Model):
    name = models.CharField(max_length=20)
""",
        )
        self.write(
            ".pytest_cache/models.py",
            """from django.db import models


class PytestCacheModel(models.Model):
    name = models.CharField(max_length=20)
""",
        )
        self.write("blog/__init__.py", "")
        self.write(
            "blog/models.py",
            """from django.db import models


class Post(models.Model):
    title = models.CharField(max_length=100)
""",
        )

        with tempfile.TemporaryDirectory() as outside_tmp:
            outside_file = Path(outside_tmp) / "outside_models.py"
            outside_file.write_text(
                "from django.db import models\nclass OutsideModel(models.Model):\n    pass\n",
                encoding="utf-8",
            )
            link_path = self.repo / "blog" / "ext_models.py"
            created_real_symlink = False
            try:
                link_path.symlink_to(outside_file)
                created_real_symlink = True
            except OSError:
                pass

            if not created_real_symlink:
                self.write("blog/ext_models.py", "from django.db import models\nclass OutsideModel(models.Model):\n    pass\n")
                orig_resolve = Path.resolve

                def fake_resolve(path_obj: Path, *args, **kwargs):
                    if path_obj.name == "ext_models.py":
                        return outside_file
                    return orig_resolve(path_obj, *args, **kwargs)

                with mock.patch.object(Path, "resolve", fake_resolve):
                    result = extract_django_facts.extract_django_facts(self.repo)
            else:
                result = extract_django_facts.extract_django_facts(self.repo)

        self.assertEqual(result["status"], "ok")
        self.assertEqual([m["name"] for m in result["models"]], ["Post"])
        tree_joined = "\n".join(result["directory_tree"])
        self.assertNotIn(".uv-cache", tree_joined)
        self.assertNotIn(".pytest_cache", tree_joined)


if __name__ == "__main__":
    unittest.main()
