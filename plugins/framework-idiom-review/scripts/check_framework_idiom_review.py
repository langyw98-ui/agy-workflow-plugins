#!/usr/bin/env python3
"""PreToolUse hard gate for two-stage incremental framework idiom review.

Stage 1 (Spec -> Plan):
  Blocks creating/editing docs/superpowers/plans/*.md unless the latest active
  Spec under docs/superpowers/specs/*.md contains a framework/plugin idiom check
  section ("框架/插件惯用法偏离检查" or equivalent heading).

Stage 2 (Impl -> Reconciliation / Merge / Push / PR):
  Blocks writing docs/superpowers/reconciliation/*.md (or running git merge /
  gh pr create / git push when unreconciled code commits exist) unless a fresh
  docs/superpowers/evidence/*-idiom-review.md record exists with mtime or commit
  timestamp >= the latest non-doc code commit timestamp.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

FINISHING_CMD_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:"
    r"git\s+merge\b(?!.*(?:--ff-only|--abort|--continue))"
    r"|gh\s+pr\s+create\b"
    r"|git\s+push\b(?!.*--delete)"
    r")"
)

SPEC_IDIOM_SECTION_RE = re.compile(
    r"(?:^|\n)#{1,6}\s+.*框架.*惯用法|框架/插件惯用法偏离检查",
    re.MULTILINE,
)


def allow() -> None:
    print(json.dumps({"decision": "allow"}))
    sys.exit(0)


def deny(reason: str) -> None:
    print(json.dumps({"decision": "deny", "reason": reason}))
    sys.exit(0)


def run_git(cwd: str, args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()
    except Exception:
        return None


def is_superpowers_repo(repo_root: Path) -> bool:
    return (
        (repo_root / "docs" / "superpowers").is_dir()
        or (repo_root / "docs" / "development-milestones.md").is_file()
    )


def latest_md_file(directory: Path, pattern: str = "*.md") -> Path | None:
    if not directory.is_dir():
        return None
    files = [p for p in directory.glob(pattern) if p.is_file()]
    if not files:
        return None
    return max(files, key=lambda p: p.stat().st_mtime)


def latest_commit_timestamp(repo_root: str, pathspecs: list[str]) -> int:
    out = run_git(repo_root, ["log", "-1", "--format=%ct", "--", *pathspecs])
    if not out:
        return 0
    try:
        return int(out)
    except ValueError:
        return 0


def has_fresh_idiom_review_evidence(repo_root: Path, latest_code_ts: int) -> bool:
    evidence_dir = repo_root / "docs" / "superpowers" / "evidence"
    review_commit_ts = latest_commit_timestamp(
        str(repo_root),
        ["docs/superpowers/evidence/*-idiom-review.md"],
    )
    if review_commit_ts >= latest_code_ts:
        return True

    if not evidence_dir.is_dir():
        return False

    for path in evidence_dir.glob("*-idiom-review.md"):
        if not path.is_file():
            continue
        if int(path.stat().st_mtime) >= latest_code_ts:
            try:
                if len(path.read_text(encoding="utf-8").strip()) >= 20:
                    return True
            except OSError:
                continue
    return False


def check_stage1_spec_before_plan(repo_root: Path) -> None:
    specs_dir = repo_root / "docs" / "superpowers" / "specs"
    latest_spec = latest_md_file(specs_dir)
    if latest_spec is None:
        allow()

    try:
        content = latest_spec.read_text(encoding="utf-8")
    except OSError:
        allow()

    if SPEC_IDIOM_SECTION_RE.search(content):
        allow()

    deny(
        "Blocked by framework-idiom-review (Stage 1): latest Spec "
        f"({latest_spec.relative_to(repo_root)}) is missing the required "
        "「框架/插件惯用法偏离检查」 section. Load `framework-idiom-review`, "
        "review the Spec's incremental design against framework/plugin best "
        "practices, add the section to the Spec, and get user confirmation "
        "before creating an implementation Plan."
    )


def check_stage2_before_closeout(repo_root: Path, *, require_unreconciled_only: bool) -> None:
    repo_root_str = str(repo_root)
    latest_code_ts = latest_commit_timestamp(
        repo_root_str,
        [
            ":(exclude)docs/",
            ":(exclude)*.md",
        ],
    )
    if latest_code_ts == 0:
        allow()

    reconcile_ts = latest_commit_timestamp(
        repo_root_str,
        ["docs/superpowers/reconciliation/"],
    )
    if require_unreconciled_only and reconcile_ts >= latest_code_ts:
        allow()

    if has_fresh_idiom_review_evidence(repo_root, latest_code_ts):
        allow()

    deny(
        "Blocked by framework-idiom-review (Stage 2): final incremental "
        "framework/plugin idiom review is required after all Spec coding "
        "completes and before reconciliation/merge/PR/push. Load "
        "`framework-idiom-review`, comprehensively review the full incremental "
        "diff (`git diff <base>..HEAD`), report findings to the user, and save "
        "the record under docs/superpowers/evidence/<YYYY-MM-DD>-<topic>-idiom-review.md. "
        "(If the user explicitly asks to skip on a shell command, prefix it with "
        "SKIP_FRAMEWORK_IDIOM_REVIEW=1.)"
    )


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        allow()

    tool_call = payload.get("toolCall") or {}
    tool_name = tool_call.get("name")
    args = tool_call.get("args") or {}
    cwd = payload.get("cwd") or os.getcwd()

    repo_root_str = run_git(cwd, ["rev-parse", "--show-toplevel"])
    if not repo_root_str:
        allow()

    repo_root = Path(repo_root_str).resolve()
    if not is_superpowers_repo(repo_root):
        allow()

    if tool_name in {"edit_file", "write_file"}:
        raw_path = args.get("Path") or ""
        if not raw_path:
            allow()
        target_path = Path(raw_path).resolve()
        try:
            rel_path = target_path.relative_to(repo_root)
        except ValueError:
            allow()

        parts = rel_path.parts
        if (
            len(parts) >= 4
            and parts[:3] == ("docs", "superpowers", "plans")
            and rel_path.suffix.lower() == ".md"
        ):
            check_stage1_spec_before_plan(repo_root)

        if (
            len(parts) >= 4
            and parts[:3] == ("docs", "superpowers", "reconciliation")
            and rel_path.suffix.lower() == ".md"
        ):
            check_stage2_before_closeout(repo_root, require_unreconciled_only=False)

        allow()

    if tool_name == "run_command":
        cmd = args.get("CommandLine") or ""
        if not cmd or "SKIP_FRAMEWORK_IDIOM_REVIEW=1" in cmd:
            allow()
        if FINISHING_CMD_RE.search(cmd):
            check_stage2_before_closeout(repo_root, require_unreconciled_only=True)

    allow()


if __name__ == "__main__":
    main()
