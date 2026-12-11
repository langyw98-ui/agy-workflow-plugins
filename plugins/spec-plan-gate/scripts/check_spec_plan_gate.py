#!/usr/bin/env python3
"""PreToolUse gate enforcing spec -> plan -> impl before editing code."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

DOC_EXTENSIONS = {".md", ".markdown", ".txt", ".rst"}
NON_CODE_TOP_DIRS = {"docs", ".agents", ".agent"}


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


def latest_md_mtime(directory: Path) -> float:
    if not directory.is_dir():
        return 0.0
    mtimes = [p.stat().st_mtime for p in directory.glob("*.md") if p.is_file()]
    return max(mtimes, default=0.0)


def is_superpowers_repo(repo_root: Path) -> bool:
    return (
        (repo_root / "docs" / "superpowers").is_dir()
        or (repo_root / "docs" / "development-milestones.md").is_file()
    )


def is_code_file(rel_path: Path) -> bool:
    if not rel_path.parts:
        return False
    if rel_path.parts[0] in NON_CODE_TOP_DIRS:
        return False
    if rel_path.suffix.lower() in DOC_EXTENSIONS:
        return False
    if rel_path.name in {".gitignore", ".dockerignore", "LICENSE"}:
        return False
    return True


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        allow()

    tool_call = payload.get("toolCall") or {}
    if tool_call.get("name") not in {"edit_file", "write_file"}:
        allow()

    args = tool_call.get("args") or {}
    raw_path = args.get("Path") or ""
    if not raw_path:
        allow()

    target_path = Path(raw_path).resolve()
    cwd = payload.get("cwd") or os.getcwd()
    repo_root_str = run_git(cwd, ["rev-parse", "--show-toplevel"])
    if not repo_root_str:
        allow()

    repo_root = Path(repo_root_str).resolve()
    try:
        rel_path = target_path.relative_to(repo_root)
    except ValueError:
        allow()

    if not is_superpowers_repo(repo_root):
        allow()

    if not is_code_file(rel_path):
        allow()

    specs_dir = repo_root / "docs" / "superpowers" / "specs"
    plans_dir = repo_root / "docs" / "superpowers" / "plans"
    reconcile_dir = repo_root / "docs" / "superpowers" / "reconciliation"

    latest_spec = latest_md_mtime(specs_dir)
    latest_plan = latest_md_mtime(plans_dir)
    latest_reconcile = latest_md_mtime(reconcile_dir)

    if latest_spec == 0.0:
        deny(
            "Blocked by spec-plan-gate: no Spec found under "
            "docs/superpowers/specs/. Follow spec -> plan -> impl: write and "
            "confirm a Spec first, then a Plan, before modifying code."
        )

    if latest_plan == 0.0:
        deny(
            "Blocked by spec-plan-gate: Spec exists, but no Plan found under "
            "docs/superpowers/plans/. Follow spec -> plan -> impl: write an "
            "implementation Plan before modifying code."
        )

    if latest_reconcile > 0.0 and (
        latest_spec <= latest_reconcile or latest_plan <= latest_reconcile
    ):
        deny(
            "Blocked by spec-plan-gate: the previous Spec/Plan has already "
            "been reconciled (docs/superpowers/reconciliation/). Create a new "
            "Spec under docs/superpowers/specs/ and a new Plan under "
            "docs/superpowers/plans/ before starting a new round of code edits."
        )

    allow()


if __name__ == "__main__":
    main()
