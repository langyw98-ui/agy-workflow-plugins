#!/usr/bin/env python3
"""PreToolUse hard gate enforcing branch-merge-protocol invariants.

- On `git merge` into main/master (excluding --abort/--continue/--quit/--ff-only):
  1. Requires a clean working tree.
  2. Requires `--squash` by default (unless `ALLOW_NON_SQUASH_MERGE=1` is prefixed).
  3. Requires `BRANCH_MERGE_CONFIRMED=1` (reminding the agent to present the full
     pre-merge checklist and get explicit user approval first).
- On `git push` or `git branch -d/-D`:
  - Requires `BRANCH_MERGE_CONFIRMED=1` (forbids autonomous push or branch deletion
    without explicit user confirmation).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

MAIN_BRANCHES = {"main", "master"}

MERGE_CMD_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:[A-Z0-9_]+=\S+\s+)*git(?:\s+-C\s+\S+)?\s+merge\b(?!.*(?:--ff-only|--abort|--continue|--quit))"
)
PUSH_CMD_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:[A-Z0-9_]+=\S+\s+)*git(?:\s+-C\s+\S+)?\s+push\b"
)
BRANCH_DELETE_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:[A-Z0-9_]+=\S+\s+)*git(?:\s+-C\s+\S+)?\s+branch\s+(?:-[dD]|--delete)\b"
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
    if not cmd:
        allow()

    cwd = payload.get("cwd") or os.getcwd()
    confirmed = "BRANCH_MERGE_CONFIRMED=1" in cmd

    if MERGE_CMD_RE.search(cmd):
        branch = run_git(cwd, ["rev-parse", "--abbrev-ref", "HEAD"])
        if branch in MAIN_BRANCHES:
            status = run_git(cwd, ["status", "--porcelain"])
            if status:
                deny(
                    "Blocked by branch-merge-protocol: working tree is not clean "
                    f"on `{branch}`. Commit or clean pending changes before merging."
                )

            has_squash = "--squash" in cmd
            allow_non_squash = "ALLOW_NON_SQUASH_MERGE=1" in cmd
            if not has_squash and not allow_non_squash:
                deny(
                    "Blocked by branch-merge-protocol: merging into "
                    f"`{branch}` must use `git merge --squash` by default. "
                    "(If the user explicitly requested preserving full commit "
                    "history, prefix with ALLOW_NON_SQUASH_MERGE=1.)"
                )

            if not confirmed:
                deny(
                    "Blocked by branch-merge-protocol: merging into "
                    f"`{branch}` requires presenting the complete operation "
                    "checklist (file audit, cleanup plan, merge mode, structured "
                    "Chinese commit message) and waiting for explicit user "
                    "confirmation first. Once confirmed, prefix the command with "
                    "BRANCH_MERGE_CONFIRMED=1."
                )

    if PUSH_CMD_RE.search(cmd) and not confirmed:
        deny(
            "Blocked by branch-merge-protocol: `git push` is forbidden without "
            "explicit user approval. Ask the user first; once explicitly "
            "approved, prefix the command with BRANCH_MERGE_CONFIRMED=1."
        )

    if BRANCH_DELETE_RE.search(cmd) and not confirmed:
        deny(
            "Blocked by branch-merge-protocol: deleting a Git branch "
            "(`git branch -d/-D`) is forbidden without explicit user approval. "
            "Ask the user first; once explicitly approved, prefix the command "
            "with BRANCH_MERGE_CONFIRMED=1."
        )

    allow()


if __name__ == "__main__":
    main()
