#!/usr/bin/env python3
"""Extensible L1-L4 repository health audit orchestration engine.

Zero-dependency Python 3.10+ standard library implementation supporting:
- L1-native: auto-detected project native tools (ruff, django, pip-audit, pytest conventions)
- L2-ast: sibling plugin AST scanners (ast_idiom_scan, check_acceptance_assets, extract_django_facts)
- L3-hygiene: git-tracked sensitive files & hardcoded secret candidate scan
- L4-docs: Markdown relative link checker & baseline documentation discovery
- Project contract (.repo-health-audit.json) with extra_checks & optional_heavy_checks
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

SCHEMA_VERSION = 1
CONTRACT_FILENAME = ".repo-health-audit.json"

SEVERITY_ORDER: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2}
DEFAULT_LAYERS: tuple[str, ...] = ("L1-native", "L2-ast", "L3-hygiene", "L4-docs")

WAIVER_COMMENT_RE = re.compile(
    r"#\s*ast-audit:\s*ignore=([A-Za-z0-9_,*-]+)"
    r"(?:\s+(?:reason=)?(?:\"([^\"]*)\"|'([^']*)'|(\S.*)))?"
)

HYGIENE_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "staticfiles",
        "media",
        "tests",
        "e2e",
        "evals",
    }
)

DEFAULT_SNAPSHOT_EXCLUDE_GLOBS: tuple[str, ...] = (
    "docs/learning/*/snapshots",
    "docs/learning/*/snapshots/**",
    "e2e/runs",
    "e2e/runs/**",
)

SENSITIVE_EXACT_NAMES: frozenset[str] = frozenset({".env"})
SENSITIVE_ENV_EXEMPT_PREFIXES: tuple[str, ...] = (".env.example", ".env.template")
SENSITIVE_DOC_EXEMPT_SUFFIXES: tuple[str, ...] = (".md", ".rst", ".txt")
SENSITIVE_SUFFIXES: tuple[str, ...] = (
    ".pem",
    ".key",
    ".p12",
    ".mo",
    ".bak",
    ".sqlite3",
    ".db",
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "PRIVATE_KEY_HEADER",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----"),
    ),
    ("OPENAI_STYLE_KEY", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("AWS_ACCESS_KEY", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GITHUB_TOKEN", re.compile(r"\bghp_[A-Za-z0-9]{36}\b")),
)

MAX_TEXT_SCAN_BYTES = 2 * 1024 * 1024

MD_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"`[^`]*`")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
IGNORED_LINK_SCHEMES: tuple[str, ...] = (
    "http://",
    "https://",
    "mailto:",
    "tel:",
    "data:",
    "javascript:",
    "file://",
)

RUFF_TEXT_LINE_RE = re.compile(r"^(.+?):(\d+):(\d+):\s+([A-Z]\d+)\s+(.+)$")
RUFF_REFORMAT_RE = re.compile(r"^Would reformat:\s*(.+)$")

DJANGO_ENV_SKIP_MARKERS: tuple[str, ...] = (
    "No module named",
    "Couldn't import Django",
    "ModuleNotFoundError",
    "ImproperlyConfigured",
    "OperationalError",
    "SECRET_KEY setting must not be empty",
)


@dataclass
class AuditContext:
    """Shared execution context passed to all audit providers."""

    repo_root: Path
    script_dir: Path
    contract: dict[str, Any] = field(default_factory=dict)
    exclude_paths: tuple[str, ...] = ()
    disabled_providers: set[str] = field(default_factory=set)
    disabled_rules: set[str] = field(default_factory=set)
    include_heavy: bool = False
    warnings: list[str] = field(default_factory=list)
    facts_snapshot: dict[str, Any] = field(default_factory=dict)
    baseline_docs: list[str] = field(default_factory=list)
    git_hotspots: list[dict[str, Any]] = field(default_factory=list)


class AuditProvider(ABC):
    """Extensible base class for L1-L4 repository audit providers."""

    name: str
    layer: str

    @abstractmethod
    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        """Return (available, skip_reason)."""

    @abstractmethod
    def run(self, ctx: AuditContext) -> dict[str, Any]:
        """Execute audit and return {'status', 'findings', 'warnings', 'message'}."""


def _utf8_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _normalize_rel_posix(raw_path: str, repo_root: Path) -> str:
    """Normalize an absolute or relative path string to POSIX relative path."""
    text = raw_path.strip().replace("\\", "/")
    if not text:
        return "."
    candidate = Path(raw_path.strip())
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(repo_root.resolve()).as_posix()
        except ValueError:
            return text
    cleaned = PurePosixPath(text).as_posix()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned or "."


def _safe_rel_posix(path: Path, repo_root_resolved: Path) -> str | None:
    """Convert path inside repo_root to POSIX relative path, skipping external symlinks."""
    try:
        return path.resolve().relative_to(repo_root_resolved).as_posix()
    except (OSError, ValueError):
        return None


def _matches_any_glob(rel_posix: str, globs: tuple[str, ...] | list[str]) -> bool:
    """Match a POSIX relative path against glob patterns, including directory /** prefixes."""
    for pattern in globs:
        pat = pattern.strip().replace("\\", "/").lstrip("./")
        if not pat:
            continue
        if fnmatch.fnmatch(rel_posix, pat):
            return True
        if pat.endswith("/**"):
            prefix = pat[:-3].rstrip("/")
            if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
                return True
        if pat.endswith("/") and (
            rel_posix == pat.rstrip("/") or rel_posix.startswith(pat)
        ):
            return True
        if "/" not in pat and pat in PurePosixPath(rel_posix).parts:
            return True
    return False


def _parse_waivers(lines: list[str]) -> dict[int, list[tuple[set[str], str]]]:
    waivers: dict[int, list[tuple[set[str], str]]] = {}
    for idx, line in enumerate(lines, start=1):
        match = WAIVER_COMMENT_RE.search(line)
        if not match:
            continue
        rules = {r.strip().upper() for r in match.group(1).split(",") if r.strip()}
        reason = (match.group(2) or match.group(3) or match.group(4) or "").strip()
        waivers.setdefault(idx, []).append((rules, reason))
    return waivers


def _match_waiver(
    waivers: dict[int, list[tuple[set[str], str]]], line_no: int, rule_id: str
) -> tuple[bool, str]:
    target = rule_id.strip().upper()
    for check_line in (line_no, line_no - 1):
        for rules, reason in waivers.get(check_line, ()):
            if "*" in rules or "ALL" in rules or target in rules:
                return True, reason
    return False, ""


def _normalize_finding(
    raw: dict[str, Any],
    *,
    default_provider: str,
    default_layer: str,
    repo_root: Path,
) -> dict[str, Any]:
    severity = str(raw.get("severity") or "P2").upper()
    if severity not in SEVERITY_ORDER:
        severity = "P2"
    try:
        line_no = int(raw.get("line") or 1)
    except (TypeError, ValueError):
        line_no = 1
    return {
        "provider": str(raw.get("provider") or default_provider),
        "layer": str(raw.get("layer") or default_layer),
        "rule_id": str(raw.get("rule_id") or "UNSPECIFIED_RULE"),
        "severity": severity,
        "file": _normalize_rel_posix(str(raw.get("file") or "."), repo_root),
        "line": max(1, line_no),
        "symbol": str(raw.get("symbol") or ""),
        "message": str(raw.get("message") or ""),
        "snippet": str(raw.get("snippet") or ""),
        "waived": bool(raw.get("waived", False)),
        "waive_reason": str(raw.get("waive_reason") or ""),
    }


def _build_provider_summary(findings: list[dict[str, Any]]) -> dict[str, Any]:
    by_sev = {"P0": 0, "P1": 0, "P2": 0}
    active = 0
    waived = 0
    for item in findings:
        if item.get("waived"):
            waived += 1
        else:
            active += 1
            sev = str(item.get("severity") or "P2")
            if sev in by_sev:
                by_sev[sev] += 1
    return {
        "total": len(findings),
        "active": active,
        "waived": waived,
        "by_severity": by_sev,
    }


def resolve_sibling_script(
    script_dir: Path, sibling_plugin: str, filename: str
) -> Path | None:
    """Locate sibling scripts across Codex marketplace, AGY runtime, and source repo."""
    candidates: list[Path] = [
        script_dir / filename,
        script_dir.parent / "policies" / filename,
    ]
    if len(script_dir.parents) >= 2:
        candidates.append(script_dir.parents[1] / sibling_plugin / "scripts" / filename)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _find_repo_tool(repo_root: Path, tool_name: str) -> str | None:
    candidates = [
        repo_root / ".venv" / "Scripts" / f"{tool_name}.exe",
        repo_root / ".venv" / "Scripts" / tool_name,
        repo_root / ".venv" / "bin" / tool_name,
        repo_root / "venv" / "Scripts" / f"{tool_name}.exe",
        repo_root / "venv" / "Scripts" / tool_name,
        repo_root / "venv" / "bin" / tool_name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return shutil.which(tool_name)


def _find_project_python(repo_root: Path) -> str:
    candidates = [
        repo_root / ".venv" / "Scripts" / "python.exe",
        repo_root / ".venv" / "bin" / "python",
        repo_root / "venv" / "Scripts" / "python.exe",
        repo_root / "venv" / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _run_subprocess(
    cmd: list[str],
    *,
    cwd: Path,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=_utf8_env(),
        check=False,
    )


def _tail_text(text: str, limit: int = 240) -> str:
    cleaned = " ".join(text.strip().split())
    if len(cleaned) <= limit:
        return cleaned
    return "..." + cleaned[-(limit - 3) :]


# ---------------------------------------------------------------------------
# L1-native Providers
# ---------------------------------------------------------------------------


class RuffCheckProvider(AuditProvider):
    name = "ruff-check"
    layer = "L1-native"

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        if _find_repo_tool(ctx.repo_root, "ruff") is None:
            return False, "未检测到 ruff 可执行文件，已跳过"
        return True, ""

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        ruff = _find_repo_tool(ctx.repo_root, "ruff")
        if ruff is None:
            return {"status": "skipped", "findings": [], "warnings": [], "message": "未检测到 ruff"}
        try:
            proc = _run_subprocess(
                [ruff, "check", "--output-format", "json", "."],
                cwd=ctx.repo_root,
                timeout=60.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"ruff-check 执行失败: {exc}"],
                "message": str(exc),
            }

        findings: list[dict[str, Any]] = []
        warnings: list[str] = []
        stdout = proc.stdout.strip()
        if stdout:
            try:
                parsed = json.loads(stdout)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    rel_file = _normalize_rel_posix(
                        str(item.get("filename") or "."), ctx.repo_root
                    )
                    if _matches_any_glob(rel_file, ctx.exclude_paths):
                        continue
                    code = str(item.get("code") or "RUFF_CHECK")
                    loc = item.get("location") or {}
                    row = int(loc.get("row") or 1)
                    sev = "P1" if code.startswith(("E9", "F", "S", "B")) else "P2"
                    findings.append(
                        _normalize_finding(
                            {
                                "rule_id": code,
                                "severity": sev,
                                "file": rel_file,
                                "line": row,
                                "symbol": code,
                                "message": str(item.get("message") or ""),
                                "snippet": "",
                            },
                            default_provider=self.name,
                            default_layer=self.layer,
                            repo_root=ctx.repo_root,
                        )
                    )
                return {
                    "status": "ok",
                    "findings": findings,
                    "warnings": warnings,
                    "message": f"完成检查，发现 {len(findings)} 条信号",
                }

        if proc.returncode != 0:
            for line in (proc.stdout + "\n" + proc.stderr).splitlines():
                m = RUFF_TEXT_LINE_RE.match(line.strip())
                if not m:
                    continue
                rel_file = _normalize_rel_posix(m.group(1), ctx.repo_root)
                if _matches_any_glob(rel_file, ctx.exclude_paths):
                    continue
                code = m.group(4)
                sev = "P1" if code.startswith(("E9", "F", "S", "B")) else "P2"
                findings.append(
                    _normalize_finding(
                        {
                            "rule_id": code,
                            "severity": sev,
                            "file": rel_file,
                            "line": int(m.group(2)),
                            "symbol": code,
                            "message": m.group(5).strip(),
                            "snippet": "",
                        },
                        default_provider=self.name,
                        default_layer=self.layer,
                        repo_root=ctx.repo_root,
                    )
                )
            if not findings and proc.stderr.strip():
                warnings.append(f"ruff-check 返回非零退出码: {_tail_text(proc.stderr)}")
                return {
                    "status": "error",
                    "findings": [],
                    "warnings": warnings,
                    "message": _tail_text(proc.stderr),
                }

        return {
            "status": "ok",
            "findings": findings,
            "warnings": warnings,
            "message": f"完成检查，发现 {len(findings)} 条信号",
        }


class RuffFormatProvider(AuditProvider):
    name = "ruff-format"
    layer = "L1-native"

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        if _find_repo_tool(ctx.repo_root, "ruff") is None:
            return False, "未检测到 ruff 可执行文件，已跳过"
        return True, ""

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        ruff = _find_repo_tool(ctx.repo_root, "ruff")
        if ruff is None:
            return {"status": "skipped", "findings": [], "warnings": [], "message": "未检测到 ruff"}
        try:
            proc = _run_subprocess(
                [ruff, "format", "--check", "."],
                cwd=ctx.repo_root,
                timeout=60.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"ruff-format 执行失败: {exc}"],
                "message": str(exc),
            }

        if proc.returncode == 0:
            return {"status": "ok", "findings": [], "warnings": [], "message": "格式检查通过"}

        findings: list[dict[str, Any]] = []
        for line in (proc.stdout + "\n" + proc.stderr).splitlines():
            m = RUFF_REFORMAT_RE.match(line.strip())
            if not m:
                continue
            rel_file = _normalize_rel_posix(m.group(1), ctx.repo_root)
            if _matches_any_glob(rel_file, ctx.exclude_paths):
                continue
            findings.append(
                _normalize_finding(
                    {
                        "rule_id": "RUFF_FORMAT",
                        "severity": "P2",
                        "file": rel_file,
                        "line": 1,
                        "symbol": PurePosixPath(rel_file).name,
                        "message": "文件未通过 ruff format 格式校验",
                        "snippet": line.strip(),
                    },
                    default_provider=self.name,
                    default_layer=self.layer,
                    repo_root=ctx.repo_root,
                )
            )
        if not findings and proc.returncode != 0 and proc.stderr.strip():
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"ruff-format 执行告警: {_tail_text(proc.stderr)}"],
                "message": _tail_text(proc.stderr),
            }
        return {
            "status": "ok",
            "findings": findings,
            "warnings": [],
            "message": f"发现 {len(findings)} 个未格式化文件",
        }


class _BaseDjangoManageProvider(AuditProvider):
    layer = "L1-native"
    manage_args: tuple[str, ...] = ()
    rule_id: str = ""
    failure_message: str = ""

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        if not (ctx.repo_root / "manage.py").is_file():
            return False, "未检测到 manage.py，已跳过"
        return True, ""

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        py = _find_project_python(ctx.repo_root)
        try:
            proc = _run_subprocess(
                [py, "manage.py", *self.manage_args],
                cwd=ctx.repo_root,
                timeout=60.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"{self.name} 执行失败: {exc}"],
                "message": str(exc),
            }

        if proc.returncode == 0:
            return {"status": "ok", "findings": [], "warnings": [], "message": "检查通过"}

        combined = f"{proc.stdout}\n{proc.stderr}"
        if any(marker in combined for marker in DJANGO_ENV_SKIP_MARKERS):
            return {
                "status": "skipped",
                "findings": [],
                "warnings": [],
                "message": f"Django 环境或依赖未就绪，已跳过: {_tail_text(combined, 140)}",
            }

        finding = _normalize_finding(
            {
                "rule_id": self.rule_id,
                "severity": "P1",
                "file": "manage.py",
                "line": 1,
                "symbol": self.name,
                "message": f"{self.failure_message}: {_tail_text(combined)}",
                "snippet": _tail_text(combined, 160),
            },
            default_provider=self.name,
            default_layer=self.layer,
            repo_root=ctx.repo_root,
        )
        return {
            "status": "ok",
            "findings": [finding],
            "warnings": [],
            "message": self.failure_message,
        }


class DjangoCheckProvider(_BaseDjangoManageProvider):
    name = "django-check"
    manage_args = ("check",)
    rule_id = "DJANGO_SYSTEM_CHECK"
    failure_message = "manage.py check 检测到系统检查问题"


class DjangoMigrationsCheckProvider(_BaseDjangoManageProvider):
    name = "django-migrations-check"
    manage_args = ("makemigrations", "--check", "--dry-run")
    rule_id = "DJANGO_PENDING_MIGRATIONS"
    failure_message = "manage.py makemigrations --check 检测到未生成迁移"


class PipAuditProvider(AuditProvider):
    name = "pip-audit"
    layer = "L1-native"

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        if _find_repo_tool(ctx.repo_root, "pip-audit") is None:
            return False, "未检测到 pip-audit 可执行文件，已跳过"
        return True, ""

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        tool = _find_repo_tool(ctx.repo_root, "pip-audit")
        if tool is None:
            return {"status": "skipped", "findings": [], "warnings": [], "message": "未检测到 pip-audit"}
        try:
            proc = _run_subprocess(
                [tool, "--format", "json"],
                cwd=ctx.repo_root,
                timeout=60.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"pip-audit 执行失败: {exc}"],
                "message": str(exc),
            }

        stdout = proc.stdout.strip()
        if not stdout:
            if proc.returncode == 0:
                return {"status": "ok", "findings": [], "warnings": [], "message": "无已知漏洞"}
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"pip-audit 异常退出: {_tail_text(proc.stderr)}"],
                "message": _tail_text(proc.stderr),
            }

        try:
            data = json.loads(stdout)
        except json.JSONDecodeError as exc:
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"pip-audit JSON 解析失败: {exc}"],
                "message": str(exc),
            }

        deps = data.get("dependencies", []) if isinstance(data, dict) else data
        findings: list[dict[str, Any]] = []
        if isinstance(deps, list):
            for dep in deps:
                if not isinstance(dep, dict):
                    continue
                vulns = dep.get("vulns") or []
                pkg_name = str(dep.get("name") or "")
                pkg_ver = str(dep.get("version") or "")
                for vuln in vulns:
                    if not isinstance(vuln, dict):
                        continue
                    vuln_id = str(vuln.get("id") or "VULNERABILITY")
                    fix_versions = vuln.get("fix_versions") or []
                    fix_hint = f"（修复版本: {', '.join(map(str, fix_versions))}）" if fix_versions else ""
                    findings.append(
                        _normalize_finding(
                            {
                                "rule_id": "VULNERABLE_DEPENDENCY",
                                "severity": "P1",
                                "file": "pyproject.toml",
                                "line": 1,
                                "symbol": f"{pkg_name}=={pkg_ver}",
                                "message": f"依赖 {pkg_name} {pkg_ver} 存在漏洞 {vuln_id}{fix_hint}",
                                "snippet": str(vuln.get("description") or "")[:140],
                            },
                            default_provider=self.name,
                            default_layer=self.layer,
                            repo_root=ctx.repo_root,
                        )
                    )

        return {
            "status": "ok",
            "findings": findings,
            "warnings": [],
            "message": f"检查完成，发现 {len(findings)} 个漏洞依赖",
        }


class CodeConventionsTestProvider(AuditProvider):
    name = "code-conventions-test"
    layer = "L1-native"

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        target = ctx.repo_root / "tests" / "test_code_conventions.py"
        if not target.is_file():
            return False, "未检测到 tests/test_code_conventions.py，已跳过"
        if _find_repo_tool(ctx.repo_root, "pytest") is None:
            return False, "未检测到 pytest 可执行文件，已跳过"
        return True, ""

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        pytest_bin = _find_repo_tool(ctx.repo_root, "pytest")
        if pytest_bin is None:
            return {"status": "skipped", "findings": [], "warnings": [], "message": "未检测到 pytest"}
        try:
            proc = _run_subprocess(
                [pytest_bin, "tests/test_code_conventions.py", "-q"],
                cwd=ctx.repo_root,
                timeout=120.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"code-conventions-test 执行失败: {exc}"],
                "message": str(exc),
            }

        if proc.returncode == 0:
            return {"status": "ok", "findings": [], "warnings": [], "message": "约定测试全部通过"}

        combined = f"{proc.stdout}\n{proc.stderr}"
        finding = _normalize_finding(
            {
                "rule_id": "CODE_CONVENTIONS_FAILURE",
                "severity": "P1",
                "file": "tests/test_code_conventions.py",
                "line": 1,
                "symbol": "test_code_conventions",
                "message": f"代码约定测试失败: {_tail_text(combined)}",
                "snippet": _tail_text(combined, 160),
            },
            default_provider=self.name,
            default_layer=self.layer,
            repo_root=ctx.repo_root,
        )
        return {
            "status": "ok",
            "findings": [finding],
            "warnings": [],
            "message": "约定测试存在失败用例",
        }


# ---------------------------------------------------------------------------
# L2-ast Providers (Sibling Plugin Scripts)
# ---------------------------------------------------------------------------


class _SiblingJsonProvider(AuditProvider):
    layer = "L2-ast"
    sibling_plugin: str = ""
    script_filename: str = ""

    def _resolve(self, ctx: AuditContext) -> Path | None:
        return resolve_sibling_script(
            ctx.script_dir, self.sibling_plugin, self.script_filename
        )

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        if self._resolve(ctx) is None:
            return (
                False,
                f"未找到同级脚本 {self.sibling_plugin}/scripts/{self.script_filename}，已跳过",
            )
        return True, ""

    def _invoke_json(self, ctx: AuditContext, extra_args: list[str]) -> tuple[dict[str, Any] | None, str | None]:
        script = self._resolve(ctx)
        if script is None:
            return None, f"未找到同级脚本 {self.script_filename}"
        cmd = [sys.executable, str(script), *extra_args]
        try:
            proc = _run_subprocess(cmd, cwd=ctx.repo_root, timeout=120.0)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return None, f"{self.name} 执行异常: {exc}"
        if proc.returncode != 0:
            err = _tail_text(proc.stderr or proc.stdout)
            return None, f"{self.name} 返回非零退出码 ({proc.returncode}): {err}"
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            return None, f"{self.name} 输出非合法 JSON: {exc}"
        if not isinstance(payload, dict):
            return None, f"{self.name} 输出 JSON 顶层不是对象"
        return payload, None


class AstIdiomProvider(_SiblingJsonProvider):
    name = "ast-idiom"
    sibling_plugin = "framework-idiom-review"
    script_filename = "ast_idiom_scan.py"

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        args = ["--repo", str(ctx.repo_root), "--mode", "full", "--format", "json"]
        if ctx.exclude_paths:
            args.extend(["--exclude", *ctx.exclude_paths])
        if ctx.disabled_rules:
            args.extend(["--disable-rule", *sorted(ctx.disabled_rules)])

        payload, err = self._invoke_json(ctx, args)
        if err is not None or payload is None:
            return {
                "status": "error",
                "findings": [],
                "warnings": [err or f"{self.name} 执行失败"],
                "message": err or "执行失败",
            }

        raw_findings = payload.get("findings") or []
        findings = [
            _normalize_finding(
                item,
                default_provider=self.name,
                default_layer=self.layer,
                repo_root=ctx.repo_root,
            )
            for item in raw_findings
            if isinstance(item, dict)
        ]
        findings = [
            f for f in findings if not _matches_any_glob(f["file"], ctx.exclude_paths)
        ]
        warnings = [str(w) for w in (payload.get("warnings") or [])]
        return {
            "status": "ok",
            "findings": findings,
            "warnings": warnings,
            "message": f"扫描完成，共 {len(findings)} 条信号",
        }


class AstTestQualityProvider(_SiblingJsonProvider):
    name = "ast-test-quality"
    sibling_plugin = "post-deploy-acceptance"
    script_filename = "check_acceptance_assets.py"

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        args = ["--audit-all-tests", "--repo", str(ctx.repo_root), "--format", "json"]
        payload, err = self._invoke_json(ctx, args)
        if err is not None or payload is None:
            return {
                "status": "error",
                "findings": [],
                "warnings": [err or f"{self.name} 执行失败"],
                "message": err or "执行失败",
            }

        raw_findings = payload.get("findings") or []
        findings = [
            _normalize_finding(
                item,
                default_provider=self.name,
                default_layer=self.layer,
                repo_root=ctx.repo_root,
            )
            for item in raw_findings
            if isinstance(item, dict)
        ]
        findings = [
            f for f in findings if not _matches_any_glob(f["file"], ctx.exclude_paths)
        ]
        warnings = [str(w) for w in (payload.get("warnings") or [])]
        return {
            "status": "ok",
            "findings": findings,
            "warnings": warnings,
            "message": f"测试空壳扫描完成，共 {len(findings)} 条信号",
        }


class DjangoFactsProvider(_SiblingJsonProvider):
    name = "django-facts"
    sibling_plugin = "spec-reconciliation"
    script_filename = "extract_django_facts.py"

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        args = ["--repo", str(ctx.repo_root), "--format", "json"]
        payload, err = self._invoke_json(ctx, args)
        if err is not None or payload is None:
            return {
                "status": "error",
                "findings": [],
                "warnings": [err or f"{self.name} 执行失败"],
                "message": err or "执行失败",
            }

        ctx.facts_snapshot = payload
        warnings = [str(w) for w in (payload.get("warnings") or [])]
        summary = payload.get("summary") or {}
        model_count = summary.get("models", len(payload.get("models") or []))
        url_count = summary.get("urls", len(payload.get("urls") or []))
        return {
            "status": "ok",
            "findings": [],
            "warnings": warnings,
            "message": f"结构事实抽取完成（models={model_count}, urls={url_count}）",
        }


# ---------------------------------------------------------------------------
# L3-hygiene Provider
# ---------------------------------------------------------------------------


def _is_sensitive_tracked_path(rel_posix: str) -> bool:
    name_lower = PurePosixPath(rel_posix).name.lower()
    if name_lower.endswith(SENSITIVE_DOC_EXEMPT_SUFFIXES):
        return False
    if name_lower.startswith(SENSITIVE_ENV_EXEMPT_PREFIXES):
        return False
    if name_lower in SENSITIVE_EXACT_NAMES or name_lower.startswith(".env."):
        return True
    return name_lower.endswith(SENSITIVE_SUFFIXES)


def _mask_secret_token(token: str) -> str:
    if len(token) <= 10:
        return "***"
    return f"{token[:6]}...{token[-4:]}"


class RepoHygieneProvider(AuditProvider):
    name = "repo-hygiene"
    layer = "L3-hygiene"

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        return True, ""

    def _check_git_tracked_sensitive(
        self, ctx: AuditContext
    ) -> tuple[list[dict[str, Any]], bool]:
        try:
            proc = _run_subprocess(
                ["git", "ls-files", "-z"],
                cwd=ctx.repo_root,
                timeout=15.0,
            )
        except (OSError, subprocess.TimeoutExpired):
            return [], False

        if proc.returncode != 0:
            return [], False

        findings: list[dict[str, Any]] = []
        all_excludes = (*DEFAULT_SNAPSHOT_EXCLUDE_GLOBS, *ctx.exclude_paths)
        for raw_entry in proc.stdout.split("\x00"):
            if not raw_entry:
                continue
            rel_posix = raw_entry.replace("\\", "/")
            if _matches_any_glob(rel_posix, all_excludes):
                continue
            if _is_sensitive_tracked_path(rel_posix):
                findings.append(
                    _normalize_finding(
                        {
                            "rule_id": "TRACKED_SENSITIVE_FILE",
                            "severity": "P0",
                            "file": rel_posix,
                            "line": 1,
                            "symbol": PurePosixPath(rel_posix).name,
                            "message": f"Git 仓库跟踪了敏感或本地产物文件 `{rel_posix}`，请核实并移出版本控制。",
                            "snippet": rel_posix,
                            "waived": False,
                            "waive_reason": "",
                        },
                        default_provider=self.name,
                        default_layer=self.layer,
                        repo_root=ctx.repo_root,
                    )
                )
        return findings, True

    def _iter_business_text_files(self, ctx: AuditContext) -> list[tuple[str, Path]]:
        root_resolved = ctx.repo_root.resolve()
        results: list[tuple[str, Path]] = []
        all_excludes = (*DEFAULT_SNAPSHOT_EXCLUDE_GLOBS, *ctx.exclude_paths)

        for dirpath, dirnames, filenames in os.walk(ctx.repo_root):
            dir_path = Path(dirpath)
            dir_rel = _safe_rel_posix(dir_path, root_resolved)
            if dir_rel is None:
                dirnames[:] = []
                continue

            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                if dname.startswith(".") or dname in HYGIENE_EXCLUDE_DIRS:
                    continue
                sub_rel = dname if dir_rel == "." else f"{dir_rel}/{dname}"
                if _matches_any_glob(sub_rel, all_excludes):
                    continue
                kept_dirs.append(dname)
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                fpath = dir_path / fname
                rel_posix = _safe_rel_posix(fpath, root_resolved)
                if rel_posix is None:
                    continue
                if _matches_any_glob(rel_posix, all_excludes):
                    continue
                results.append((rel_posix, fpath))

        return results

    def _scan_hardcoded_secrets(self, ctx: AuditContext) -> list[dict[str, Any]]:
        findings: list[dict[str, Any]] = []
        for rel_posix, fpath in self._iter_business_text_files(ctx):
            try:
                if fpath.stat().st_size > MAX_TEXT_SCAN_BYTES:
                    continue
                raw_bytes = fpath.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw_bytes:
                continue
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                continue

            lines = text.splitlines()
            waivers = _parse_waivers(lines)
            for line_no, line in enumerate(lines, start=1):
                for kind, pattern in SECRET_PATTERNS:
                    match = pattern.search(line)
                    if not match:
                        continue
                    waived, reason = _match_waiver(
                        waivers, line_no, "HARDCODED_SECRET_CANDIDATE"
                    )
                    masked = _mask_secret_token(match.group(0))
                    findings.append(
                        _normalize_finding(
                            {
                                "rule_id": "HARDCODED_SECRET_CANDIDATE",
                                "severity": "P0",
                                "file": rel_posix,
                                "line": line_no,
                                "symbol": kind,
                                "message": f"检测到疑似硬编码密钥/私钥候选（{kind}: {masked}），请核实并改用环境变量注入。",
                                "snippet": line.replace(match.group(0), masked).strip()[:140],
                                "waived": waived,
                                "waive_reason": reason,
                            },
                            default_provider=self.name,
                            default_layer=self.layer,
                            repo_root=ctx.repo_root,
                        )
                    )
                    break
        return findings

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        tracked_findings, git_ok = self._check_git_tracked_sensitive(ctx)
        secret_findings = self._scan_hardcoded_secrets(ctx)
        findings = tracked_findings + secret_findings
        git_note = "已检查 Git 跟踪文件" if git_ok else "非 Git 仓库，已跳过跟踪文件检查"
        return {
            "status": "ok",
            "findings": findings,
            "warnings": [],
            "message": f"{git_note}，共发现 {len(findings)} 条卫生/安全信号",
        }


GIT_HOTSPOTS_COMMIT_LIMIT = 200
GIT_HOTSPOTS_TOP_N = 10


class GitHotspotsProvider(AuditProvider):
    """Read-only Git churn hotspot statistics for L5 architecture inflection review."""

    name = "git-hotspots"
    layer = "L3-hygiene"

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        try:
            proc = _run_subprocess(
                ["git", "rev-parse", "--is-inside-work-tree"],
                cwd=ctx.repo_root,
                timeout=10.0,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False, "未检测到可用 git 或非 Git 仓库，已跳过"
        if proc.returncode != 0 or proc.stdout.strip().lower() != "true":
            return False, "非 Git 仓库，已跳过"
        return True, ""

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        try:
            proc = _run_subprocess(
                [
                    "git",
                    "log",
                    f"-n{GIT_HOTSPOTS_COMMIT_LIMIT}",
                    "--name-only",
                    "--pretty=format:",
                ],
                cwd=ctx.repo_root,
                timeout=20.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"git-hotspots 执行失败: {exc}"],
                "message": str(exc),
            }

        if proc.returncode != 0:
            return {
                "status": "skipped",
                "findings": [],
                "warnings": [],
                "message": "尚无 Git 提交历史，已跳过",
            }

        all_excludes = (*DEFAULT_SNAPSHOT_EXCLUDE_GLOBS, *ctx.exclude_paths)
        counts: dict[str, int] = {}
        for raw_line in proc.stdout.splitlines():
            rel_posix = raw_line.strip().replace("\\", "/")
            if not rel_posix:
                continue
            if _matches_any_glob(rel_posix, all_excludes):
                continue
            if not (ctx.repo_root / rel_posix).is_file():
                continue
            counts[rel_posix] = counts.get(rel_posix, 0) + 1

        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:GIT_HOTSPOTS_TOP_N]
        ctx.git_hotspots = [
            {"file": path, "commits": count} for path, count in ranked
        ]
        return {
            "status": "ok",
            "findings": [],
            "warnings": [],
            "message": f"统计近 {GIT_HOTSPOTS_COMMIT_LIMIT} 次提交，汇总 Top {len(ctx.git_hotspots)} 修改热点",
        }


# ---------------------------------------------------------------------------
# L4-docs Provider
# ---------------------------------------------------------------------------


def _extract_link_target(raw_inside: str) -> str:
    text = raw_inside.strip()
    if text.startswith("<") and ">" in text:
        return text[1 : text.index(">")].strip()
    # Strip optional title: target "title" or target 'title'
    parts = text.split(None, 1)
    return parts[0].strip() if parts else ""


def _discover_baseline_docs(
    repo_root: Path, exclude_paths: tuple[str, ...]
) -> list[str]:
    root_resolved = repo_root.resolve()
    candidates: list[Path] = []
    for rel in (
        "PRD.md",
        "TDD.md",
        "docs/PRD.md",
        "docs/TDD.md",
        "docs/development-milestones.md",
    ):
        p = repo_root / rel
        if p.is_file():
            candidates.append(p)

    for folder in (repo_root / "docs" / "baseline", repo_root / "docs" / "original_doc"):
        if folder.is_dir():
            for md in sorted(folder.glob("*.md")):
                if md.is_file():
                    candidates.append(md)

    discovered: set[str] = set()
    for path in candidates:
        rel_posix = _safe_rel_posix(path, root_resolved)
        if rel_posix is None:
            continue
        if _matches_any_glob(rel_posix, exclude_paths):
            continue
        discovered.add(rel_posix)
    return sorted(discovered)


class DocsHealthProvider(AuditProvider):
    name = "docs-health"
    layer = "L4-docs"

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        return True, ""

    def _iter_doc_markdown_files(self, ctx: AuditContext) -> list[tuple[str, Path]]:
        docs_dir = ctx.repo_root / "docs"
        if not docs_dir.is_dir():
            return []
        root_resolved = ctx.repo_root.resolve()
        all_excludes = (*DEFAULT_SNAPSHOT_EXCLUDE_GLOBS, *ctx.exclude_paths)
        results: list[tuple[str, Path]] = []

        for dirpath, dirnames, filenames in os.walk(docs_dir):
            dir_path = Path(dirpath)
            dir_rel = _safe_rel_posix(dir_path, root_resolved)
            if dir_rel is None:
                dirnames[:] = []
                continue

            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                if dname.startswith(".") or dname in {".git", "node_modules", "__pycache__"}:
                    continue
                sub_rel = f"{dir_rel}/{dname}"
                if _matches_any_glob(sub_rel, all_excludes):
                    continue
                kept_dirs.append(dname)
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                if not fname.lower().endswith(".md"):
                    continue
                fpath = dir_path / fname
                rel_posix = _safe_rel_posix(fpath, root_resolved)
                if rel_posix is None:
                    continue
                if _matches_any_glob(rel_posix, all_excludes):
                    continue
                results.append((rel_posix, fpath))

        return results

    def _scan_markdown_links(self, ctx: AuditContext) -> tuple[list[dict[str, Any]], list[str]]:
        findings: list[dict[str, Any]] = []
        warnings: list[str] = []
        for rel_posix, md_path in self._iter_doc_markdown_files(ctx):
            try:
                content = md_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                warnings.append(f"跳过不可读取文档 {rel_posix}: {exc}")
                continue

            lines = content.splitlines()
            waivers = _parse_waivers(lines)
            in_fence = False
            fence_char = ""
            fence_len = 0

            for line_no, raw_line in enumerate(lines, start=1):
                fence_match = MD_FENCE_RE.match(raw_line)
                if fence_match:
                    marker = fence_match.group(1)
                    if not in_fence:
                        in_fence = True
                        fence_char = marker[0]
                        fence_len = len(marker)
                    elif marker[0] == fence_char and len(marker) >= fence_len:
                        in_fence = False
                        fence_char = ""
                        fence_len = 0
                    continue
                if in_fence:
                    continue

                scrubbed = INLINE_CODE_RE.sub("", raw_line)
                for link_match in MD_LINK_RE.finditer(scrubbed):
                    raw_target = _extract_link_target(link_match.group(1))
                    if not raw_target or raw_target.startswith("#"):
                        continue
                    lower_target = raw_target.lower()
                    if lower_target.startswith(IGNORED_LINK_SCHEMES):
                        continue

                    path_part = raw_target.split("#", 1)[0].split("?", 1)[0]
                    path_part = unquote(path_part).strip()
                    if not path_part:
                        continue

                    try:
                        if path_part.startswith("/"):
                            resolved_target = ctx.repo_root / path_part.lstrip("/")
                        else:
                            resolved_target = md_path.parent / path_part
                        exists = resolved_target.exists()
                    except OSError:
                        exists = False

                    if exists:
                        continue

                    waived, reason = _match_waiver(
                        waivers, line_no, "BROKEN_DOC_LINK"
                    )
                    findings.append(
                        _normalize_finding(
                            {
                                "rule_id": "BROKEN_DOC_LINK",
                                "severity": "P2",
                                "file": rel_posix,
                                "line": line_no,
                                "symbol": raw_target,
                                "message": f"文档相对链接指向不存在的目标: `{raw_target}`",
                                "snippet": raw_line.strip()[:140],
                                "waived": waived,
                                "waive_reason": reason,
                            },
                            default_provider=self.name,
                            default_layer=self.layer,
                            repo_root=ctx.repo_root,
                        )
                    )
        return findings, warnings

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        ctx.baseline_docs = _discover_baseline_docs(ctx.repo_root, ctx.exclude_paths)
        findings, warnings = self._scan_markdown_links(ctx)
        return {
            "status": "ok",
            "findings": findings,
            "warnings": warnings,
            "message": f"发现 {len(ctx.baseline_docs)} 份基线文档，{len(findings)} 条断链",
        }


# ---------------------------------------------------------------------------
# Project Contract (.repo-health-audit.json) & Custom Providers
# ---------------------------------------------------------------------------


class ContractCommandProvider(AuditProvider):
    """Dynamic provider built from extra_checks / optional_heavy_checks."""

    def __init__(self, spec: dict[str, Any], *, is_heavy: bool = False) -> None:
        self.name = str(spec.get("name") or "custom-check")
        self.layer = str(spec.get("layer") or "L1-native")
        self.command = spec.get("command")
        self.output_format = str(spec.get("format") or "exit-code")
        try:
            self.timeout_seconds = float(spec.get("timeout_seconds") or 30.0)
        except (TypeError, ValueError):
            self.timeout_seconds = 30.0
        self.is_heavy = is_heavy

    def is_available(self, ctx: AuditContext) -> tuple[bool, str]:
        if self.is_heavy and not ctx.include_heavy:
            return False, "未启用 --include-heavy，默认跳过重型检查"
        if not self.command or not isinstance(self.command, (list, str)):
            return False, "扩展检查未配置有效 command"
        return True, ""

    def run(self, ctx: AuditContext) -> dict[str, Any]:
        if isinstance(self.command, str):
            cmd = shlex.split(self.command)
        elif isinstance(self.command, list):
            cmd = [str(part) for part in self.command]
        else:
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"扩展检查 {self.name} command 格式无效"],
                "message": "command 格式无效",
            }

        if not cmd:
            return {
                "status": "error",
                "findings": [],
                "warnings": [f"扩展检查 {self.name} command 为空"],
                "message": "command 为空",
            }

        try:
            proc = _run_subprocess(cmd, cwd=ctx.repo_root, timeout=self.timeout_seconds)
        except (OSError, subprocess.TimeoutExpired) as exc:
            msg = f"扩展检查 {self.name} 执行失败: {exc}"
            return {
                "status": "error",
                "findings": [],
                "warnings": [msg],
                "message": msg,
            }

        if self.output_format == "unified-json":
            stdout = proc.stdout.strip()
            if not stdout:
                msg = f"扩展检查 {self.name} 未输出 JSON (exit={proc.returncode})"
                return {
                    "status": "error",
                    "findings": [],
                    "warnings": [msg],
                    "message": msg,
                }
            try:
                payload = json.loads(stdout)
            except json.JSONDecodeError as exc:
                msg = f"扩展检查 {self.name} 输出非法 JSON: {exc}"
                return {
                    "status": "error",
                    "findings": [],
                    "warnings": [msg],
                    "message": msg,
                }
            if not isinstance(payload, dict):
                msg = f"扩展检查 {self.name} JSON 顶层不是对象"
                return {
                    "status": "error",
                    "findings": [],
                    "warnings": [msg],
                    "message": msg,
                }
            raw_findings = payload.get("findings") or []
            findings = [
                _normalize_finding(
                    item,
                    default_provider=self.name,
                    default_layer=self.layer,
                    repo_root=ctx.repo_root,
                )
                for item in raw_findings
                if isinstance(item, dict)
            ]
            findings = [
                f for f in findings if not _matches_any_glob(f["file"], ctx.exclude_paths)
            ]
            warnings = [str(w) for w in (payload.get("warnings") or [])]
            return {
                "status": "ok",
                "findings": findings,
                "warnings": warnings,
                "message": f"完成检查，发现 {len(findings)} 条信号",
            }

        # exit-code mode
        if proc.returncode == 0:
            return {"status": "ok", "findings": [], "warnings": [], "message": "退出码 0，检查通过"}

        combined = f"{proc.stdout}\n{proc.stderr}"
        safe_rule = re.sub(r"[^A-Za-z0-9]+", "_", self.name).strip("_").upper() or "CHECK"
        finding = _normalize_finding(
            {
                "rule_id": f"EXTRA_CHECK_{safe_rule}",
                "severity": "P1",
                "file": CONTRACT_FILENAME,
                "line": 1,
                "symbol": self.name,
                "message": f"扩展检查 {self.name} 返回非零退出码 ({proc.returncode})",
                "snippet": _tail_text(combined, 160),
            },
            default_provider=self.name,
            default_layer=self.layer,
            repo_root=ctx.repo_root,
        )
        return {
            "status": "ok",
            "findings": [finding],
            "warnings": [],
            "message": f"非零退出码 ({proc.returncode})",
        }


def _load_contract(repo_root: Path) -> tuple[dict[str, Any], str | None]:
    contract_path = repo_root / CONTRACT_FILENAME
    if not contract_path.is_file():
        return {}, None
    try:
        raw_text = contract_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {}, f"读取或解析 {CONTRACT_FILENAME} 失败，已回退默认配置: {exc}"
    if not isinstance(data, dict):
        return {}, f"{CONTRACT_FILENAME} 顶层必须是 JSON 对象，已回退默认配置"
    return data, None


# ---------------------------------------------------------------------------
# Provider Registry & Orchestration
# ---------------------------------------------------------------------------


PROVIDER_REGISTRY: list[AuditProvider] = [
    RuffCheckProvider(),
    RuffFormatProvider(),
    DjangoCheckProvider(),
    DjangoMigrationsCheckProvider(),
    PipAuditProvider(),
    CodeConventionsTestProvider(),
    AstIdiomProvider(),
    AstTestQualityProvider(),
    DjangoFactsProvider(),
    RepoHygieneProvider(),
    GitHotspotsProvider(),
    DocsHealthProvider(),
]


# ast-audit: ignore=DEAD_CODE_CANDIDATE reason="可扩展 Provider 公共注册入口"
def register_provider(provider: AuditProvider) -> None:
    """Register an additional AuditProvider instance into PROVIDER_REGISTRY."""
    PROVIDER_REGISTRY.append(provider)


def _should_run_provider(
    provider: AuditProvider,
    *,
    only: set[str] | None,
    skip: set[str] | None,
    disabled_providers: set[str],
) -> tuple[bool, str]:
    if provider.name in disabled_providers:
        return False, f"已在 {CONTRACT_FILENAME} 中禁用"
    if skip and (provider.name in skip or provider.layer in skip):
        return False, "已被 --skip 过滤跳过"
    if only and (provider.name not in only and provider.layer not in only):
        return False, "未匹配 --only 过滤条件，已跳过"
    return True, ""


def _build_contract_providers(contract: dict[str, Any], warnings: list[str]) -> list[AuditProvider]:
    providers: list[AuditProvider] = []
    for key, is_heavy in (("extra_checks", False), ("optional_heavy_checks", True)):
        entries = contract.get(key)
        if entries is None:
            continue
        if not isinstance(entries, list):
            warnings.append(f"{CONTRACT_FILENAME} 中的 {key} 不是列表，已忽略")
            continue
        for idx, item in enumerate(entries):
            if not isinstance(item, dict) or not item.get("name"):
                warnings.append(f"{CONTRACT_FILENAME} 中的 {key}[{idx}] 缺少 name 或非对象，已忽略")
                continue
            providers.append(ContractCommandProvider(item, is_heavy=is_heavy))
    return providers


def run_audit(
    repo_root: Path,
    *,
    only: set[str] | None = None,
    skip: set[str] | None = None,
    include_heavy: bool = False,
) -> dict[str, Any]:
    """Run L1-L4 repository health audit orchestration and return unified report dict."""
    root = Path(repo_root).resolve()
    script_dir = Path(__file__).resolve().parent
    warnings: list[str] = []

    contract, contract_error = _load_contract(root)
    if contract_error:
        warnings.append(contract_error)

    raw_excludes = contract.get("exclude_paths")
    exclude_paths = (
        tuple(str(x) for x in raw_excludes if isinstance(x, str) and x.strip())
        if isinstance(raw_excludes, list)
        else ()
    )
    raw_disabled_providers = contract.get("disabled_providers")
    disabled_providers = (
        {str(x) for x in raw_disabled_providers if isinstance(x, str) and x.strip()}
        if isinstance(raw_disabled_providers, list)
        else set()
    )
    raw_disabled_rules = contract.get("disabled_rules")
    disabled_rules = (
        {str(x).strip().upper() for x in raw_disabled_rules if isinstance(x, str) and x.strip()}
        if isinstance(raw_disabled_rules, list)
        else set()
    )

    ctx = AuditContext(
        repo_root=root,
        script_dir=script_dir,
        contract=contract,
        exclude_paths=exclude_paths,
        disabled_providers=disabled_providers,
        disabled_rules=disabled_rules,
        include_heavy=include_heavy,
        warnings=warnings,
    )

    all_providers: list[AuditProvider] = [
        *PROVIDER_REGISTRY,
        *_build_contract_providers(contract, ctx.warnings),
    ]

    providers_meta: dict[str, dict[str, Any]] = {}
    all_findings: list[dict[str, Any]] = []

    for provider in all_providers:
        allowed, filter_reason = _should_run_provider(
            provider,
            only=only,
            skip=skip,
            disabled_providers=ctx.disabled_providers,
        )
        if not allowed:
            providers_meta[provider.name] = {
                "name": provider.name,
                "layer": provider.layer,
                "status": "skipped",
                "duration_ms": 0,
                "summary": _build_provider_summary([]),
                "message": filter_reason,
            }
            continue

        available, avail_reason = provider.is_available(ctx)
        if not available:
            providers_meta[provider.name] = {
                "name": provider.name,
                "layer": provider.layer,
                "status": "skipped",
                "duration_ms": 0,
                "summary": _build_provider_summary([]),
                "message": avail_reason,
            }
            continue

        started = time.monotonic()
        try:
            outcome = provider.run(ctx)
        except Exception as exc:  # Defensive isolation across providers
            outcome = {
                "status": "error",
                "findings": [],
                "warnings": [f"Provider {provider.name} 未预期异常: {exc}"],
                "message": str(exc),
            }
        duration_ms = int((time.monotonic() - started) * 1000)

        p_warnings = [str(w) for w in (outcome.get("warnings") or [])]
        ctx.warnings.extend(p_warnings)

        disabled_upper = {r.strip().upper() for r in ctx.disabled_rules}
        p_findings = [
            f
            for f in (outcome.get("findings") or [])
            if isinstance(f, dict)
            and str(f.get("rule_id") or "").strip().upper() not in disabled_upper
        ]
        all_findings.extend(p_findings)

        providers_meta[provider.name] = {
            "name": provider.name,
            "layer": provider.layer,
            "status": str(outcome.get("status") or "ok"),
            "duration_ms": duration_ms,
            "summary": _build_provider_summary(p_findings),
            "message": str(outcome.get("message") or ""),
        }

    def _sort_key(item: dict[str, Any]) -> tuple[int, str, str, int, str, str]:
        return (
            SEVERITY_ORDER.get(str(item.get("severity")), 9),
            str(item.get("layer") or ""),
            str(item.get("file") or ""),
            int(item.get("line") or 1),
            str(item.get("rule_id") or ""),
            str(item.get("symbol") or ""),
        )

    active_findings = sorted(
        (f for f in all_findings if not f.get("waived")), key=_sort_key
    )
    waived_findings = sorted(
        (f for f in all_findings if f.get("waived")), key=_sort_key
    )

    by_severity = {"P0": 0, "P1": 0, "P2": 0}
    by_layer: dict[str, int] = {layer: 0 for layer in DEFAULT_LAYERS}
    for item in active_findings:
        sev = str(item.get("severity") or "P2")
        if sev in by_severity:
            by_severity[sev] += 1
        layer = str(item.get("layer") or "L1-native")
        by_layer[layer] = by_layer.get(layer, 0) + 1

    return {
        "schema_version": SCHEMA_VERSION,
        "status": "ok",
        "repo": root.as_posix(),
        "providers": providers_meta,
        "summary": {
            "total_active": len(active_findings),
            "total_waived": len(waived_findings),
            "by_severity": by_severity,
            "by_layer": by_layer,
        },
        "findings": active_findings,
        "waived_findings": waived_findings,
        "facts_snapshot": ctx.facts_snapshot,
        "baseline_docs": ctx.baseline_docs,
        "git_hotspots": ctx.git_hotspots,
        "warnings": ctx.warnings,
        "contract_error": contract_error,
    }


def _esc(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def format_markdown(result: dict[str, Any]) -> str:
    summary = result["summary"]
    by_sev = summary["by_severity"]
    by_layer = summary["by_layer"]
    lines = [
        "# 全仓健康体检报告（repo-health-audit）",
        "",
        f"- **目标仓库**：`{result['repo']}`",
        f"- **状态**：`{result['status']}`",
        f"- **未豁免活跃发现**：**{summary['total_active']}**（P0={by_sev['P0']} | P1={by_sev['P1']} | P2={by_sev['P2']}）",
        f"- **已登记豁免技术债**：{summary['total_waived']}",
        "- **层级分布（活跃）**："
        + " | ".join(f"{k}={v}" for k, v in by_layer.items()),
        "",
    ]

    if result.get("contract_error"):
        lines.extend([f"> **契约告警**：{result['contract_error']}", ""])

    lines.extend(
        [
            "## Provider 执行状态",
            "",
            "| Provider | 层级 | 状态 | 耗时 (ms) | 活跃信号 | 已豁免 | 说明 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for p in result["providers"].values():
        p_sum = p["summary"]
        lines.append(
            f"| `{_esc(p['name'])}` | `{_esc(p['layer'])}` | `{_esc(p['status'])}` | {p['duration_ms']} | {p_sum['active']} | {p_sum['waived']} | {_esc(p['message'])} |"
        )
    lines.append("")

    findings = result["findings"]
    lines.extend(["## 发现清单（P0 / P1 / P2）", ""])
    if findings:
        lines.extend(
            [
                "| 级别 | 层级 | Provider | 规则 | 文件 | 行号 | 说明 |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for item in findings[:200]:
            lines.append(
                f"| {item['severity']} | `{_esc(item['layer'])}` | `{_esc(item['provider'])}` | `{_esc(item['rule_id'])}` | `{_esc(item['file'])}` | {item['line']} | {_esc(item['message'])} |"
            )
        if len(findings) > 200:
            lines.append(f"\n> 仅展示前 200 条，共 {len(findings)} 条活跃发现。")
        lines.append("")
    else:
        lines.extend(["未发现未豁免的活跃问题。", ""])

    waived = result["waived_findings"]
    lines.extend(["## 已登记有意技术债台账", ""])
    if waived:
        lines.extend(
            [
                "| 规则 | 文件 | 行号 | 豁免理由 |",
                "| --- | --- | --- | --- |",
            ]
        )
        for item in waived:
            reason = item["waive_reason"] or "未填写理由"
            lines.append(
                f"| `{_esc(item['rule_id'])}` | `{_esc(item['file'])}` | {item['line']} | {_esc(reason)} |"
            )
        lines.append("")
    else:
        lines.extend(["无已登记行内豁免条目。", ""])

    facts = result.get("facts_snapshot") or {}
    lines.extend(["## L2 结构事实快照摘要（django-facts）", ""])
    if facts:
        models = facts.get("models") or []
        urls = facts.get("urls") or []
        perms = facts.get("permissions") or []
        lines.append(
            f"- Models/Pages: **{len(models)}** | URLs: **{len(urls)}** | Permissions: **{len(perms)}**"
        )
        if models:
            model_names = ", ".join(f"`{m['name']}`" for m in models[:25] if isinstance(m, dict) and m.get("name"))
            lines.append(f"- 核心模型清单：{model_names}")
        lines.append("")
    else:
        lines.extend(["未生成结构事实快照（可能被过滤或未找到抽取脚本）。", ""])

    git_hotspots = result.get("git_hotspots") or []
    lines.extend(["## L3 Git 修改热点 Top 10（演进拐点参考）", ""])
    if git_hotspots:
        lines.extend(
            [
                "| 文件 | 近 200 次提交变更次数 |",
                "| --- | --- |",
            ]
        )
        for item in git_hotspots:
            lines.append(f"| `{_esc(item['file'])}` | {item['commits']} |")
        lines.append("")
    else:
        lines.extend(["无可用 Git 修改热点数据（非 Git 仓库、无提交或被过滤）。", ""])

    baseline_docs = result.get("baseline_docs") or []
    lines.extend(["## L4 基线文档清单", ""])
    if baseline_docs:
        for doc in baseline_docs:
            lines.append(f"- `{doc}`")
        lines.append("")
    else:
        lines.extend(["未发现约定基线文档。", ""])

    if result["warnings"]:
        lines.extend(["## 扫描告警", ""])
        for warn in result["warnings"]:
            lines.append(f"- {warn}")
        lines.append("")

    return "\n".join(lines)


def _parse_csv_arg(raw: str | None) -> set[str] | None:
    if raw is None:
        return None
    items = {part.strip() for part in raw.split(",") if part.strip()}
    return items or None


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="可扩展全仓健康体检 L1–L4 编排引擎（repo-health-audit）"
    )
    parser.add_argument("--repo", required=True, help="目标仓库根目录路径")
    parser.add_argument(
        "--only",
        default=None,
        help="仅运行指定层级或 Provider（逗号分隔，例如 L2-ast,repo-hygiene）",
    )
    parser.add_argument(
        "--skip",
        default=None,
        help="跳过指定层级或 Provider（逗号分隔，例如 L1-native,docs-health）",
    )
    parser.add_argument(
        "--include-heavy",
        action="store_true",
        help="启用 .repo-health-audit.json 中的 optional_heavy_checks",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="输出格式：json（默认）或 markdown",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="将报告同时写入指定文件路径（自动创建父目录，UTF-8 编码）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    result = run_audit(
        Path(args.repo),
        only=_parse_csv_arg(args.only),
        skip=_parse_csv_arg(args.skip),
        include_heavy=bool(args.include_heavy),
    )
    rendered = (
        format_markdown(result)
        if args.format == "markdown"
        else json.dumps(result, ensure_ascii=False, indent=2)
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
