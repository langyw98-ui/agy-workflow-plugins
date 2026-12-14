#!/usr/bin/env python3
"""PreToolUse hard gate enforcing subagent-model-policy.

- Blocks `invoke_subagent` and `run_workflow` (must delegate via `swarm`).
- For `swarm(action="add")`:
  - Requires `model == "gemini-4-hydrogen-high"`.
  - Forbids passing `fork` (must start with fresh context).
- For `swarm(action="model")` targeting a worker (not coordinator):
  - Requires `model == "gemini-4-hydrogen-high"`.
"""

from __future__ import annotations

import json
import sys

REQUIRED_MODEL = "gemini-4-hydrogen-high"


def allow() -> None:
    print(json.dumps({"decision": "allow"}))
    sys.exit(0)


def deny(reason: str) -> None:
    print(json.dumps({"decision": "deny", "reason": reason}))
    sys.exit(0)


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        allow()

    tool_call = payload.get("toolCall") or {}
    tool_name = tool_call.get("name")
    args = tool_call.get("args") or {}

    if tool_name in {"invoke_subagent", "run_workflow"}:
        deny(
            f"Blocked by subagent-model-policy: `{tool_name}` cannot explicitly "
            f"lock `{REQUIRED_MODEL}`. Load `superpowers-swarm-bridge` and "
            f'delegate via `swarm(action="add", model="{REQUIRED_MODEL}", ...)` '
            "with no `fork` parameter."
        )

    if tool_name == "swarm":
        action = args.get("action")
        if action == "add":
            model = args.get("model")
            if model != REQUIRED_MODEL:
                deny(
                    "Blocked by subagent-model-policy: `swarm(action=\"add\")` "
                    f'must explicitly specify `model="{REQUIRED_MODEL}"` '
                    f"(got {model!r})."
                )
            fork = args.get("fork")
            if fork:
                deny(
                    "Blocked by subagent-model-policy: `swarm(action=\"add\")` "
                    f"must omit `fork` to start with a fresh context (got {fork!r})."
                )
        elif action == "model":
            target_name = args.get("name")
            if target_name and target_name != "coordinator":
                model = args.get("model")
                if model != REQUIRED_MODEL:
                    deny(
                        "Blocked by subagent-model-policy: switching worker "
                        f"`{target_name}` must keep `model=\"{REQUIRED_MODEL}\"` "
                        f"(got {model!r})."
                    )

    allow()


if __name__ == "__main__":
    main()
