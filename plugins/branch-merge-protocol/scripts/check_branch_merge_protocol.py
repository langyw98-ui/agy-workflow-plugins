#!/usr/bin/env python3
"""PreToolUse hard gate enforcing branch-merge-protocol invariants.

- On `git merge` into main/master (excluding --abort/--continue/--quit/--ff-only):
  1. Requires a clean working tree.
  2. Requires `--squash` by default (unless `ALLOW_NON_SQUASH_MERGE=1` is prefixed).
  3. If the repository tracks milestones via `docs/baseline/development-milestones.md`
     and the merged branch contains non-doc code/config changes, requires a
     `docs/superpowers/evidence/*-staging.md` acceptance record committed no earlier
     than the latest non-doc commit on that branch (unless `SKIP_STAGING_GATE=1` is
     explicitly prefixed after user approval).
  4. Requires `BRANCH_MERGE_CONFIRMED=1` (reminding the agent to present the full
     pre-merge checklist and get explicit user approval first).
- On `git push` or `git branch -d/-D`:
  - Requires `BRANCH_MERGE_CONFIRMED=1` (forbids autonomous push or branch deletion
    without explicit user confirmation).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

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


def extract_merge_source_ref(cwd: str, cmd: str) -> str | None:
    """Extract the target source branch/ref from a `git merge ...` command string."""
    match = MERGE_CMD_RE.search(cmd)
    if not match:
        return None
    tail = cmd[match.end() :]
    tail = re.split(r"(?:&&|\|\||;|\|)", tail, maxsplit=1)[0]
    try:
        tokens = shlex.split(tail)
    except ValueError:
        tokens = tail.split()

    candidates: list[str] = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if token in {"-m", "-F", "-s", "-X", "-S"}:
            skip_next = True
            continue
        if token.startswith("-"):
            continue
        candidates.append(token)

    for candidate in reversed(candidates):
        if run_git(cwd, ["rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"]):
            return candidate
    return None


def check_staging_evidence_gate(cwd: str, cmd: str) -> None:
    """Block merging code branches into main without up-to-date Staging evidence."""
    if "SKIP_STAGING_GATE=1" in cmd:
        return

    repo_root = run_git(cwd, ["rev-parse", "--show-toplevel"])
    if not repo_root:
        return
    if not (Path(repo_root) / "docs/baseline/development-milestones.md").is_file():
        return

    source_ref = extract_merge_source_ref(cwd, cmd)
    if not source_ref:
        return

    changed_output = run_git(cwd, ["diff", "--name-only", f"HEAD..{source_ref}"])
    if not changed_output:
        return
    changed_files = [line.strip() for line in changed_output.splitlines() if line.strip()]
    non_doc_files = [
        path
        for path in changed_files
        if not path.startswith("docs/") and not path.endswith(".md")
    ]
    if not non_doc_files:
        return

    latest_code_ts_raw = run_git(
        cwd,
        ["log", "-1", "--format=%ct", source_ref, "--", ".", ":!docs/**", ":!*.md"],
    )
    latest_code_ts = int(latest_code_ts_raw) if (latest_code_ts_raw or "").isdigit() else 0

    evidence_output = run_git(
        cwd,
        ["ls-tree", "-r", "--name-only", source_ref, "docs/superpowers/evidence"],
    )
    staging_files = [
        line.strip()
        for line in (evidence_output or "").splitlines()
        if line.strip().endswith("-staging.md")
    ]
    latest_staging_ts = 0
    for path in staging_files:
        ts_raw = run_git(cwd, ["log", "-1", "--format=%ct", source_ref, "--", path])
        if ts_raw and ts_raw.isdigit():
            latest_staging_ts = max(latest_staging_ts, int(ts_raw))

    if not staging_files or latest_staging_ts < latest_code_ts:
        deny(
            "Blocked by branch-merge-protocol: 该仓库启用了里程碑 Staging 验收门禁 "
            "（检测到 docs/baseline/development-milestones.md），但待合并分支 "
            f"`{source_ref}` 缺少不早于最新代码提交的 "
            "`docs/superpowers/evidence/*-staging.md` 公网 Staging 验收记录。"
            "请先完成 ECS Staging 部署与公网验收并落盘记录后再合并"
            "（若为免部署专项且获用户明确同意，可前缀 SKIP_STAGING_GATE=1）。"
        )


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

            check_staging_evidence_gate(cwd, cmd)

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
