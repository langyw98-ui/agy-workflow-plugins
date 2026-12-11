#!/usr/bin/env python3
"""PreToolUse hook gate ensuring spec/PRD/TDD reconciliation before branch closeout."""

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


def has_baseline_docs(repo_root: Path) -> bool:
    candidates = [
        repo_root / "docs" / "original_doc",
        repo_root / "docs" / "superpowers" / "specs",
        repo_root / "PRD.md",
        repo_root / "TDD.md",
    ]
    for path in candidates:
        if path.is_file():
            return True
        if path.is_dir() and any(path.glob("*.md")):
            return True
    return False


def latest_commit_timestamp(repo_root: str, pathspecs: list[str]) -> int:
    out = run_git(repo_root, ["log", "-1", "--format=%ct", "--", *pathspecs])
    if not out:
        return 0
    try:
        return int(out)
    except ValueError:
        return 0


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        allow()

    tool_call = payload.get("toolCall") or {}
    if tool_call.get("name") != "run_command":
        allow()

    args = tool_call.get("args") or {}
    cmd = args.get("CommandLine") or ""
    if not cmd or "SKIP_SPEC_RECONCILIATION=1" in cmd:
        allow()

    if not FINISHING_CMD_RE.search(cmd):
        allow()

    cwd = payload.get("cwd") or os.getcwd()
    repo_root_str = run_git(cwd, ["rev-parse", "--show-toplevel"])
    if not repo_root_str:
        allow()

    repo_root = Path(repo_root_str)
    if not has_baseline_docs(repo_root):
        allow()

    # Compare latest non-doc code commit timestamp against latest reconciliation
    # marker or PRD/TDD backfill commit timestamp.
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
        [
            "docs/superpowers/reconciliation/",
            "docs/original_doc/PRD.md",
            "docs/original_doc/TDD.md",
            "PRD.md",
            "TDD.md",
        ],
    )

    # Also allow if a fresh/uncommitted reconciliation record exists in working tree.
    reconcile_dir = repo_root / "docs" / "superpowers" / "reconciliation"
    has_fresh_marker = reconcile_dir.is_dir() and any(
        int(p.stat().st_mtime) >= latest_code_ts for p in reconcile_dir.glob("*.md")
    )

    if reconcile_ts >= latest_code_ts or has_fresh_marker:
        allow()

    deny(
        "Spec/PRD/TDD reconciliation required before merging, pushing, or creating a PR. "
        "Load and execute the `spec-reconciliation` skill first: compare implementation "
        "against PRD/TDD/Spec/Milestones, report the COMPLETE list of differences to the "
        "user, wait for explicit user approval before editing docs, and record the outcome "
        "under docs/superpowers/reconciliation/. (If the user explicitly asks to skip, "
        "prefix the command with SKIP_SPEC_RECONCILIATION=1.)"
    )


if __name__ == "__main__":
    main()
