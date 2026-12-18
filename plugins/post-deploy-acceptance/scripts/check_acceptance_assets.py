#!/usr/bin/env python3
"""PreToolUse hook gate enforcing test-asset codification for post-deploy acceptance."""

from __future__ import annotations

import ast
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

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


def _body_contains_function(
    statements: list[ast.stmt],
    target_name: str,
    *,
    search_classes: bool = False,
) -> bool:
    for node in statements:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == target_name
        ):
            return True
        if (
            search_classes
            and isinstance(node, ast.ClassDef)
            and _body_contains_function(node.body, target_name, search_classes=True)
        ):
            return True
    return False


def _has_ast_function(tree: ast.Module, func_spec: str) -> bool:
    if "::" in func_spec:
        class_name, method_name = func_spec.split("::", 1)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == class_name:
                return _body_contains_function(node.body, method_name)
        return False
    return _body_contains_function(tree.body, func_spec, search_classes=True)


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

        if not _has_ast_function(tree, func_part):
            return {
                "file_path": file_rel,
                "item_id": item_id,
                "message": f"测试文件 {file_part} 中未找到函数 `{func_part}`",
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


def main() -> None:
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
