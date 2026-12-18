"""Translate Codex hook events into the shared workflow policy inputs."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parents[1]
POLICIES = {
    "spec-plan": "check_spec_plan_gate.py",
    "framework": "check_framework_idiom_review.py",
    "acceptance": "check_acceptance_assets.py",
    "reconciliation": "check_reconciliation.py",
    "merge": "check_branch_merge_protocol.py",
}
CLOSEOUT = ("framework", "acceptance", "reconciliation", "merge")
FLAGS = {
    "ALLOW_NON_SQUASH_MERGE=1",
    "BRANCH_MERGE_CONFIRMED=1",
    "SKIP_ACCEPTANCE_ASSET_AUDIT=1",
    "SKIP_FRAMEWORK_IDIOM_REVIEW=1",
    "SKIP_SPEC_RECONCILIATION=1",
}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*=")
PATCH_PATH = re.compile(r"^\*\*\* (?:(?:Add|Delete|Update) File|Move to): (.+)$")
SEPARATORS = frozenset(";&|()\n")


def deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def check_policy(policy: str, cwd: Path, tool: str, args: dict) -> str | None:
    script_args = [sys.executable, "-I", str(ROOT / "policies" / POLICIES[policy])]
    if policy == "acceptance":
        script_args.append("--builtin-only")
    env = os.environ.copy()
    env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false")
    env.update(GIT_CONFIG_KEY_1="core.hooksPath", GIT_CONFIG_VALUE_1=os.devnull, GIT_OPTIONAL_LOCKS="0")
    result = subprocess.run(
        script_args,
        input=json.dumps({"cwd": str(cwd), "toolCall": {"name": tool, "args": args}}),
        capture_output=True,
        text=True,
        env=env,
        timeout=7,
        check=True,
    )
    response = json.loads(result.stdout)
    if response["decision"] == "deny":
        return response["reason"]
    if response["decision"] != "allow":
        raise ValueError(f"校验脚本返回了未知结果：{policy}")
    return None


def shell_segments(command: str) -> Iterator[list[str]]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    segment: list[str] = []
    for token in lexer:
        if token and set(token) <= SEPARATORS:
            if segment:
                yield segment
                segment = []
        else:
            segment.append(token)
    if segment:
        yield segment


def shell_closeouts(command: str, cwd: Path) -> Iterator[tuple[Path, str]]:
    for words in shell_segments(command):
        flags: list[str] = []
        while words and (words[0] in {"env", "command", "rtk"} or ASSIGNMENT.match(words[0])):
            flag = words.pop(0)
            if flag in FLAGS:
                flags.append(flag)
        if words[:1] == ["cd"] and len(words) == 2:
            target = (cwd / words[1]).resolve()
            if target.is_dir():
                cwd = target
            continue
        if not words:
            continue

        program = Path(words[0]).name
        args = words[1:]
        target = cwd
        if program == "git":
            while len(args) >= 2 and args[0] in {"-C", "-c"}:
                option, value, *args = args
                if option == "-C":
                    target = (target / value).resolve()
            if not args or args[0] not in {"merge", "push", "branch"}:
                continue
            if args[0] == "branch":
                delete_flags = {"-d", "-D", "--delete"}
                if not delete_flags.intersection(args[1:]):
                    continue
                delete = next(value for value in args[1:] if value in delete_flags)
                args = ["branch", delete, *(value for value in args[1:] if value != delete)]
        elif program != "gh" or args[:2] != ["pr", "create"]:
            continue

        # The shared gates receive a single canonical command per repository.
        args = [arg for arg in args if not any(flag in arg for flag in FLAGS)]
        yield target, shlex.join([program, *args, *flags])


def check_tool(event: dict) -> str | None:
    tool = event["tool_name"]
    args = event["tool_input"]
    if tool.rsplit(".", 1)[-1].rsplit("::", 1)[-1] in {"spawn_agent", "Agent"}:
        fork = args.get("fork_turns")
        allowed_fork = fork == "none" or (type(fork) is int and fork > 0)
        if (
            args.get("model") != "gpt-6-luna"
            or args.get("reasoning_effort") != "max"
            or not allowed_fork
            or "fork_context" in args
        ):
            return '子代理须显式指定 gpt-6-luna、max 及 fork_turns。使用 "none" 或正整数，并先遵守本轮授权规则。'
        return None

    if tool not in {"Bash", "apply_patch"}:
        return None

    cwd = Path(args.get("workdir") or event["cwd"])
    if not cwd.is_absolute():
        cwd = Path(event["cwd"]) / cwd
    command = args["command"]
    if not isinstance(command, str):
        raise ValueError(f"{tool} 的 command 必须是字符串")

    if tool == "Bash":
        if not re.search(r"\b(?:git|gh)\b", command):
            return None
        for directory, git_command in shell_closeouts(command, cwd):
            for policy in CLOSEOUT:
                reason = check_policy(policy, directory, "run_command", {"CommandLine": git_command})
                if reason:
                    return reason
        return None

    paths = dict.fromkeys(
        (cwd / match.group(1)).resolve()
        for line in command.splitlines()
        if (match := PATCH_PATH.fullmatch(line))
    )
    if not paths:
        return "无法识别 apply_patch 的修改路径，请检查补丁格式。"
    for path in paths:
        for policy in ("framework", "acceptance", "spec-plan"):
            reason = check_policy(policy, cwd, "write_file", {"Path": str(path)})
            if reason:
                return reason
    return None


def main() -> None:
    event = json.load(sys.stdin)
    event_name = event.get("hook_event_name")
    if event_name in {"SessionStart", "SubagentStart"}:
        instructions = (ROOT / "workflow.md").read_text(encoding="utf-8")
        result = {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": instructions}}
    else:
        try:
            reason = check_tool(event)
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            reason = f"工作流门禁未能完成检查：{exc}"
        result = deny(reason) if reason else {}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
