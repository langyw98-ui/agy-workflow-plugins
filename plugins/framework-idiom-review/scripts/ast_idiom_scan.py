#!/usr/bin/env python3
"""Zero-dependency Python AST incremental & full-repo idiom pre-scanner.

Implements Unified Finding Schema JSON and Markdown outputs for
`framework-idiom-review` (incremental) and `repo-health-audit` (full).
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import re
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable

SCHEMA_VERSION = 1
PROVIDER_NAME = "ast-idiom"
LAYER_NAME = "L2-ast"

RULE_SEVERITIES: dict[str, str] = {
    "WAGTAIL_HOOK_PREEMPT": "P1",
    "PRIVATE_API_ACCESS": "P1",
    "MONKEY_PATCH": "P1",
    "RAW_SQL_OR_BYPASS_ORM": "P1",
    "PUBLIC_PAGE_QUERY_MISSING_LIVE": "P1",
    "LOOP_ORM_QUERY": "P1",
    "NON_IDIOMATIC_PANEL_OR_FIELD": "P2",
    "DEAD_CODE_CANDIDATE": "P2",
}

DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "migrations",
        "staticfiles",
        "media",
    }
)

DEFAULT_EXCLUDE_PATH_GLOBS: tuple[str, ...] = (
    "e2e/runs",
    "e2e/runs/**",
    "docs/learning/*/snapshots",
    "docs/learning/*/snapshots/**",
)

WAIVER_COMMENT_RE = re.compile(
    r"#\s*ast-audit:\s*ignore=([A-Za-z0-9_,*-]+)"
    r"(?:\s+(?:reason=)?(?:\"([^\"]*)\"|'([^']*)'|(\S.*)))?"
)

DIFF_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
TEMPLATE_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
STRING_IDENT_PATH_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$"
)
ALL_CAPS_CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]+$")

ORM_QUERY_METHODS: frozenset[str] = frozenset(
    {
        "get",
        "filter",
        "exclude",
        "count",
        "exists",
        "first",
        "last",
        "all",
        "values",
        "values_list",
        "only",
        "defer",
        "select_related",
        "prefetch_related",
        "aggregate",
        "annotate",
        "create",
        "get_or_create",
        "update_or_create",
        "update",
        "delete",
        "bulk_create",
        "bulk_update",
        "iterator",
        "in_bulk",
        "earliest",
        "latest",
        "aget",
        "acount",
        "aexists",
        "afirst",
        "alast",
        "acreate",
        "aget_or_create",
        "aupdate_or_create",
        "aupdate",
        "adelete",
        "abulk_create",
        "abulk_update",
        "aaggregate",
        "aearliest",
        "alatest",
    }
)

ORM_WRITE_METHODS: frozenset[str] = frozenset(
    {
        "create",
        "get_or_create",
        "update_or_create",
        "update",
        "delete",
        "bulk_create",
        "bulk_update",
        "acreate",
        "aget_or_create",
        "aupdate_or_create",
        "aupdate",
        "adelete",
        "abulk_create",
        "abulk_update",
    }
)

PAGE_UPDATE_BYPASS_METHODS: frozenset[str] = frozenset(
    {"update", "bulk_update", "aupdate", "abulk_update"}
)

FORM_MUTATING_METHODS: frozenset[str] = frozenset(
    {"update", "pop", "setdefault", "clear", "__setitem__", "__delitem__"}
)

FRAMEWORK_DECORATOR_EXACT: frozenset[str] = frozenset(
    {
        "hooks.register",
        "receiver",
        "pytest.fixture",
        "fixture",
        "admin.register",
        "deconstructible",
        "register",
    }
)

EXEMPT_CLASS_BASE_SUFFIXES: tuple[str, ...] = (
    "Model",
    "Page",
    "Form",
    "FormMixin",
    "View",
    "ViewSet",
    "Command",
    "AppConfig",
    "Migration",
    "Serializer",
    "Admin",
    "ModelAdmin",
    "Panel",
    "FilterSet",
    "Mixin",
    "Exception",
    "Error",
    "TestCase",
    "TranslatableMixin",
    "BaseGenericSetting",
)

LIFECYCLE_METHOD_NAMES: frozenset[str] = frozenset(
    {
        "save",
        "clean",
        "clean_fields",
        "validate_unique",
        "full_clean",
        "delete",
        "get_context",
        "get_context_data",
        "serve",
        "serve_preview",
        "get_template",
        "get_preview_template",
        "get_url_parts",
        "get_sitemap_urls",
        "get_queryset",
        "get_object",
        "get_form",
        "get_form_class",
        "get_form_kwargs",
        "get_initial",
        "get_success_url",
        "form_valid",
        "form_invalid",
        "dispatch",
        "setup",
        "get",
        "post",
        "put",
        "patch",
        "head",
        "options",
        "list",
        "retrieve",
        "create",
        "update",
        "partial_update",
        "destroy",
        "handle",
        "add_arguments",
        "ready",
        "get_urls",
        "has_permission",
        "has_add_permission",
        "has_change_permission",
        "has_delete_permission",
        "has_view_permission",
        "get_absolute_url",
        "get_admin_display_title",
        "to_python",
        "validate",
        "run_validators",
        "deconstruct",
        "permission_policy",
        "registered_menu_items",
        "media",
    }
)

EXEMPT_PUBLIC_FRAMEWORK_ATTRS: frozenset[str] = frozenset({"_meta"})

EXEMPT_MODULE_SYMBOLS: frozenset[str] = frozenset(
    {"urlpatterns", "app_name", "default_app_config", "VERSION", "DEBUG"}
)


@dataclass
class Finding:
    provider: str
    layer: str
    rule_id: str
    severity: str
    file: str
    line: int
    symbol: str
    message: str
    snippet: str
    waived: bool = False
    waive_reason: str = ""


@dataclass
class ParsedPythonFile:
    rel_posix: str
    path: Path
    source: str
    lines: list[str]
    tree: ast.Module
    waivers: dict[int, list[tuple[frozenset[str], str]]]


@dataclass
class ScanContext:
    repo_root: Path
    mode: str
    disabled_rules: frozenset[str]
    local_packages: frozenset[str]
    parsed_files: dict[str, ParsedPythonFile]
    target_line_filters: dict[str, set[int] | None] | None
    py_references: frozenset[str]
    template_references: frozenset[str]
    warnings: list[str] = field(default_factory=list)


class LanguageAnalyzer(ABC):
    """Base interface for language-specific AST analyzers."""

    extensions: tuple[str, ...] = ()

    @abstractmethod
    def analyze(self, files: list[str], ctx: ScanContext) -> list[Finding]:
        """Analyze target files and return raw findings."""


def _to_posix(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _normalize_glob(pattern: str) -> str:
    cleaned = pattern.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.rstrip("/")


def _is_excluded(rel_posix: str, exclude_globs: list[str]) -> bool:
    parts = PurePosixPath(rel_posix).parts
    if any(
        part in DEFAULT_EXCLUDE_DIRS or (part.startswith(".") and part != ".")
        for part in parts
    ):
        return True
    for glob_pat in (*DEFAULT_EXCLUDE_PATH_GLOBS, *exclude_globs):
        pat = _normalize_glob(glob_pat)
        if not pat:
            continue
        if fnmatch.fnmatch(rel_posix, pat):
            return True
        if pat.endswith("/**"):
            prefix = pat[:-3].rstrip("/")
            if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
                return True
        if "/" not in pat and pat in parts:
            return True
        if rel_posix.startswith(pat + "/"):
            return True
    return False


def _is_test_or_e2e(rel_posix: str) -> bool:
    parts = PurePosixPath(rel_posix).parts[:-1]
    return "tests" in parts or "e2e" in parts


def _is_public_page_exempt_file(rel_posix: str) -> bool:
    posix_path = PurePosixPath(rel_posix)
    dir_parts = posix_path.parts[:-1]
    name = posix_path.name
    if any(p in {"admin", "management", "migrations", "tests", "e2e"} for p in dir_parts):
        return True
    return name == "admin.py" or name.startswith("admin_") or name.endswith("_admin.py")


def _is_dead_code_exempt_file(rel_posix: str) -> bool:
    posix_path = PurePosixPath(rel_posix)
    dir_parts = posix_path.parts[:-1]
    name = posix_path.name
    if any(p in {"tests", "e2e", "evals", "migrations"} for p in dir_parts):
        return True
    if name in {"manage.py", "urls.py", "wsgi.py", "asgi.py", "conftest.py"}:
        return True
    if "config" in dir_parts and (
        name.startswith("settings") or name in {"wsgi.py", "asgi.py"}
    ):
        return True
    return False


def _is_single_private(name: str) -> bool:
    return len(name) > 1 and name.startswith("_") and not name.startswith("__")


def _parse_waivers(lines: list[str]) -> dict[int, list[tuple[frozenset[str], str]]]:
    waivers: dict[int, list[tuple[frozenset[str], str]]] = {}
    for lineno, line in enumerate(lines, 1):
        match = WAIVER_COMMENT_RE.search(line)
        if not match:
            continue
        raw_rules = match.group(1)
        rules = frozenset(r.strip().upper() for r in raw_rules.split(",") if r.strip())
        reason = (match.group(2) or match.group(3) or match.group(4) or "").strip()
        waivers.setdefault(lineno, []).append((rules, reason))
    return waivers


def _match_waiver(
    waivers: dict[int, list[tuple[frozenset[str], str]]],
    line: int,
    rule_id: str,
) -> tuple[bool, str]:
    target = rule_id.upper()
    for check_line in (line, line - 1):
        for rules, reason in waivers.get(check_line, ()):
            if target in rules or "*" in rules or "ALL" in rules:
                return True, reason
    return False, ""


def _snippet_at(lines: list[str], line: int, max_len: int = 200) -> str:
    if 1 <= line <= len(lines):
        text = lines[line - 1].strip()
        if len(text) > max_len:
            return text[: max_len - 3] + "..."
        return text
    return ""


def _discover_local_packages(repo_root: Path) -> frozenset[str]:
    packages: set[str] = set()
    roots = [repo_root]
    src_dir = repo_root / "src"
    if src_dir.is_dir():
        roots.append(src_dir)
    for base in roots:
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith(".") or entry.name in DEFAULT_EXCLUDE_DIRS:
                continue
            if entry.is_dir():
                if (entry / "__init__.py").is_file() or any(entry.glob("*.py")):
                    packages.add(entry.name)
            elif entry.is_file() and entry.suffix == ".py":
                packages.add(entry.stem)
    return frozenset(packages)


def _iter_repo_files(
    repo_root: Path,
    suffix: str,
    exclude_globs: list[str],
) -> list[tuple[str, Path]]:
    root_resolved = repo_root.resolve()
    results: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root_resolved):
        dir_path = Path(dirpath)
        try:
            dir_rel = dir_path.resolve().relative_to(root_resolved).as_posix()
        except (OSError, ValueError):
            dirnames[:] = []
            continue

        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname.startswith(".") or dname in DEFAULT_EXCLUDE_DIRS:
                continue
            sub_rel = dname if dir_rel == "." else f"{dir_rel}/{dname}"
            if _is_excluded(sub_rel, exclude_globs):
                continue
            sub_path = dir_path / dname
            try:
                sub_resolved_rel = (
                    sub_path.resolve().relative_to(root_resolved).as_posix()
                )
            except (OSError, ValueError):
                continue
            if _is_excluded(sub_resolved_rel, exclude_globs):
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            if not fname.endswith(suffix):
                continue
            fpath = dir_path / fname
            if not fpath.is_file():
                continue
            try:
                rel_posix = fpath.resolve().relative_to(root_resolved).as_posix()
            except (OSError, ValueError):
                continue
            if _is_excluded(rel_posix, exclude_globs):
                continue
            results.append((rel_posix, fpath))

    results.sort(key=lambda item: item[0])
    return results


def _read_and_parse_python(
    rel_posix: str,
    path: Path,
    warnings: list[str],
) -> ParsedPythonFile | None:
    try:
        source = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        warnings.append(f"Skipped non-UTF-8 file {rel_posix}: {exc}")
        return None
    except OSError as exc:
        warnings.append(f"Skipped unreadable file {rel_posix}: {exc}")
        return None

    try:
        tree = ast.parse(source, filename=rel_posix)
    except SyntaxError as exc:
        warnings.append(
            f"Skipped syntax error in {rel_posix} (line {exc.lineno}): {exc.msg}"
        )
        return None

    lines = source.splitlines()
    waivers = _parse_waivers(lines)
    return ParsedPythonFile(
        rel_posix=rel_posix,
        path=path,
        source=source,
        lines=lines,
        tree=tree,
        waivers=waivers,
    )


def _collect_reference_indices(
    parsed_files: dict[str, ParsedPythonFile],
    repo_root: Path,
    exclude_globs: list[str],
) -> tuple[frozenset[str], frozenset[str]]:
    py_refs: set[str] = set()
    for rel_posix, parsed in parsed_files.items():
        if _is_test_or_e2e(rel_posix):
            continue
        for node in ast.walk(parsed.tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                py_refs.add(node.id)
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                py_refs.add(node.attr)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name != "*":
                        py_refs.add(alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    for seg in alias.name.split("."):
                        py_refs.add(seg)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if STRING_IDENT_PATH_RE.match(node.value):
                    py_refs.add(node.value.rsplit(".", 1)[-1])

    template_refs: set[str] = set()
    for rel_posix, path in _iter_repo_files(repo_root, ".html", exclude_globs):
        parts = PurePosixPath(rel_posix).parts[:-1]
        if "templates" not in parts:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        template_refs.update(TEMPLATE_IDENT_RE.findall(text))

    return frozenset(py_refs), frozenset(template_refs)


def _run_git(repo_root: Path, args: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        return proc.returncode, proc.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _unquote_git_path(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1].encode("utf-8").decode("unicode_escape")
    return raw.replace("\\", "/")


def _parse_unified_zero_diff(diff_text: str) -> dict[str, set[int]]:
    changed: dict[str, set[int]] = {}
    current_file: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target == "/dev/null":
                current_file = None
                continue
            unquoted = _unquote_git_path(target)
            if unquoted.startswith("b/"):
                unquoted = unquoted[2:]
            current_file = unquoted
            changed.setdefault(current_file, set())
            continue
        if current_file is None:
            continue
        match = DIFF_HUNK_RE.match(line)
        if match:
            start = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            if count > 0:
                changed[current_file].update(range(start, start + count))
    return changed


def _detect_base_ref(repo_root: Path, base_ref: str | None) -> tuple[str | None, bool]:
    """Return (resolved_base_ref, has_head_commit)."""
    rc_head, head_out = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", "HEAD"])
    has_head = rc_head == 0 and bool(head_out.strip())
    if base_ref:
        return base_ref, has_head
    if not has_head:
        return None, False

    head_sha = head_out.strip()
    _, branch_out = _run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
    current_branch = branch_out.strip()

    for candidate in ("main", "origin/main", "master", "origin/master"):
        if candidate == current_branch:
            continue
        rc_cand, cand_out = _run_git(
            repo_root, ["rev-parse", "--verify", "--quiet", candidate]
        )
        if rc_cand == 0 and cand_out.strip() and cand_out.strip() != head_sha:
            return candidate, True

    rc_parent, _ = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", "HEAD~1"])
    if rc_parent == 0:
        return "HEAD~1", True
    return None, True


def _collect_incremental_targets(
    repo_root: Path,
    base_ref: str | None,
    warnings: list[str],
) -> tuple[bool, dict[str, set[int] | None]]:
    """Return (is_git_repo, {rel_posix: changed_lines_or_None_for_whole_file})."""
    rc_tree, tree_out = _run_git(repo_root, ["rev-parse", "--is-inside-work-tree"])
    if rc_tree != 0 or tree_out.strip().lower() != "true":
        return False, {}

    targets: dict[str, set[int] | None] = {}
    resolved_base, has_head = _detect_base_ref(repo_root, base_ref)

    if resolved_base and has_head:
        rc_diff, diff_out = _run_git(
            repo_root, ["diff", "--unified=0", f"{resolved_base}..HEAD"]
        )
        if rc_diff != 0:
            warnings.append(
                f"git diff against base '{resolved_base}' failed; falling back to working tree changes."
            )
        else:
            for rel_path, lines in _parse_unified_zero_diff(diff_out).items():
                if rel_path.endswith(".py") and lines:
                    targets[rel_path] = set(lines)

    if has_head:
        rc_wt, wt_out = _run_git(repo_root, ["diff", "--unified=0", "HEAD"])
        if rc_wt == 0:
            for rel_path, lines in _parse_unified_zero_diff(wt_out).items():
                if not rel_path.endswith(".py") or not lines:
                    continue
                existing = targets.get(rel_path)
                if existing is None and rel_path in targets:
                    continue
                targets.setdefault(rel_path, set()).update(lines)  # type: ignore[union-attr]

    rc_status, status_out = _run_git(
        repo_root, ["status", "--porcelain", "-uall"]
    )
    if rc_status == 0:
        for line in status_out.splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            raw_path = line[3:]
            if " -> " in raw_path:
                raw_path = raw_path.split(" -> ", 1)[1]
            rel_path = _unquote_git_path(raw_path)
            if not rel_path.endswith(".py"):
                continue
            if code == "??" or (not has_head and ("A" in code or "M" in code)):
                targets[rel_path] = None

    return True, targets


def _expr_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _expr_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _root_name(node: ast.AST) -> str | None:
    cur = node
    while isinstance(cur, (ast.Attribute, ast.Subscript)):
        cur = cur.value
    if isinstance(cur, ast.Name):
        return cur.id
    return None


def _is_sys_modules_subscript(node: ast.AST) -> bool:
    if not isinstance(node, ast.Subscript):
        return False
    return _expr_name(node.value) == "sys.modules"


def _is_negative_number(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return not isinstance(node.value, bool) and node.value < 0
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        operand = node.operand
        if isinstance(operand, ast.Constant) and isinstance(operand.value, (int, float)):
            return not isinstance(operand.value, bool) and operand.value > 0
    return False


def _is_exempt_private_receiver(obj: ast.AST) -> bool:
    if isinstance(obj, ast.Name) and obj.id in {"self", "cls"}:
        return True
    if isinstance(obj, ast.Call) and isinstance(obj.func, ast.Name) and obj.func.id == "super":
        return True
    return False


def _unwrap_objects_call_chain(call: ast.Call) -> tuple[str | None, list[str], ast.AST | None]:
    """Unwind `Model.objects.m1().m2()` into (model_name, [methods_in_order], objects_receiver)."""
    methods_rev: list[str] = []
    cur: ast.AST = call
    while isinstance(cur, ast.Call) and isinstance(cur.func, ast.Attribute):
        methods_rev.append(cur.func.attr)
        cur = cur.func.value

    if isinstance(cur, ast.Attribute) and cur.attr == "objects":
        base = cur.value
        model_name: str | None = None
        if isinstance(base, ast.Name):
            model_name = base.id
        elif isinstance(base, ast.Attribute):
            model_name = base.attr
        methods_rev.reverse()
        return model_name, methods_rev, base
    return None, [], None


def _is_data_or_self_data(node: ast.AST) -> bool:
    if isinstance(node, ast.Name) and node.id == "data":
        return True
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
        and node.attr == "data"
    ):
        return True
    return False


def _collect_exported_names(tree: ast.Module) -> set[str]:
    exported: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets):
                if isinstance(stmt.value, (ast.List, ast.Tuple, ast.Set)):
                    for elt in stmt.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            exported.add(elt.value)
    return exported


def _decorator_names(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> list[str]:
    names: list[str] = []
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        full = _expr_name(target)
        if full:
            names.append(full)
    return names


def _has_exempt_decorator(names: list[str]) -> bool:
    for name in names:
        if name in FRAMEWORK_DECORATOR_EXACT:
            return True
        if name.startswith("register.") or name.endswith(".register"):
            return True
        if name.endswith(".fixture") or name == "cached_property":
            return True
    return False


def _is_exempt_class(node: ast.ClassDef) -> bool:
    for base in node.bases:
        base_name = base.attr if isinstance(base, ast.Attribute) else (
            base.id if isinstance(base, ast.Name) else ""
        )
        if base_name and base_name.endswith(EXEMPT_CLASS_BASE_SUFFIXES):
            return True
    return False


class _FileRuleVisitor(ast.NodeVisitor):
    """AST visitor collecting the 7 idiom rules for one Python file."""

    def __init__(
        self,
        parsed: ParsedPythonFile,
        local_packages: frozenset[str],
        disabled_rules: frozenset[str],
        in_test_file: bool,
        public_page_exempt: bool,
    ) -> None:
        self.parsed = parsed
        self.local_packages = local_packages
        self.disabled_rules = disabled_rules
        self.in_test_file = in_test_file
        self.public_page_exempt = public_page_exempt
        self.findings: list[Finding] = []
        self._scope_stack: list[str] = []
        self._param_stack: list[set[str]] = []
        self._loop_depth = 0
        self._chained_inner_calls: set[int] = set()

        self.imported_names: set[str] = set()
        self._collect_module_imports(parsed.tree)

    def _collect_module_imports(self, tree: ast.Module) -> None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    self.imported_names.add(bound)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name != "*":
                        bound = alias.asname or alias.name
                        self.imported_names.add(bound)

    def _current_symbol(self, override: str | None = None) -> str:
        if override:
            return override
        return ".".join(self._scope_stack) if self._scope_stack else "<module>"

    def _is_shadowed_param(self, name: str) -> bool:
        return any(name in frame for frame in self._param_stack)

    def _emit(
        self,
        rule_id: str,
        line: int,
        message: str,
        symbol: str | None = None,
    ) -> None:
        if rule_id in self.disabled_rules:
            return
        waived, reason = _match_waiver(self.parsed.waivers, line, rule_id)
        self.findings.append(
            Finding(
                provider=PROVIDER_NAME,
                layer=LAYER_NAME,
                rule_id=rule_id,
                severity=RULE_SEVERITIES[rule_id],
                file=self.parsed.rel_posix,
                line=line,
                symbol=self._current_symbol(symbol),
                message=message,
                snippet=_snippet_at(self.parsed.lines, line),
                waived=waived,
                waive_reason=reason,
            )
        )

    def _check_hooks_register_call(self, call: ast.Call, symbol: str | None = None) -> None:
        func_name = _expr_name(call.func)
        if func_name != "hooks.register" and not func_name.endswith(".hooks.register"):
            return
        for kw in call.keywords:
            if kw.arg == "order" and _is_negative_number(kw.value):
                self._emit(
                    "WAGTAIL_HOOK_PREEMPT",
                    call.lineno,
                    "检测到 @hooks.register(..., order=<负数>) 抢占式 Hook 注册，需核实是否会覆盖框架/插件默认行为。",
                    symbol=symbol,
                )
                return

    def _check_decorators(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ) -> None:
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call):
                self._check_hooks_register_call(dec, symbol=node.name)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            parts = alias.name.split(".")
            if parts[0] not in self.local_packages and any(
                _is_single_private(part) for part in parts
            ):
                self._emit(
                    "PRIVATE_API_ACCESS",
                    node.lineno,
                    f"从非本仓库包导入私有子模块 '{alias.name}'。",
                    symbol=alias.asname or alias.name,
                )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module:
            parts = node.module.split(".")
            if parts[0] not in self.local_packages:
                mod_private = any(_is_single_private(part) for part in parts)
                sym_private = any(
                    _is_single_private(alias.name) for alias in node.names
                )
                if mod_private or sym_private:
                    imported = ", ".join(a.name for a in node.names)
                    self._emit(
                        "PRIVATE_API_ACCESS",
                        node.lineno,
                        f"从非本仓库包 '{node.module}' 导入私有模块或符号 ({imported})。",
                        symbol=node.names[0].name if node.names else node.module,
                    )

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._check_decorators(node)
        base_names = [_expr_name(b).split(".")[-1] for b in node.bases]
        if "HelpPanel" in base_names:
            has_custom_method = any(
                isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
                for stmt in node.body
            )
            if has_custom_method:
                self._emit(
                    "NON_IDIOMATIC_PANEL_OR_FIELD",
                    node.lineno,
                    f"类 '{node.name}' 继承 HelpPanel 并定义了自定义方法，建议直接使用原生 HelpPanel 或标准自定义 Panel。",
                    symbol=node.name,
                )

        is_form_class = any(b.endswith(("Form", "FormMixin")) for b in base_names)
        self._scope_stack.append(node.name)
        for stmt in node.body:
            if is_form_class and isinstance(stmt, ast.FunctionDef) and stmt.name == "__init__":
                self._check_form_init_data_mutation(stmt)
            self.visit(stmt)
        self._scope_stack.pop()

    def _check_form_init_data_mutation(self, init_node: ast.FunctionDef) -> None:
        symbol = ".".join([*self._scope_stack, "__init__"])
        for node in ast.walk(init_node):
            if isinstance(node, (ast.Assign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if _is_data_or_self_data(target) or (
                        isinstance(target, ast.Subscript)
                        and _is_data_or_self_data(target.value)
                    ):
                        self._emit(
                            "NON_IDIOMATIC_PANEL_OR_FIELD",
                            node.lineno,
                            "Form.__init__ 中直接改写 data / self.data，违背 Django Form 数据不可变惯例。",
                            symbol=symbol,
                        )
                        break
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                if _is_data_or_self_data(node.target):
                    self._emit(
                        "NON_IDIOMATIC_PANEL_OR_FIELD",
                        node.lineno,
                        "Form.__init__ 中直接改写 data / self.data，违背 Django Form 数据不可变惯例。",
                        symbol=symbol,
                    )
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    node.func.attr in FORM_MUTATING_METHODS
                    and _is_data_or_self_data(node.func.value)
                ):
                    self._emit(
                        "NON_IDIOMATIC_PANEL_OR_FIELD",
                        node.lineno,
                        "Form.__init__ 中直接变更 data / self.data 内容，建议使用 initial 或 clean() 处理。",
                        symbol=symbol,
                    )

    def _visit_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self._check_decorators(node)
        params = {
            arg.arg
            for arg in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
            )
        }
        if node.args.vararg:
            params.add(node.args.vararg.arg)
        if node.args.kwarg:
            params.add(node.args.kwarg.arg)

        saved_loop_depth = self._loop_depth
        self._loop_depth = 0
        self._scope_stack.append(node.name)
        self._param_stack.append(params)
        for stmt in node.body:
            self.visit(stmt)
        self._param_stack.pop()
        self._scope_stack.pop()
        self._loop_depth = saved_loop_depth

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_func(node)

    def _check_monkey_patch_target(self, target: ast.AST, lineno: int) -> None:
        if not isinstance(target, ast.Attribute):
            return
        if _is_sys_modules_subscript(target.value):
            self._emit(
                "MONKEY_PATCH",
                lineno,
                "检测到对 sys.modules 运行时属性赋值（Monkey-patch）。",
            )
            return
        root = _root_name(target.value)
        if (
            root
            and root not in {"self", "cls"}
            and root in self.imported_names
            and not self._is_shadowed_param(root)
        ):
            self._emit(
                "MONKEY_PATCH",
                lineno,
                f"检测到对导入模块或外部符号 '{root}.{target.attr}' 赋值（Monkey-patch）。",
            )

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._check_monkey_patch_target(target, node.lineno)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self._check_monkey_patch_target(node.target, node.lineno)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if (
            _is_single_private(node.attr)
            and node.attr not in EXEMPT_PUBLIC_FRAMEWORK_ATTRS
            and not _is_exempt_private_receiver(node.value)
        ):
            self._emit(
                "PRIVATE_API_ACCESS",
                node.lineno,
                f"访问外部对象单下划线私有属性 '.{node.attr}'。",
            )
        self.generic_visit(node)

    def _visit_loop(self, node: ast.For | ast.AsyncFor) -> None:
        self.visit(node.iter)
        self._loop_depth += 1
        for stmt in node.body:
            self.visit(stmt)
        for stmt in node.orelse:
            self.visit(stmt)
        self._loop_depth -= 1

    def visit_For(self, node: ast.For) -> None:
        self._visit_loop(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_loop(node)

    def _visit_comprehension(
        self,
        generators: list[ast.comprehension],
        *body_nodes: ast.AST,
    ) -> None:
        if generators:
            self.visit(generators[0].iter)
        self._loop_depth += 1
        for idx, comp in enumerate(generators):
            if idx > 0:
                self.visit(comp.iter)
            self.visit(comp.target)
            for cond in comp.ifs:
                self.visit(cond)
        for bnode in body_nodes:
            self.visit(bnode)
        self._loop_depth -= 1

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node.generators, node.elt)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node.generators, node.elt)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, node.elt)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, node.key, node.value)

    def _mark_inner_chain_calls(self, call: ast.Call) -> None:
        cur = call.func
        while isinstance(cur, ast.Attribute) and isinstance(cur.value, ast.Call):
            self._chained_inner_calls.add(id(cur.value))
            cur = cur.value.func

    def visit_Call(self, node: ast.Call) -> None:
        if not self.in_test_file:
            self._check_call_rules(node)
        self.generic_visit(node)

    def _check_call_rules(self, node: ast.Call) -> None:
        # 1. hooks.register(..., order=-1) outside decorator
        if isinstance(node.func, ast.Attribute):
            if _expr_name(node.func) == "hooks.register":
                self._check_hooks_register_call(node)

        # 2. getattr(obj, "_...")
        if isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2:
            attr_arg = node.args[1]
            if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
                if (
                    _is_single_private(attr_arg.value)
                    and attr_arg.value not in EXEMPT_PUBLIC_FRAMEWORK_ATTRS
                ):
                    self._emit(
                        "PRIVATE_API_ACCESS",
                        node.lineno,
                        f"通过 getattr(..., '{attr_arg.value}') 访问私有属性。",
                    )

        # 3. setattr(mod_or_cls, ...)
        if isinstance(node.func, ast.Name) and node.func.id == "setattr" and len(node.args) >= 2:
            target = node.args[0]
            root = _root_name(target)
            is_imported = (
                root is not None
                and root in self.imported_names
                and not self._is_shadowed_param(root)
            )
            is_external_class = (
                isinstance(target, ast.Name)
                and target.id[:1].isupper()
                and target.id not in {"self", "cls"}
                and not self._is_shadowed_param(target.id)
            )
            if is_imported or is_external_class or _is_sys_modules_subscript(target):
                self._emit(
                    "MONKEY_PATCH",
                    node.lineno,
                    f"检测到 setattr({_expr_name(target) or 'target'}, ...) 运行时篡改属性（Monkey-patch）。",
                )

        # 4. .raw(...) and cursor/schema_editor.execute(...)
        if isinstance(node.func, ast.Attribute):
            if node.func.attr == "raw":
                self._emit(
                    "RAW_SQL_OR_BYPASS_ORM",
                    node.lineno,
                    "检测到 .raw(...) 原生 SQL 调用，请核实是否可改用 ORM 或确保参数化安全。",
                )
            elif node.func.attr in {"execute", "executemany"}:
                recv_hint = _expr_name(node.func.value).lower()
                if (
                    "cursor" in recv_hint
                    or "schema_editor" in recv_hint
                    or (
                        isinstance(node.func.value, ast.Call)
                        and "cursor" in _expr_name(node.func.value.func).lower()
                    )
                ):
                    self._emit(
                        "RAW_SQL_OR_BYPASS_ORM",
                        node.lineno,
                        f"检测到 {node.func.attr}(...) 直接执行 SQL，请核实是否绕过 ORM/Revision 生命周期。",
                    )

        # 5. models.URLField(...) missing assume_scheme
        is_url_field = (
            isinstance(node.func, ast.Name) and node.func.id == "URLField"
        ) or (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "URLField"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "models"
        )
        if is_url_field:
            has_assume_scheme = any(
                kw.arg == "assume_scheme" or kw.arg is None for kw in node.keywords
            )
            if not has_assume_scheme:
                self._emit(
                    "NON_IDIOMATIC_PANEL_OR_FIELD",
                    node.lineno,
                    "URLField(...) 未显式传 assume_scheme 参数，存在 Django 6.0 兼容弃用告警风险。",
                )

        # 6. Outermost *.objects... call chain checks
        if id(node) not in self._chained_inner_calls:
            model_name, methods, base_node = _unwrap_objects_call_chain(node)
            if base_node is not None and methods:
                self._mark_inner_chain_calls(node)
                method_set = set(methods)

                if model_name == "StringTranslation" and (method_set & ORM_WRITE_METHODS):
                    self._emit(
                        "RAW_SQL_OR_BYPASS_ORM",
                        node.lineno,
                        "检测到直接对 StringTranslation.objects 执行写操作，可能绕过 wagtail-localize 原生翻译流程。",
                    )
                elif (
                    model_name
                    and model_name.endswith("Page")
                    and (method_set & PAGE_UPDATE_BYPASS_METHODS)
                ):
                    self._emit(
                        "RAW_SQL_OR_BYPASS_ORM",
                        node.lineno,
                        f"检测到直接对 {model_name}.objects 执行批量更新（update/bulk_update），将绕过 Wagtail Page Revision 与信号生命周期。",
                    )

                if (
                    not self.public_page_exempt
                    and model_name
                    and model_name.endswith("Page")
                    and "raw" not in method_set
                    and not (method_set & PAGE_UPDATE_BYPASS_METHODS)
                    and not ({"live", "public"} & method_set)
                ):
                    self._emit(
                        "PUBLIC_PAGE_QUERY_MISSING_LIVE",
                        node.lineno,
                        f"非后台模块对 {model_name}.objects 发起查询链，但未调用 .live() 或 .public()，存在草稿泄露风险。",
                    )

                if self._loop_depth > 0 and (method_set & ORM_QUERY_METHODS):
                    self._emit(
                        "LOOP_ORM_QUERY",
                        node.lineno,
                        "循环或推导式内部直接发起 .objects ORM 查询，存在 N+1 性能风险。",
                    )


def _analyze_dead_code(
    parsed: ParsedPythonFile,
    ctx: ScanContext,
) -> list[Finding]:
    if "DEAD_CODE_CANDIDATE" in ctx.disabled_rules:
        return []
    if _is_dead_code_exempt_file(parsed.rel_posix):
        return []

    findings: list[Finding] = []
    exported = _collect_exported_names(parsed.tree)
    all_refs = ctx.py_references | ctx.template_references

    def add_dead(line: int, symbol: str, kind_label: str) -> None:
        waived, reason = _match_waiver(parsed.waivers, line, "DEAD_CODE_CANDIDATE")
        findings.append(
            Finding(
                provider=PROVIDER_NAME,
                layer=LAYER_NAME,
                rule_id="DEAD_CODE_CANDIDATE",
                severity=RULE_SEVERITIES["DEAD_CODE_CANDIDATE"],
                file=parsed.rel_posix,
                line=line,
                symbol=symbol,
                message=f"{kind_label} '{symbol}' 在全仓业务代码与模板中零引用，疑似死代码或重构残留。",
                snippet=_snippet_at(parsed.lines, line),
                waived=waived,
                waive_reason=reason,
            )
        )

    for stmt in parsed.tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = stmt.name
            if name in exported or name == "main" or name.startswith("test_"):
                continue
            if _has_exempt_decorator(_decorator_names(stmt)):
                continue
            if name not in ctx.py_references:
                add_dead(stmt.lineno, name, "顶层函数")

        elif isinstance(stmt, ast.ClassDef):
            cls_name = stmt.name
            if (
                cls_name not in exported
                and not _has_exempt_decorator(_decorator_names(stmt))
                and not _is_exempt_class(stmt)
                and cls_name not in ctx.py_references
            ):
                add_dead(stmt.lineno, cls_name, "顶层类")

            for member in stmt.body:
                if not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                mname = member.name
                if mname.startswith("__") and mname.endswith("__"):
                    continue
                if mname.startswith("test_") or mname in LIFECYCLE_METHOD_NAMES:
                    continue
                decs = _decorator_names(member)
                if _has_exempt_decorator(decs):
                    continue
                if "property" in decs or "cached_property" in decs:
                    if mname not in all_refs:
                        add_dead(member.lineno, f"{cls_name}.{mname}", "@property 属性")
                elif _is_single_private(mname) and mname not in ctx.py_references:
                    add_dead(member.lineno, f"{cls_name}.{mname}", "私有方法")

        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for target in targets:
                if not isinstance(target, ast.Name):
                    continue
                cname = target.id
                if (
                    cname in exported
                    or cname in EXEMPT_MODULE_SYMBOLS
                    or not ALL_CAPS_CONST_RE.match(cname)
                ):
                    continue
                if cname not in ctx.py_references:
                    add_dead(stmt.lineno, cname, "模块常量")

    return findings


class PythonAstAnalyzer(LanguageAnalyzer):
    """Python AST analyzer covering 7 idiom rules and dead code candidates."""

    extensions: tuple[str, ...] = (".py",)

    def analyze(self, files: list[str], ctx: ScanContext) -> list[Finding]:
        findings: list[Finding] = []
        for rel_posix in files:
            parsed = ctx.parsed_files.get(rel_posix)
            if parsed is None:
                continue

            in_test_file = _is_test_or_e2e(rel_posix)
            if not in_test_file:
                visitor = _FileRuleVisitor(
                    parsed=parsed,
                    local_packages=ctx.local_packages,
                    disabled_rules=ctx.disabled_rules,
                    in_test_file=in_test_file,
                    public_page_exempt=_is_public_page_exempt_file(rel_posix),
                )
                visitor.visit(parsed.tree)
                if ctx.target_line_filters is not None:
                    allowed_lines = ctx.target_line_filters.get(rel_posix)
                    if allowed_lines is not None:
                        findings.extend(
                            f for f in visitor.findings if f.line in allowed_lines
                        )
                    else:
                        findings.extend(visitor.findings)
                else:
                    findings.extend(visitor.findings)

            findings.extend(_analyze_dead_code(parsed, ctx))
        return findings


LANGUAGE_ANALYZERS: list[LanguageAnalyzer] = [PythonAstAnalyzer()]


def _build_summary(findings: list[Finding]) -> dict:
    by_severity = {"P0": 0, "P1": 0, "P2": 0}
    active = 0
    waived = 0
    for f in findings:
        if f.waived:
            waived += 1
        else:
            active += 1
            if f.severity in by_severity:
                by_severity[f.severity] += 1
    return {
        "total": len(findings),
        "active": active,
        "waived": waived,
        "by_severity": by_severity,
    }


def _resolve_explicit_files(
    repo_root: Path,
    files: list[str],
    exclude_globs: list[str],
    warnings: list[str],
) -> list[str]:
    resolved: list[str] = []
    for raw in files:
        cand = Path(raw)
        if not cand.is_absolute():
            cand = repo_root / cand
        try:
            rel_posix = _to_posix(cand, repo_root)
        except ValueError:
            warnings.append(f"Skipped file outside repo root: {raw}")
            continue
        if not cand.is_file():
            warnings.append(f"Skipped missing file: {rel_posix}")
            continue
        if _is_excluded(rel_posix, exclude_globs):
            continue
        resolved.append(rel_posix)
    return sorted(set(resolved))


def scan_repository(
    repo_root: Path,
    *,
    mode: str = "incremental",
    base_ref: str | None = None,
    files: list[str] | None = None,
    exclude_globs: list[str] | None = None,
    disabled_rules: Iterable[str] | None = None,
) -> dict:
    """Scan a repository for framework idiom violations and dead code candidates."""
    if mode not in {"incremental", "full"}:
        raise ValueError(f"Unsupported mode: {mode}")

    root = Path(repo_root).resolve()
    excludes = list(exclude_globs or [])
    disabled = frozenset(r.strip().upper() for r in (disabled_rules or ()))
    warnings: list[str] = []

    all_py_entries = _iter_repo_files(root, ".py", excludes)
    parsed_files: dict[str, ParsedPythonFile] = {}
    for rel_posix, path in all_py_entries:
        parsed = _read_and_parse_python(rel_posix, path, warnings)
        if parsed is not None:
            parsed_files[rel_posix] = parsed

    line_filters: dict[str, set[int] | None] | None = None
    if files is not None:
        target_files = [
            f
            for f in _resolve_explicit_files(root, files, excludes, warnings)
            if f in parsed_files
        ]
    elif mode == "incremental":
        is_git, git_targets = _collect_incremental_targets(root, base_ref, warnings)
        if is_git:
            target_files = sorted(
                rel for rel in git_targets if rel in parsed_files
            )
            line_filters = git_targets
        else:
            target_files = sorted(parsed_files.keys())
    else:
        target_files = sorted(parsed_files.keys())

    py_refs, template_refs = _collect_reference_indices(parsed_files, root, excludes)
    ctx = ScanContext(
        repo_root=root,
        mode=mode,
        disabled_rules=disabled,
        local_packages=_discover_local_packages(root),
        parsed_files=parsed_files,
        target_line_filters=line_filters,
        py_references=py_refs,
        template_references=template_refs,
        warnings=warnings,
    )

    findings: list[Finding] = []
    for analyzer in LANGUAGE_ANALYZERS:
        matched = [
            f for f in target_files if f.endswith(analyzer.extensions)
        ]
        if matched:
            findings.extend(analyzer.analyze(matched, ctx))

    findings.sort(key=lambda f: (f.file, f.line, f.rule_id, f.symbol))

    return {
        "schema_version": SCHEMA_VERSION,
        "provider": PROVIDER_NAME,
        "layer": LAYER_NAME,
        "mode": mode,
        "status": "ok",
        "summary": _build_summary(findings),
        "findings": [asdict(f) for f in findings],
        "warnings": warnings,
    }


def format_markdown(result: dict) -> str:
    summary = result["summary"]
    by_sev = summary["by_severity"]
    lines = [
        "# AST 框架惯用法预扫描报告",
        "",
        f"- **模式**：`{result['mode']}`",
        f"- **状态**：`{result['status']}`",
        f"- **总计**：{summary['total']}（未豁免活跃：**{summary['active']}**，已豁免：{summary['waived']}）",
        f"- **级别分布（活跃）**：P0={by_sev['P0']} | P1={by_sev['P1']} | P2={by_sev['P2']}",
        "",
    ]

    active_findings = [f for f in result["findings"] if not f["waived"]]
    waived_findings = [f for f in result["findings"] if f["waived"]]

    if active_findings:
        lines.extend(
            [
                "## 未豁免信号清单",
                "",
                "| 级别 | 规则 | 文件 | 行号 | 符号 | 说明 |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for item in active_findings[:200]:
            msg = item["message"].replace("|", "\\|")
            lines.append(
                f"| {item['severity']} | `{item['rule_id']}` | `{item['file']}` | {item['line']} | `{item['symbol']}` | {msg} |"
            )
        if len(active_findings) > 200:
            lines.append(f"\n> 仅展示前 200 条，共 {len(active_findings)} 条活跃信号。")
        lines.append("")
    else:
        lines.extend(["## 未豁免信号清单", "", "未发现未豁免 AST 惯用法或死代码信号。", ""])

    if waived_findings:
        lines.extend(
            [
                "## 已登记豁免台账",
                "",
                "| 规则 | 文件 | 行号 | 豁免理由 |",
                "| --- | --- | --- | --- |",
            ]
        )
        for item in waived_findings:
            reason = (item["waive_reason"] or "未填写理由").replace("|", "\\|")
            lines.append(
                f"| `{item['rule_id']}` | `{item['file']}` | {item['line']} | {reason} |"
            )
        lines.append("")

    if result["warnings"]:
        lines.extend(["## 扫描告警", ""])
        for warn in result["warnings"]:
            lines.append(f"- {warn}")
        lines.append("")

    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="零依赖 Python AST 增量与全仓框架惯用法预扫描器"
    )
    parser.add_argument("--repo", required=True, help="目标仓库根目录路径")
    parser.add_argument(
        "--mode",
        choices=("incremental", "full"),
        default="incremental",
        help="扫描模式：incremental（默认）或 full",
    )
    parser.add_argument("--base", default=None, help="incremental 模式下的 git 基准 ref")
    parser.add_argument("--files", nargs="+", default=None, help="显式指定扫描文件路径")
    parser.add_argument("--exclude", nargs="+", default=None, help="额外排除的 glob 模式")
    parser.add_argument(
        "--disable-rule",
        nargs="+",
        default=None,
        help="禁用的规则 ID 列表",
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
    result = scan_repository(
        Path(args.repo),
        mode=args.mode,
        base_ref=args.base,
        files=args.files,
        exclude_globs=args.exclude,
        disabled_rules=set(args.disable_rule or []),
    )
    if args.format == "markdown":
        print(format_markdown(result))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
