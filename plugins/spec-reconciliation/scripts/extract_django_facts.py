#!/usr/bin/env python3
"""Zero-dependency Python AST static fact extractor for Django / Wagtail repos.

Extracts directory/app trees, models/fields/Meta constraints, URL routes,
permission decorators/mixins/policies, and role constants without booting Django.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

SCHEMA_VERSION = 1
PROVIDER_NAME = "django-facts"
LAYER_NAME = "L2-ast"

DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "migrations",
        "tests",
        "e2e",
        "evals",
        "docs",
        "staticfiles",
        "media",
    }
)

APP_INDICATOR_FILES: frozenset[str] = frozenset(
    {
        "models.py",
        "views.py",
        "urls.py",
        "wagtail_hooks.py",
        "permissions.py",
    }
)

APP_INDICATOR_PACKAGES: frozenset[str] = frozenset(
    {
        "models",
        "views",
        "urls",
    }
)

MODEL_BASE_EXACT: frozenset[str] = frozenset(
    {
        "Model",
        "Page",
        "ClusterableModel",
        "TranslatableMixin",
        "BaseGenericSetting",
        "BaseSiteSetting",
        "AbstractBaseUser",
        "AbstractUser",
        "Orderable",
        "AbstractEmailForm",
        "AbstractForm",
    }
)

MODEL_BASE_SUFFIXES: tuple[str, ...] = (
    "Model",
    "Page",
    "BaseGenericSetting",
    "BaseSiteSetting",
)

RELATION_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "ForeignKey",
        "OneToOneField",
        "ManyToManyField",
        "ParentalKey",
        "ParentalManyToManyField",
        "TaggableManager",
        "ClusterTaggableManager",
    }
)

FIELD_OPTION_KEYS: tuple[str, ...] = (
    "to",
    "max_length",
    "unique",
    "null",
    "blank",
    "default",
    "on_delete",
    "db_index",
)

URL_FUNC_NAMES: frozenset[str] = frozenset({"path", "re_path", "url"})

PERMISSION_DECORATOR_EXACT: frozenset[str] = frozenset(
    {
        "login_required",
        "permission_required",
        "user_passes_test",
        "staff_member_required",
    }
)

PERMISSION_MIXIN_EXACT: frozenset[str] = frozenset(
    {
        "LoginRequiredMixin",
        "PermissionRequiredMixin",
        "UserPassesTestMixin",
        "StaffMemberRequiredMixin",
    }
)

PERMISSION_ATTR_NAMES: frozenset[str] = frozenset(
    {
        "permission_required",
        "permission_classes",
        "required_permissions",
    }
)

ALL_CAPS_CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]+$")


@dataclass
class ParsedFile:
    rel_posix: str
    app: str
    path: Path
    tree: ast.Module


def _is_excluded_path(rel_posix: str) -> bool:
    if not rel_posix or rel_posix == ".":
        return False
    parts = PurePosixPath(rel_posix).parts
    return any(
        part in DEFAULT_EXCLUDE_DIRS or (part.startswith(".") and part != ".")
        for part in parts
    )


def _to_posix(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _unparse(node: ast.AST | None) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def _str_or_unparse(node: ast.AST | None) -> str:
    if node is None:
        return ""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return _unparse(node)


def _leaf_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _expr_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _expr_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _iter_py_files(base_dir: Path, repo_root_resolved: Path) -> list[tuple[str, Path]]:
    """Walk base_dir with in-place pruning for hidden/excluded directories."""
    results: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(base_dir):
        dir_path = Path(dirpath)
        try:
            dir_rel = dir_path.resolve().relative_to(repo_root_resolved).as_posix()
        except (OSError, ValueError):
            dirnames[:] = []
            continue

        if _is_excluded_path(dir_rel):
            dirnames[:] = []
            continue

        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname.startswith(".") or dname in DEFAULT_EXCLUDE_DIRS:
                continue
            sub_path = dir_path / dname
            try:
                sub_rel = sub_path.resolve().relative_to(repo_root_resolved).as_posix()
            except (OSError, ValueError):
                continue
            if _is_excluded_path(sub_rel):
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            if not fname.endswith(".py"):
                continue
            fpath = dir_path / fname
            if not fpath.is_file():
                continue
            try:
                rel_posix = fpath.resolve().relative_to(repo_root_resolved).as_posix()
            except (OSError, ValueError):
                continue
            if _is_excluded_path(rel_posix):
                continue
            results.append((rel_posix, fpath))

    results.sort(key=lambda item: item[0])
    return results


def _discover_apps(repo_root: Path) -> dict[str, Path]:
    """Discover business app directories ({app_rel_posix: Path})."""
    root_resolved = repo_root.resolve()
    discovered: dict[str, Path] = {}
    for rel_posix, path in _iter_py_files(root_resolved, root_resolved):
        posix_path = PurePosixPath(rel_posix)
        name = posix_path.name
        parent = posix_path.parent
        if name in APP_INDICATOR_FILES:
            app_rel = parent.as_posix()
            discovered.setdefault(app_rel, path.parent)
        elif (
            name == "__init__.py"
            and parent.name in APP_INDICATOR_PACKAGES
            and parent.parent.as_posix() != "."
        ):
            app_rel = parent.parent.as_posix()
            discovered.setdefault(app_rel, path.parent.parent)
    return discovered


def _matches_requested_apps(app_rel: str, requested: set[str]) -> bool:
    if app_rel in requested:
        return True
    app_name = PurePosixPath(app_rel).name if app_rel != "." else ""
    return bool(app_name and app_name in requested)


def _collect_target_files(
    repo_root: Path,
    apps: list[str] | None,
) -> tuple[list[str], list[tuple[str, str, Path]]]:
    """Return (directory_tree, [(app_name, rel_posix, path), ...])."""
    discovered_apps = _discover_apps(repo_root)
    requested = {a.strip().strip("/\\") for a in apps if a.strip()} if apps else None

    if requested is not None:
        selected_apps = {
            app_rel: app_dir
            for app_rel, app_dir in discovered_apps.items()
            if _matches_requested_apps(app_rel, requested)
        }
    else:
        selected_apps = discovered_apps

    tree_entries: set[str] = set()
    if requested is None:
        try:
            for entry in sorted(repo_root.iterdir()):
                if entry.name.startswith(".") or entry.name in DEFAULT_EXCLUDE_DIRS:
                    continue
                if entry.is_dir():
                    tree_entries.add(f"{entry.name}/")
                elif entry.is_file() and entry.suffix == ".py":
                    tree_entries.add(entry.name)
        except OSError:
            pass

    root_resolved = repo_root.resolve()
    target_files: dict[str, tuple[str, str, Path]] = {}
    for app_rel, app_dir in sorted(selected_apps.items()):
        app_name = PurePosixPath(app_rel).name if app_rel != "." else ""
        if app_rel != ".":
            tree_entries.add(f"{app_rel}/")
        for rel_posix, py_path in _iter_py_files(app_dir, root_resolved):
            tree_entries.add(rel_posix)
            target_files[rel_posix] = (app_name, rel_posix, py_path)

    if requested is None:
        # Also pick up root-level permission/url files if present
        try:
            for py_path in sorted(repo_root.glob("*.py")):
                if not py_path.is_file():
                    continue
                try:
                    rel_posix = _to_posix(py_path, repo_root)
                except (OSError, ValueError):
                    continue
                if rel_posix not in target_files and (
                    py_path.name in APP_INDICATOR_FILES
                    or "permission" in py_path.name.lower()
                ):
                    tree_entries.add(rel_posix)
                    target_files[rel_posix] = ("", rel_posix, py_path)
        except OSError:
            pass

    ordered_files = [target_files[k] for k in sorted(target_files.keys())]
    return sorted(tree_entries), ordered_files


def _parse_files(
    file_entries: list[tuple[str, str, Path]],
    warnings: list[str],
) -> list[ParsedFile]:
    parsed: list[ParsedFile] = []
    for app_name, rel_posix, path in file_entries:
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            warnings.append(f"Skipped non-UTF-8 file {rel_posix}: {exc}")
            continue
        except OSError as exc:
            warnings.append(f"Skipped unreadable file {rel_posix}: {exc}")
            continue

        try:
            tree = ast.parse(source, filename=rel_posix)
        except SyntaxError as exc:
            warnings.append(
                f"Skipped syntax error in {rel_posix} (line {exc.lineno}): {exc.msg}"
            )
            continue

        parsed.append(ParsedFile(rel_posix=rel_posix, app=app_name, path=path, tree=tree))
    return parsed


def _is_direct_model_class(cls_node: ast.ClassDef) -> bool:
    for base in cls_node.bases:
        leaf = _leaf_name(base)
        if not leaf:
            continue
        if leaf == "BaseModel" and _expr_name(base) != "models.BaseModel":
            continue
        if leaf in MODEL_BASE_EXACT or leaf.endswith(MODEL_BASE_SUFFIXES):
            return True
    return False


def _extract_str_list(node: ast.AST | None) -> list[str]:
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [_str_or_unparse(elt) for elt in node.elts]
    return []


def _extract_unique_together(node: ast.AST | None) -> list[list[str]]:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return []
    if not node.elts:
        return []
    if all(isinstance(elt, (ast.List, ast.Tuple)) for elt in node.elts):
        return [[_str_or_unparse(item) for item in seq.elts] for seq in node.elts]  # type: ignore[attr-defined]
    return [[_str_or_unparse(elt) for elt in node.elts]]


def _extract_meta(cls_node: ast.ClassDef) -> dict:
    constraints: list[dict] = []
    unique_together: list[list[str]] = []
    indexes: list[dict] = []

    for stmt in cls_node.body:
        if not isinstance(stmt, ast.ClassDef) or stmt.name != "Meta":
            continue
        for mstmt in stmt.body:
            target_name: str | None = None
            value: ast.AST | None = None
            if isinstance(mstmt, ast.Assign) and len(mstmt.targets) == 1:
                if isinstance(mstmt.targets[0], ast.Name):
                    target_name = mstmt.targets[0].id
                    value = mstmt.value
            elif isinstance(mstmt, ast.AnnAssign) and isinstance(mstmt.target, ast.Name):
                target_name = mstmt.target.id
                value = mstmt.value

            if not target_name or value is None:
                continue

            if target_name == "constraints" and isinstance(value, (ast.List, ast.Tuple)):
                for elt in value.elts:
                    if not isinstance(elt, ast.Call):
                        continue
                    ctype = _leaf_name(elt.func) or _unparse(elt.func)
                    kw_map = {kw.arg: kw.value for kw in elt.keywords if kw.arg}
                    fields = _extract_str_list(kw_map.get("fields"))
                    if not fields and elt.args:
                        fields = [_str_or_unparse(a) for a in elt.args]
                    cname = _str_or_unparse(kw_map.get("name"))
                    cond_node = kw_map.get("condition") or kw_map.get("check")
                    condition = _unparse(cond_node) if cond_node is not None else ""
                    constraints.append(
                        {
                            "type": ctype,
                            "fields": fields,
                            "name": cname,
                            "condition": condition,
                        }
                    )
            elif target_name == "unique_together":
                unique_together.extend(_extract_unique_together(value))
            elif target_name == "indexes" and isinstance(value, (ast.List, ast.Tuple)):
                for elt in value.elts:
                    if not isinstance(elt, ast.Call):
                        continue
                    itype = _leaf_name(elt.func) or _unparse(elt.func)
                    kw_map = {kw.arg: kw.value for kw in elt.keywords if kw.arg}
                    fields = _extract_str_list(kw_map.get("fields"))
                    iname = _str_or_unparse(kw_map.get("name"))
                    indexes.append(
                        {
                            "type": itype,
                            "fields": fields,
                            "name": iname,
                        }
                    )

    return {
        "constraints": constraints,
        "unique_together": unique_together,
        "indexes": indexes,
    }


def _extract_model_fields(cls_node: ast.ClassDef) -> list[dict]:
    fields: list[dict] = []
    for stmt in cls_node.body:
        field_name: str | None = None
        value: ast.AST | None = None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            if isinstance(stmt.targets[0], ast.Name):
                field_name = stmt.targets[0].id
                value = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            field_name = stmt.target.id
            value = stmt.value

        if not field_name or field_name.startswith("_") or not isinstance(value, ast.Call):
            continue

        field_type = _unparse(value.func)
        ftype_leaf = field_type.rsplit(".", 1)[-1]
        if not (ftype_leaf.endswith("Field") or ftype_leaf in RELATION_FIELD_NAMES):
            continue

        options: dict[str, str] = {}
        kw_map = {kw.arg: kw.value for kw in value.keywords if kw.arg}
        if ftype_leaf in RELATION_FIELD_NAMES and value.args and "to" not in kw_map:
            options["to"] = _unparse(value.args[0])

        for key in FIELD_OPTION_KEYS:
            if key in kw_map:
                options[key] = _unparse(kw_map[key])

        fields.append(
            {
                "name": field_name,
                "field_type": field_type,
                "line": stmt.lineno,
                "options": options,
            }
        )
    return fields


def _extract_models(parsed_files: list[ParsedFile]) -> list[dict]:
    candidates: list[tuple[ParsedFile, ast.ClassDef]] = []
    known_model_names: set[str] = set()

    for pf in parsed_files:
        for stmt in pf.tree.body:
            if isinstance(stmt, ast.ClassDef):
                candidates.append((pf, stmt))
                if _is_direct_model_class(stmt):
                    known_model_names.add(stmt.name)

    # Propagate to local subclasses (e.g., BaseContentPage -> ArticlePage)
    changed = True
    while changed:
        changed = False
        for _, cls_node in candidates:
            if cls_node.name in known_model_names:
                continue
            if any(_leaf_name(base) in known_model_names for base in cls_node.bases):
                known_model_names.add(cls_node.name)
                changed = True

    models: list[dict] = []
    for pf, cls_node in candidates:
        if cls_node.name not in known_model_names:
            continue
        models.append(
            {
                "app": pf.app,
                "file": pf.rel_posix,
                "line": cls_node.lineno,
                "name": cls_node.name,
                "bases": [_unparse(base) for base in cls_node.bases],
                "fields": _extract_model_fields(cls_node),
                "meta": _extract_meta(cls_node),
            }
        )
    return models


def _collect_url_calls(node: ast.AST, rel_posix: str, out: list[dict]) -> None:
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for elt in node.elts:
            _collect_url_calls(elt, rel_posix, out)
        return
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        _collect_url_calls(node.left, rel_posix, out)
        _collect_url_calls(node.right, rel_posix, out)
        return
    if isinstance(node, ast.Call):
        func_leaf = _leaf_name(node.func)
        if func_leaf in URL_FUNC_NAMES:
            kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg}
            route_node = node.args[0] if len(node.args) >= 1 else (kw_map.get("route") or kw_map.get("regex"))
            view_node = node.args[1] if len(node.args) >= 2 else kw_map.get("view")
            name_node = kw_map.get("name")
            out.append(
                {
                    "file": rel_posix,
                    "line": node.lineno,
                    "func": func_leaf,
                    "route": _str_or_unparse(route_node),
                    "view": _unparse(view_node),
                    "name": _str_or_unparse(name_node),
                }
            )
            if isinstance(view_node, ast.Call) and _leaf_name(view_node.func) == "include":
                for arg in view_node.args:
                    if isinstance(arg, (ast.List, ast.Tuple)):
                        _collect_url_calls(arg, rel_posix, out)
            return
        for arg in node.args:
            _collect_url_calls(arg, rel_posix, out)


def _extract_urls(parsed_files: list[ParsedFile]) -> list[dict]:
    urls: list[dict] = []
    for pf in parsed_files:
        for node in ast.walk(pf.tree):
            if isinstance(node, ast.Assign):
                if any(isinstance(t, ast.Name) and t.id == "urlpatterns" for t in node.targets):
                    _collect_url_calls(node.value, pf.rel_posix, urls)
            elif isinstance(node, ast.AugAssign):
                if isinstance(node.target, ast.Name) and node.target.id == "urlpatterns":
                    _collect_url_calls(node.value, pf.rel_posix, urls)
    urls.sort(key=lambda item: (item["file"], item["line"]))
    return urls


def _is_permission_decorator(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    full = _expr_name(target)
    leaf = _leaf_name(target)
    if leaf in PERMISSION_DECORATOR_EXACT or full in PERMISSION_DECORATOR_EXACT:
        return True
    if leaf == "method_decorator" and isinstance(dec, ast.Call) and dec.args:
        return _is_permission_decorator(dec.args[0])
    lowered = full.lower()
    return (
        "permission" in lowered
        or "superuseronly" in lowered
        or "login_required" in lowered
        or "user_passes_test" in lowered
        or "staff_member_required" in lowered
    )


def _is_permission_mixin(base: ast.AST) -> bool:
    leaf = _leaf_name(base)
    if not leaf:
        return False
    if leaf in PERMISSION_MIXIN_EXACT:
        return True
    lowered = leaf.lower()
    return lowered.startswith("superuseronly") or "permission" in lowered


def _extract_permissions(parsed_files: list[ParsedFile]) -> list[dict]:
    perms: list[dict] = []
    for pf in parsed_files:
        for stmt in pf.tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    if _is_permission_decorator(dec):
                        perms.append(
                            {
                                "file": pf.rel_posix,
                                "line": getattr(dec, "lineno", stmt.lineno),
                                "target": stmt.name,
                                "kind": "decorator",
                                "detail": _unparse(dec),
                            }
                        )
            elif isinstance(stmt, ast.ClassDef):
                for dec in stmt.decorator_list:
                    if _is_permission_decorator(dec):
                        perms.append(
                            {
                                "file": pf.rel_posix,
                                "line": getattr(dec, "lineno", stmt.lineno),
                                "target": stmt.name,
                                "kind": "decorator",
                                "detail": _unparse(dec),
                            }
                        )
                for base in stmt.bases:
                    if _is_permission_mixin(base):
                        perms.append(
                            {
                                "file": pf.rel_posix,
                                "line": getattr(base, "lineno", stmt.lineno),
                                "target": stmt.name,
                                "kind": "mixin",
                                "detail": _unparse(base),
                            }
                        )
                for member in stmt.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        for dec in member.decorator_list:
                            if _is_permission_decorator(dec):
                                perms.append(
                                    {
                                        "file": pf.rel_posix,
                                        "line": getattr(dec, "lineno", member.lineno),
                                        "target": f"{stmt.name}.{member.name}",
                                        "kind": "decorator",
                                        "detail": _unparse(dec),
                                    }
                                )
                    elif isinstance(member, (ast.Assign, ast.AnnAssign)):
                        attr_name: str | None = None
                        attr_val: ast.AST | None = None
                        if isinstance(member, ast.Assign) and len(member.targets) == 1:
                            if isinstance(member.targets[0], ast.Name):
                                attr_name = member.targets[0].id
                                attr_val = member.value
                        elif isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name):
                            attr_name = member.target.id
                            attr_val = member.value
                        if not attr_name or attr_val is None:
                            continue
                        if attr_name == "permission_policy":
                            perms.append(
                                {
                                    "file": pf.rel_posix,
                                    "line": member.lineno,
                                    "target": stmt.name,
                                    "kind": "permission_policy",
                                    "detail": _unparse(attr_val),
                                }
                            )
                        elif attr_name in PERMISSION_ATTR_NAMES:
                            perms.append(
                                {
                                    "file": pf.rel_posix,
                                    "line": member.lineno,
                                    "target": stmt.name,
                                    "kind": "attribute",
                                    "detail": f"{attr_name}={_unparse(attr_val)}",
                                }
                            )
    perms.sort(key=lambda item: (item["file"], item["line"], item["target"]))
    return perms


def _extract_role_constants(parsed_files: list[ParsedFile]) -> list[dict]:
    consts: list[dict] = []
    for pf in parsed_files:
        if "permission" not in pf.rel_posix.lower():
            continue
        for stmt in pf.tree.body:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name) and ALL_CAPS_CONST_RE.match(target.id):
                        consts.append(
                            {
                                "file": pf.rel_posix,
                                "line": stmt.lineno,
                                "name": target.id,
                                "value": _unparse(stmt.value),
                            }
                        )
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                if isinstance(stmt.target, ast.Name) and ALL_CAPS_CONST_RE.match(stmt.target.id):
                    consts.append(
                        {
                            "file": pf.rel_posix,
                            "line": stmt.lineno,
                            "name": stmt.target.id,
                            "value": _unparse(stmt.value),
                        }
                    )
    consts.sort(key=lambda item: (item["file"], item["line"], item["name"]))
    return consts


def extract_django_facts(repo_root: Path, *, apps: list[str] | None = None) -> dict:
    """Extract static Django/Wagtail codebase facts via Python AST."""
    root = Path(repo_root).resolve()
    warnings: list[str] = []
    directory_tree, target_files = _collect_target_files(root, apps)
    parsed_files = _parse_files(target_files, warnings)

    return {
        "schema_version": SCHEMA_VERSION,
        "provider": PROVIDER_NAME,
        "layer": LAYER_NAME,
        "status": "ok",
        "directory_tree": directory_tree,
        "models": _extract_models(parsed_files),
        "urls": _extract_urls(parsed_files),
        "permissions": _extract_permissions(parsed_files),
        "role_constants": _extract_role_constants(parsed_files),
        "warnings": warnings,
    }


def _esc(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def format_markdown(result: dict) -> str:
    lines = [
        "# Django / Wagtail 静态代码事实快照",
        "",
        f"- **Provider**：`{result['provider']}`（`{result['layer']}`）",
        f"- **状态**：`{result['status']}`",
        f"- **统计**：模型 {len(result['models'])} 个 | URL 路由 {len(result['urls'])} 条 | 权限入口 {len(result['permissions'])} 条 | 角色常量 {len(result['role_constants'])} 个",
        "",
        "## 目录与 App 结构树",
        "",
    ]

    if result["directory_tree"]:
        lines.append("```text")
        lines.extend(result["directory_tree"])
        lines.append("```")
    else:
        lines.append("未发现业务 App 目录或 Python 模块。")
    lines.append("")

    lines.extend(["## Model / Page / Snippet 与约束清单", ""])
    if result["models"]:
        for model in result["models"]:
            bases_str = ", ".join(model["bases"]) or "-"
            lines.append(
                f"### `{model['name']}`（`{model['file']}:{model['line']}` | App: `{model['app'] or '-'}` | Bases: `{bases_str}`）"
            )
            lines.append("")
            if model["fields"]:
                lines.extend(
                    [
                        "| 字段 | 类型 | 行号 | 关键参数 |",
                        "| --- | --- | --- | --- |",
                    ]
                )
                for field in model["fields"]:
                    opts = ", ".join(f"{k}={v}" for k, v in field["options"].items()) or "-"
                    lines.append(
                        f"| `{_esc(field['name'])}` | `{_esc(field['field_type'])}` | {field['line']} | `{_esc(opts)}` |"
                    )
                lines.append("")
            else:
                lines.append("- 字段：无显式字段定义")
                lines.append("")

            meta = model["meta"]
            if meta["constraints"] or meta["unique_together"] or meta["indexes"]:
                for c in meta["constraints"]:
                    cond = f", condition={c['condition']}" if c["condition"] else ""
                    lines.append(
                        f"- **Meta 约束** `{c['type']}`：fields={c['fields']}, name=`{c['name'] or '-'}`{cond}"
                    )
                if meta["unique_together"]:
                    lines.append(f"- **Meta unique_together**：{meta['unique_together']}")
                for idx in meta["indexes"]:
                    lines.append(
                        f"- **Meta 索引** `{idx['type']}`：fields={idx['fields']}, name=`{idx['name'] or '-'}`"
                    )
                lines.append("")
    else:
        lines.extend(["未发现 Model / Page / Snippet 定义。", ""])

    lines.extend(["## URL 路由清单", ""])
    if result["urls"]:
        lines.extend(
            [
                "| 文件 | 行号 | 函数 | 路由 | 视图 | 名称 |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for u in result["urls"]:
            lines.append(
                f"| `{_esc(u['file'])}` | {u['line']} | `{u['func']}` | `{_esc(u['route'])}` | `{_esc(u['view'])}` | `{_esc(u['name'] or '-')}` |"
            )
        lines.append("")
    else:
        lines.extend(["未发现 `urlpatterns` 路由定义。", ""])

    lines.extend(["## 权限入口矩阵", ""])
    if result["permissions"]:
        lines.extend(
            [
                "| 文件 | 行号 | 目标 | 类型 | 详情 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for p in result["permissions"]:
            lines.append(
                f"| `{_esc(p['file'])}` | {p['line']} | `{_esc(p['target'])}` | `{p['kind']}` | `{_esc(p['detail'])}` |"
            )
        lines.append("")
    else:
        lines.extend(["未发现权限装饰器、Mixin 或 `permission_policy`。", ""])

    lines.extend(["## 角色与权限常量", ""])
    if result["role_constants"]:
        lines.extend(
            [
                "| 文件 | 行号 | 常量名 | 值 |",
                "| --- | --- | --- | --- |",
            ]
        )
        for c in result["role_constants"]:
            lines.append(
                f"| `{_esc(c['file'])}` | {c['line']} | `{_esc(c['name'])}` | `{_esc(c['value'])}` |"
            )
        lines.append("")
    else:
        lines.extend(["未发现 `permissions.py` 顶层全大写常量。", ""])

    if result["warnings"]:
        lines.extend(["## 解析告警", ""])
        for warn in result["warnings"]:
            lines.append(f"- {warn}")
        lines.append("")

    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="零依赖 Django / Wagtail 静态代码事实 AST 抽取器"
    )
    parser.add_argument("--repo", required=True, help="目标仓库根目录路径")
    parser.add_argument(
        "--apps",
        nargs="+",
        default=None,
        help="仅扫描指定 App 名称或相对目录",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="输出格式：json（默认）或 markdown",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    result = extract_django_facts(Path(args.repo), apps=args.apps)
    if args.format == "markdown":
        print(format_markdown(result))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
