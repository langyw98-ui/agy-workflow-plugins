#!/usr/bin/env python3
"""PreToolUse hook gate enforcing test-asset codification for post-deploy acceptance."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Iterator

FINISHING_CMD_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:"
    r"git\s+(?:-C\s+\S+\s+)?merge\b(?![^;&|\n]*(?:--ff-only|--abort|--continue))"
    r"|gh\s+pr\s+create\b"
    r"|git\s+(?:-C\s+\S+\s+)?push\b(?![^;&|\n]*--delete)"
    r")"
)

DEFAULT_FEEDBACK_GLOB = "docs/superpowers/evidence/*-acceptance-feedback.md"
DEFAULT_ALLOWED_ASSET_TYPES = (
    "e2e_case",
    "test_data",
    "ai_checklist",
    "unit_only",
    "exempt",
)
REQUIRES_CODIFICATION_STATUSES = ("本轮修复", "已修复", "已验证通过")
MIN_EXEMPT_REASON_LENGTH = 6

SECTION_HEADER_RE = re.compile(r"^###\s+([A-Za-z0-9][A-Za-z0-9._-]*)\s*[：:]")
HEADING_RE = re.compile(r"^#{1,3}\s+")
STATUS_LINE_RE = re.compile(
    r"^\s*-\s*(?:\*\*)?(?:当前状态|状态|处理状态)(?:\*\*)?\s*[：:]\s*(.+)$"
)
ASSET_TYPE_RE = re.compile(r"^\s*-\s*(?:\*\*)?沉淀类型(?:\*\*)?\s*[：:]\s*(.+)$")
ASSET_REF_RE = re.compile(r"^\s*-\s*(?:\*\*)?资产引用(?:\*\*)?\s*[：:]\s*(.+)$")

SCHEMA_VERSION = 1
AUDIT_PROVIDER = "ast-test-quality"
AUDIT_LAYER = "L2-ast"
AUDIT_RULE_ID = "HOLLOW_TEST_CASE"
AUDIT_SEVERITY = "P1"
AUDIT_SCAN_DIRS = ("tests", "e2e")
AUDIT_EXCLUDE_DIRS = frozenset(
    {
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        "node_modules",
    }
)
UNCONDITIONAL_SKIP_DECORATORS = frozenset(
    {
        "pytest.mark.skip",
        "mark.skip",
        "unittest.skip",
        "skip",
    }
)
PYTEST_ASSERT_ATTRS = frozenset({"raises", "warns", "fail", "approx"})
DJANGO_ASSERTION_NAMES = frozenset(
    {
        "django_assert_num_queries",
        "assertNumQueries",
        "assertRedirects",
        "assertContains",
        "assertNotContains",
        "assertTemplateUsed",
        "assertFormError",
    }
)
WAIVER_COMMENT_RE = re.compile(
    r"#\s*ast-audit:\s*ignore=([A-Za-z0-9_,*-]+)"
    r"(?:\s+(?:reason=)?(?:\"([^\"]*)\"|'([^']*)'|(\S.*)))?"
)


def allow() -> None:
    print(json.dumps({"decision": "allow"}))
    sys.exit(0)


def deny(reason: str) -> None:
    print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False))
    sys.exit(0)


def run_git(cwd: str, args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()
    except Exception:
        return None


def find_manifest(repo_root: Path) -> Path | None:
    for candidate in (
        repo_root / "e2e" / "manifest.json",
        repo_root / ".post-deploy-acceptance.json",
    ):
        if candidate.is_file():
            return candidate
    return None


def _clean_field_value(raw_value: str) -> str:
    return raw_value.strip().strip("`").strip()


def _parse_feedback_sections(content: str) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []
    current_id: str | None = None
    current_lines: list[str] = []

    for line in content.splitlines():
        section_match = SECTION_HEADER_RE.match(line)
        if section_match:
            if current_id is not None:
                sections.append((current_id, current_lines))
            current_id = section_match.group(1)
            current_lines = []
            continue

        if HEADING_RE.match(line):
            if current_id is not None:
                sections.append((current_id, current_lines))
                current_id = None
                current_lines = []
            continue

        if current_id is not None:
            current_lines.append(line)

    if current_id is not None:
        sections.append((current_id, current_lines))

    return sections


def _extract_item_metadata(
    lines: list[str],
) -> tuple[str | None, str | None, str | None]:
    status_text: str | None = None
    asset_type: str | None = None
    asset_ref: str | None = None

    for line in lines:
        if status_match := STATUS_LINE_RE.match(line):
            status_text = _clean_field_value(status_match.group(1))
        elif type_match := ASSET_TYPE_RE.match(line):
            asset_type = _clean_field_value(type_match.group(1))
        elif ref_match := ASSET_REF_RE.match(line):
            asset_ref = _clean_field_value(ref_match.group(1))

    return status_text, asset_type, asset_ref


def _resolve_repo_file(repo_root: Path, rel_path_str: str) -> Path | None:
    if not rel_path_str:
        return None
    raw_path = Path(rel_path_str)
    if raw_path.is_absolute():
        return None
    resolved_root = repo_root.resolve()
    candidate = (resolved_root / raw_path).resolve()
    if not candidate.is_relative_to(resolved_root):
        return None
    return candidate


def _find_function_in_body(
    statements: list[ast.stmt],
    target_name: str,
    *,
    search_classes: bool = False,
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    for node in statements:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == target_name
        ):
            return node
        if search_classes and isinstance(node, ast.ClassDef):
            found = _find_function_in_body(node.body, target_name, search_classes=True)
            if found is not None:
                return found
    return None


def _find_ast_function(
    tree: ast.Module,
    func_spec: str,
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    if "::" in func_spec:
        parts = [part.strip() for part in func_spec.split("::") if part.strip()]
        if len(parts) < 2:
            return None
        current_body = tree.body
        for class_name in parts[:-1]:
            matched_class = next(
                (
                    node
                    for node in current_body
                    if isinstance(node, ast.ClassDef) and node.name == class_name
                ),
                None,
            )
            if matched_class is None:
                return None
            current_body = matched_class.body
        return _find_function_in_body(current_body, parts[-1], search_classes=False)
    return _find_function_in_body(tree.body, func_spec, search_classes=True)


def _expr_dotted_name(expr: ast.expr) -> str:
    parts: list[str] = []
    cur: ast.expr = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return ""


def _has_unconditional_skip_decorator(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if _expr_dotted_name(target) in UNCONDITIONAL_SKIP_DECORATORS:
            return True
    return False


def _is_hollow_stmt(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Pass):
        return True
    if isinstance(stmt, ast.Return) and stmt.value is None:
        return True
    if (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value is Ellipsis
    ):
        return True
    return False


def _is_hollow_body(body: list[ast.stmt]) -> bool:
    trimmed = body
    if (
        trimmed
        and isinstance(trimmed[0], ast.Expr)
        and isinstance(trimmed[0].value, ast.Constant)
        and isinstance(trimmed[0].value.value, str)
    ):
        trimmed = trimmed[1:]
    return not trimmed or all(_is_hollow_stmt(stmt) for stmt in trimmed)


def _collect_pytest_aliases(
    module_tree: ast.Module,
) -> tuple[frozenset[str], frozenset[str]]:
    mod_aliases: set[str] = {"pytest"}
    fn_aliases: set[str] = set()
    for stmt in module_tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name == "pytest":
                    mod_aliases.add(alias.asname or alias.name)
        elif isinstance(stmt, ast.ImportFrom) and stmt.module == "pytest":
            for alias in stmt.names:
                if alias.name in PYTEST_ASSERT_ATTRS:
                    fn_aliases.add(alias.asname or alias.name)
    return frozenset(mod_aliases), frozenset(fn_aliases)


def _iter_body_nodes_no_nested_defs(body: list[ast.stmt]) -> Iterator[ast.AST]:
    stack: list[ast.AST] = list(reversed(body))
    while stack:
        cur = stack.pop()
        yield cur
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for child in reversed(list(ast.iter_child_nodes(cur))):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                stack.append(child)


def _is_direct_assertion_call(
    call: ast.Call,
    pytest_mods: frozenset[str],
    pytest_fns: frozenset[str],
) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return (
            func.id == "expect"
            or func.id.startswith("assert_")
            or func.id in DJANGO_ASSERTION_NAMES
            or func.id in pytest_fns
        )
    if isinstance(func, ast.Attribute):
        if (
            func.attr == "expect"
            or func.attr.startswith("assert_")
            or func.attr in DJANGO_ASSERTION_NAMES
        ):
            return True
        if isinstance(func.value, ast.Name):
            if func.value.id in {"self", "cls"} and func.attr.startswith("assert"):
                return True
            if func.value.id in pytest_mods and func.attr in PYTEST_ASSERT_ATTRS:
                return True
    return False


def _has_direct_assertion_signal(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    pytest_mods: frozenset[str],
    pytest_fns: frozenset[str],
) -> bool:
    for sub in _iter_body_nodes_no_nested_defs(node.body):
        if isinstance(sub, ast.Assert):
            return True
        if isinstance(sub, ast.Call) and _is_direct_assertion_call(
            sub, pytest_mods, pytest_fns
        ):
            return True
    return False


def _find_enclosing_class(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    statements: list[ast.stmt],
) -> ast.ClassDef | None:
    for stmt in statements:
        if isinstance(stmt, ast.ClassDef):
            if any(member is node for member in stmt.body):
                return stmt
            nested = _find_enclosing_class(node, stmt.body)
            if nested is not None:
                return nested
    return None


def _collect_class_methods(
    cls_node: ast.ClassDef,
    module_classes: dict[str, ast.ClassDef],
) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    methods: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    visited: set[str] = set()

    def walk_cls(current: ast.ClassDef) -> None:
        if current.name in visited:
            return
        visited.add(current.name)
        for base in current.bases:
            base_name = _expr_dotted_name(base).split(".")[-1]
            base_cls = module_classes.get(base_name)
            if base_cls is not None:
                walk_cls(base_cls)
        for stmt in current.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods[stmt.name] = stmt

    walk_cls(cls_node)
    return methods


def _has_one_hop_helper_assertion(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    module_tree: ast.Module,
    pytest_mods: frozenset[str],
    pytest_fns: frozenset[str],
) -> bool:
    module_funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    module_classes: dict[str, ast.ClassDef] = {}
    for stmt in module_tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            module_funcs[stmt.name] = stmt
        elif isinstance(stmt, ast.ClassDef):
            module_classes[stmt.name] = stmt

    local_funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {
        stmt.name: stmt
        for stmt in node.body
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    enclosing_cls = _find_enclosing_class(node, module_tree.body)
    enclosing_methods = (
        _collect_class_methods(enclosing_cls, module_classes)
        if enclosing_cls is not None
        else {}
    )

    for sub in _iter_body_nodes_no_nested_defs(node.body):
        if not isinstance(sub, ast.Call):
            continue
        func = sub.func
        helper: ast.FunctionDef | ast.AsyncFunctionDef | None = None
        if isinstance(func, ast.Name):
            helper = local_funcs.get(func.id) or module_funcs.get(func.id)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            receiver = func.value.id
            if receiver in {"self", "cls"}:
                helper = enclosing_methods.get(func.attr)
            elif receiver in module_classes:
                helper = _collect_class_methods(
                    module_classes[receiver], module_classes
                ).get(func.attr)
        if helper is not None and helper is not node:
            if _has_direct_assertion_signal(helper, pytest_mods, pytest_fns):
                return True
    return False


def _check_test_function_quality(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    module_tree: ast.Module,
) -> str | None:
    """Validate that a test function is non-hollow, non-unconditionally-skipped, and asserts."""
    if _has_unconditional_skip_decorator(node):
        return "包含无条件跳过装饰器（@pytest.mark.skip / @unittest.skip），请补充真实断言或改为条件跳过"
    if _is_hollow_body(node.body):
        return "测试函数体为空壳（移除 docstring 后仅含 pass / ... / 空 return）"
    pytest_mods, pytest_fns = _collect_pytest_aliases(module_tree)
    if _has_direct_assertion_signal(node, pytest_mods, pytest_fns):
        return None
    if _has_one_hop_helper_assertion(node, module_tree, pytest_mods, pytest_fns):
        return None
    return "缺少有效断言信号（如 assert、pytest.raises、self.assert*、expect(...)、assert_* 或同类辅助断言）"


def _load_latest_executed_e2e_cases(
    repo_root: Path,
    manifest: dict[str, object],
) -> set[str] | None:
    """Return passed E2E nodeids if the latest summary.json enforces require_executed."""
    runs_dir_str = str(manifest.get("runs_dir") or "e2e/runs")
    runs_dir = _resolve_repo_file(repo_root, runs_dir_str)
    if runs_dir is None or not runs_dir.is_dir():
        return None

    summary_files = [
        p for p in runs_dir.glob("*/summary.json") if p.is_file()
    ]
    if not summary_files:
        return None

    latest_summary = max(summary_files, key=lambda p: p.stat().st_mtime)
    try:
        data = json.loads(latest_summary.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    if not isinstance(data, dict) or not data.get("require_executed"):
        return None

    passed = data.get("passed_cases") or data.get("executed_cases")
    if isinstance(passed, list):
        return {str(item) for item in passed}
    return set()


def _validate_python_asset(
    repo_root: Path,
    file_rel: str,
    item_id: str,
    asset_type: str,
    asset_ref: str,
    executed_e2e_cases: set[str] | None,
) -> dict[str, str] | None:
    file_part, sep, func_part = asset_ref.partition("::")
    file_part = file_part.strip()
    func_part = func_part.strip()

    if sep and not func_part:
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"资产引用 `{asset_ref}` 在 `::` 后缺少函数名",
        }

    target = _resolve_repo_file(repo_root, file_part)
    if target is None or not target.is_file():
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"引用的测试文件不存在：{file_part}",
        }

    if func_part:
        try:
            tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            return {
                "file_path": file_rel,
                "item_id": item_id,
                "message": f"无法解析测试文件 {file_part}：{exc}",
            }

        func_node = _find_ast_function(tree, func_part)
        if func_node is None:
            return {
                "file_path": file_rel,
                "item_id": item_id,
                "message": f"测试文件 {file_part} 中未找到函数 `{func_part}`",
            }
        quality_error = _check_test_function_quality(func_node, tree)
        if quality_error is not None:
            return {
                "file_path": file_rel,
                "item_id": item_id,
                "message": f"测试资产 `{asset_ref}` 未通过空壳测试质量校验：{quality_error}",
            }

    if (
        asset_type == "e2e_case"
        and executed_e2e_cases is not None
        and asset_ref not in executed_e2e_cases
        and not any(case.endswith(asset_ref) for case in executed_e2e_cases)
    ):
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"最新 summary.json 要求实跑通过，但未找到已通过用例 `{asset_ref}`",
        }

    return None


def _validate_test_data_asset(
    repo_root: Path,
    file_rel: str,
    item_id: str,
    asset_ref: str,
) -> dict[str, str] | None:
    file_part, sep, key_part = asset_ref.partition("#")
    file_part = file_part.strip()
    key_part = key_part.strip()

    if sep and not key_part:
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"资产引用 `{asset_ref}` 在 `#` 后缺少键名",
        }

    target = _resolve_repo_file(repo_root, file_part)
    if target is None or not target.is_file():
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"引用的测试数据文件不存在：{file_part}",
        }

    if key_part and target.suffix.lower() == ".json":
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {
                "file_path": file_rel,
                "item_id": item_id,
                "message": f"无法解析 JSON 测试数据文件 {file_part}：{exc}",
            }
        if not isinstance(payload, dict) or key_part not in payload:
            return {
                "file_path": file_rel,
                "item_id": item_id,
                "message": f"JSON 测试数据文件 {file_part} 顶层对象缺少键 `{key_part}`",
            }
    return None


def _validate_checklist_asset(
    repo_root: Path,
    file_rel: str,
    item_id: str,
    asset_ref: str,
) -> dict[str, str] | None:
    file_part, sep, chk_id = asset_ref.partition("#")
    file_part = file_part.strip()
    chk_id = chk_id.strip()

    if not sep or not chk_id:
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"ai_checklist 资产引用 `{asset_ref}` 必须包含 `#<CHK-ID>` 片段标识",
        }

    target = _resolve_repo_file(repo_root, file_part)
    if target is None or not target.is_file():
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"引用的 AI 探索任务书文件不存在：{file_part}",
        }

    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"无法读取任务书文件 {file_part}：{exc}",
        }

    pattern = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(chk_id)}(?![A-Za-z0-9_-])")
    if not pattern.search(text):
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"任务书文件 {file_part} 中未找到条目标识 `{chk_id}`",
        }
    return None


def _validate_item_asset(
    repo_root: Path,
    file_rel: str,
    item_id: str,
    asset_type: str | None,
    asset_ref: str | None,
    allowed_types: set[str],
    executed_e2e_cases: set[str] | None,
) -> dict[str, str] | None:
    if not asset_type:
        return {"file_path": file_rel, "item_id": item_id, "message": "缺少「沉淀类型」字段"}
    if asset_type not in allowed_types:
        return {
            "file_path": file_rel,
            "item_id": item_id,
            "message": f"不允许的沉淀类型 `{asset_type}`",
        }
    if not asset_ref:
        return {"file_path": file_rel, "item_id": item_id, "message": "缺少「资产引用」字段"}

    if asset_type in {"e2e_case", "unit_only"}:
        return _validate_python_asset(
            repo_root, file_rel, item_id, asset_type, asset_ref, executed_e2e_cases
        )
    if asset_type == "test_data":
        return _validate_test_data_asset(repo_root, file_rel, item_id, asset_ref)
    if asset_type == "ai_checklist":
        return _validate_checklist_asset(repo_root, file_rel, item_id, asset_ref)
    if asset_type == "exempt":
        if len(asset_ref.strip()) < MIN_EXEMPT_REASON_LENGTH:
            return {
                "file_path": file_rel,
                "item_id": item_id,
                "message": f"exempt 豁免理由不少于 {MIN_EXEMPT_REASON_LENGTH} 个字符",
            }
    return None


def run_builtin_audit(repo_root: Path, manifest: dict[str, object]) -> list[dict[str, str]]:
    feedback_glob = str(manifest.get("feedback_glob") or DEFAULT_FEEDBACK_GLOB)
    raw_exempt = manifest.get("baseline_exempt_feedback_files") or []
    exempt_files = {
        Path(str(entry)).as_posix()
        for entry in (raw_exempt if isinstance(raw_exempt, list) else [])
    }
    raw_allowed = manifest.get("allowed_asset_types") or DEFAULT_ALLOWED_ASSET_TYPES
    allowed_types = {
        str(entry)
        for entry in (raw_allowed if isinstance(raw_allowed, list) else DEFAULT_ALLOWED_ASSET_TYPES)
    }
    executed_e2e_cases = _load_latest_executed_e2e_cases(repo_root, manifest)

    violations: list[dict[str, str]] = []
    matched_paths = sorted(p for p in repo_root.glob(feedback_glob) if p.is_file())
    for feedback_path in matched_paths:
        rel_posix = feedback_path.relative_to(repo_root).as_posix()
        if rel_posix in exempt_files:
            continue

        try:
            content = feedback_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            violations.append(
                {"file_path": rel_posix, "item_id": "-", "message": f"无法读取反馈清单：{exc}"}
            )
            continue

        for item_id, lines in _parse_feedback_sections(content):
            status_text, asset_type, asset_ref = _extract_item_metadata(lines)
            if not status_text or not any(
                token in status_text for token in REQUIRES_CODIFICATION_STATUSES
            ):
                continue

            violation = _validate_item_asset(
                repo_root,
                rel_posix,
                item_id,
                asset_type,
                asset_ref,
                allowed_types,
                executed_e2e_cases,
            )
            if violation is not None:
                violations.append(violation)

    return violations


def format_violations_reason(violations: list[dict[str, str]]) -> str:
    preview = violations[:8]
    lines = [
        f"post-deploy-acceptance 资产沉淀门禁拦截：发现 {len(violations)} 处未完成测试资产沉淀的已修复条目：",
    ]
    for v in preview:
        lines.append(f"- {v.get('file_path', '?')} [{v.get('item_id', '?')}]: {v.get('message', '')}")
    if len(violations) > len(preview):
        lines.append(f"- ... 另有 {len(violations) - len(preview)} 处违规未展开")
    lines.append(
        "请在验收反馈清单对应条目中补全「沉淀类型」（e2e_case / test_data / ai_checklist / unit_only / exempt）"
        "与真实存在的「资产引用」（或不少于 6 字符的 exempt 豁免理由）后再试。"
        "（若用户明确要求跳过命令行门禁，请在命令前加 SKIP_ACCEPTANCE_ASSET_AUDIT=1。）"
    )
    return "\n".join(lines)


def run_asset_audit_command(repo_root: Path, raw_command: object) -> None:
    if isinstance(raw_command, list):
        cmd_parts = [str(part) for part in raw_command if str(part)]
    else:
        try:
            cmd_parts = shlex.split(str(raw_command))
        except ValueError as exc:
            deny(f"post-deploy-acceptance 资产沉淀门禁拦截：asset_audit_command 解析失败（{exc}）。")
            return

    if not cmd_parts:
        allow()

    if "--json" not in cmd_parts:
        cmd_parts.append("--json")

    try:
        proc = subprocess.run(
            cmd_parts,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except subprocess.TimeoutExpired:
        deny(
            f"post-deploy-acceptance 资产沉淀门禁拦截：校验命令 `{' '.join(cmd_parts)}` 执行超过 3 秒超时。"
        )
        return
    except OSError as exc:
        deny(
            f"post-deploy-acceptance 资产沉淀门禁拦截：无法执行校验命令 `{' '.join(cmd_parts)}`（{exc}）。"
        )
        return

    if proc.returncode == 0:
        allow()

    stdout_text = (proc.stdout or "").strip()
    stderr_text = (proc.stderr or "").strip()
    if stdout_text:
        try:
            data = json.loads(stdout_text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            violations = data.get("violations")
            if isinstance(violations, list) and violations:
                deny(format_violations_reason(violations))
            err = data.get("error")
            if err:
                deny(f"post-deploy-acceptance 资产沉淀门禁拦截：资产校验失败（{err}）。")

    detail = stderr_text or stdout_text or f"退出码 {proc.returncode}"
    deny(
        f"post-deploy-acceptance 资产沉淀门禁拦截：校验命令 `{' '.join(cmd_parts)}` 未通过（{detail}）。"
        "请先修复验收反馈清单中的测试资产沉淀绑定，或经用户明确同意后在命令前加 SKIP_ACCEPTANCE_ASSET_AUDIT=1。"
    )


def enforce_asset_codification(repo_root: Path, *, builtin_only: bool = False) -> None:
    manifest_path = find_manifest(repo_root)
    if manifest_path is None:
        allow()

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        rel_manifest = manifest_path.relative_to(repo_root)
        deny(f"post-deploy-acceptance 资产沉淀门禁拦截：无法解析契约文件 {rel_manifest}（{exc}）。")
        return

    if not isinstance(manifest, dict):
        rel_manifest = manifest_path.relative_to(repo_root)
        deny(f"post-deploy-acceptance 资产沉淀门禁拦截：契约文件 {rel_manifest} 顶层必须为 JSON 对象。")
        return

    audit_cmd = manifest.get("asset_audit_command")
    if audit_cmd and not builtin_only:
        run_asset_audit_command(repo_root, audit_cmd)
        return

    violations = run_builtin_audit(repo_root, manifest)
    if violations:
        deny(format_violations_reason(violations))
    allow()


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


def _iter_audit_test_files(repo_root: Path) -> list[tuple[str, Path]]:
    resolved_root = repo_root.resolve()
    collected: list[tuple[str, Path]] = []
    seen: set[str] = set()

    for scan_name in AUDIT_SCAN_DIRS:
        scan_dir = resolved_root / scan_name
        if not scan_dir.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(scan_dir, followlinks=False):
            current_dir = Path(dirpath)
            try:
                rel_dir_posix = current_dir.resolve().relative_to(resolved_root).as_posix()
            except ValueError:
                dirnames[:] = []
                continue

            pruned: list[str] = []
            for dname in sorted(dirnames):
                if dname in AUDIT_EXCLUDE_DIRS:
                    continue
                if rel_dir_posix == "e2e" and dname == "runs":
                    continue
                pruned.append(dname)
            dirnames[:] = pruned

            for fname in sorted(filenames):
                if not fname.endswith(".py"):
                    continue
                file_path = current_dir / fname
                try:
                    rel_posix = file_path.resolve().relative_to(resolved_root).as_posix()
                except ValueError:
                    continue
                if rel_posix not in seen:
                    seen.add(rel_posix)
                    collected.append((rel_posix, file_path))

    collected.sort(key=lambda item: item[0])
    return collected


def _iter_target_test_nodes(
    tree: ast.Module,
) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for stmt in tree.body:
        if (
            isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            and stmt.name.startswith("test_")
        ):
            yield stmt.name, stmt
        elif isinstance(stmt, ast.ClassDef) and stmt.name.startswith("Test"):
            for member in stmt.body:
                if (
                    isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and member.name.startswith("test_")
                ):
                    yield f"{stmt.name}.{member.name}", member


def audit_all_tests(repo_root: Path) -> dict[str, object]:
    """Audit all test functions under tests/ and e2e/ for hollow test cases."""
    root = Path(repo_root).resolve()
    findings: list[dict[str, object]] = []
    warnings: list[str] = []

    for rel_posix, file_path in _iter_audit_test_files(root):
        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            warnings.append(f"跳过不可读取或非 UTF-8 测试文件 {rel_posix}: {exc}")
            continue

        try:
            tree = ast.parse(source, filename=str(file_path))
        except SyntaxError as exc:
            warnings.append(f"跳过存在语法错误的测试文件 {rel_posix}: {exc}")
            continue

        lines = source.splitlines()
        waivers = _parse_waivers(lines)
        for symbol, func_node in _iter_target_test_nodes(tree):
            error = _check_test_function_quality(func_node, tree)
            if error is None:
                continue
            waived, reason = _match_waiver(waivers, func_node.lineno, AUDIT_RULE_ID)
            findings.append(
                {
                    "provider": AUDIT_PROVIDER,
                    "layer": AUDIT_LAYER,
                    "rule_id": AUDIT_RULE_ID,
                    "severity": AUDIT_SEVERITY,
                    "file": rel_posix,
                    "line": func_node.lineno,
                    "symbol": symbol,
                    "message": error,
                    "snippet": _snippet_at(lines, func_node.lineno),
                    "waived": waived,
                    "waive_reason": reason,
                }
            )

    findings.sort(key=lambda f: (str(f["file"]), int(f["line"]), str(f["symbol"])))
    by_severity = {"P0": 0, "P1": 0, "P2": 0}
    active = 0
    waived_count = 0
    for item in findings:
        if item["waived"]:
            waived_count += 1
        else:
            active += 1
            sev = str(item["severity"])
            if sev in by_severity:
                by_severity[sev] += 1

    return {
        "schema_version": SCHEMA_VERSION,
        "provider": AUDIT_PROVIDER,
        "layer": AUDIT_LAYER,
        "mode": "full",
        "status": "ok",
        "summary": {
            "total": len(findings),
            "active": active,
            "waived": waived_count,
            "by_severity": by_severity,
        },
        "findings": findings,
        "warnings": warnings,
    }


def format_audit_markdown(result: dict[str, object]) -> str:
    summary = result["summary"]
    assert isinstance(summary, dict)
    by_sev = summary["by_severity"]
    assert isinstance(by_sev, dict)
    findings = result["findings"]
    assert isinstance(findings, list)
    warnings = result["warnings"]
    assert isinstance(warnings, list)

    lines = [
        "# 测试空壳 AST 审计报告",
        "",
        f"- **模式**：`{result['mode']}`",
        f"- **状态**：`{result['status']}`",
        f"- **总计**：{summary['total']}（未豁免活跃：**{summary['active']}**，已豁免：{summary['waived']}）",
        f"- **级别分布（活跃）**：P0={by_sev['P0']} | P1={by_sev['P1']} | P2={by_sev['P2']}",
        "",
    ]

    active_findings = [f for f in findings if not f["waived"]]
    waived_findings = [f for f in findings if f["waived"]]

    if active_findings:
        lines.extend(
            [
                "## 未豁免空壳测试清单",
                "",
                "| 级别 | 规则 | 文件 | 行号 | 符号 | 说明 |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for item in active_findings[:200]:
            msg = str(item["message"]).replace("|", "\\|")
            lines.append(
                f"| {item['severity']} | `{item['rule_id']}` | `{item['file']}` | {item['line']} | `{item['symbol']}` | {msg} |"
            )
        if len(active_findings) > 200:
            lines.append(f"\n> 仅展示前 200 条，共 {len(active_findings)} 条活跃信号。")
        lines.append("")
    else:
        lines.extend(["## 未豁免空壳测试清单", "", "未发现未豁免空壳测试用例。", ""])

    if waived_findings:
        lines.extend(
            [
                "## 已登记豁免台账",
                "",
                "| 规则 | 文件 | 行号 | 符号 | 豁免理由 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for item in waived_findings:
            reason = (str(item["waive_reason"]) or "未填写理由").replace("|", "\\|")
            lines.append(
                f"| `{item['rule_id']}` | `{item['file']}` | {item['line']} | `{item['symbol']}` | {reason} |"
            )
        lines.append("")

    if warnings:
        lines.extend(["## 扫描告警", ""])
        for warn in warnings:
            lines.append(f"- {warn}")
        lines.append("")

    return "\n".join(lines)


def _run_audit_all_tests_cli(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="全仓测试空壳 AST 审计工具（post-deploy-acceptance）"
    )
    parser.add_argument(
        "--audit-all-tests",
        action="store_true",
        help="审计仓库 tests/ 与 e2e/ 下的空壳测试用例",
    )
    parser.add_argument("--repo", required=True, help="目标仓库根目录路径")
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="输出格式：json（默认）或 markdown",
    )
    args = parser.parse_args(argv)
    result = audit_all_tests(Path(args.repo))
    if args.format == "markdown":
        print(format_audit_markdown(result))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main() -> None:
    if "--audit-all-tests" in sys.argv[1:]:
        sys.exit(_run_audit_all_tests_cli(sys.argv[1:]))

    try:
        payload = json.load(sys.stdin)
    except Exception:
        allow()

    builtin_only = "--builtin-only" in sys.argv[1:]
    tool_call = payload.get("toolCall") or {}
    tool_name = tool_call.get("name")
    args = tool_call.get("args") or {}
    cwd = payload.get("cwd") or os.getcwd()

    if tool_name in {"edit_file", "write_file"}:
        raw_path = args.get("Path") or ""
        if not raw_path:
            allow()
        target_path = Path(raw_path).resolve()

        repo_root_str = run_git(cwd, ["rev-parse", "--show-toplevel"])
        if not repo_root_str and target_path.parent.exists():
            repo_root_str = run_git(str(target_path.parent), ["rev-parse", "--show-toplevel"])
        if not repo_root_str:
            allow()

        repo_root = Path(repo_root_str).resolve()
        try:
            rel_path = target_path.relative_to(repo_root)
        except ValueError:
            allow()

        parts = rel_path.parts
        if (
            len(parts) >= 4
            and parts[:3] == ("docs", "superpowers", "reconciliation")
            and rel_path.suffix.lower() == ".md"
        ):
            enforce_asset_codification(repo_root, builtin_only=builtin_only)
        allow()

    if tool_name == "run_command":
        cmd = args.get("CommandLine") or ""
        if not cmd or "SKIP_ACCEPTANCE_ASSET_AUDIT=1" in cmd:
            allow()
        if not FINISHING_CMD_RE.search(cmd):
            allow()

        repo_root_str = run_git(cwd, ["rev-parse", "--show-toplevel"])
        if not repo_root_str:
            allow()
        enforce_asset_codification(Path(repo_root_str).resolve(), builtin_only=builtin_only)

    allow()


if __name__ == "__main__":
    main()
