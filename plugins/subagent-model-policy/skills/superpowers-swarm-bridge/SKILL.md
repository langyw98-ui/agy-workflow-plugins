---
name: superpowers-swarm-bridge
description: >-
  Bridge skill that routes all sub-agent delegation (including
  superpowers:subagent-driven-development, superpowers:dispatching-parallel-agents,
  superpowers:requesting-code-review, and direct delegation) through AGY's swarm
  tool so every worker is explicitly pinned to gemini-4-hydrogen-high while the
  primary orchestrator stays on its current session model. MUST be read before
  spawning any sub-agent.
---

# Superpowers-to-Swarm Bridge (Hydrogen High)

This skill explicitly authorizes and instructs the coordinator to use the `swarm`
tool (`models`, `title`, `add`, `status`, `kill`) whenever delegating work to
sub-agents — replacing `invoke_subagent` so that every worker is pinned to
`model: "gemini-4-hydrogen-high"` (`Gemini 4 Hydrogen (High)`).

## Mandatory Pre-Flight (Once Per Orchestration Run)

1. **Verify model availability**: Call `swarm(action="models", all=true)` and
   confirm `"gemini-4-hydrogen-high"` is present in the returned `models` list.
   If it is missing or unavailable, STOP — do not spawn any agent; report the
   limitation to the user or continue in the primary orchestrator if appropriate.
2. **State scope & get single confirmation**: Before the first `swarm(action="add", ...)`,
   tell the user:
   - Every sub-agent in this run will use `gemini-4-hydrogen-high`
     (`Gemini 4 Hydrogen (High)`) via `swarm` with fresh context (no `fork`).
   - The full run scope (for a plan-driven run: all planned implementers, spec
     reviewers, code-quality reviewers, fix agents, scoped re-reviewers, and the
     final reviewer for the named plan).
   Wait for explicit user confirmation once. Do not re-ask for later tasks or
   review/fix rounds inside the confirmed scope.
3. **Optional title**: Set a concise swarm title once via
   `swarm(action="title", title="<short run title>")`.

## Spawning Workers (Mapping Superpowers Roles to `swarm`)

Use `swarm(action="add", ...)` with these exact rules:

- **`model`**: Always `"gemini-4-hydrogen-high"` (never omit; never inherit).
- **`fork`**: Always omit (fresh context, equivalent to `fork_turns: "none"`).
- **`name`**: Lowercase, `a-z0-9-_`, max 24 chars, descriptive of task and role:
  - Implementer: `t<n>-impl` (e.g., `t5-impl`)
  - Spec compliance reviewer: `t<n>-spec-rev`
  - Code quality reviewer: `t<n>-qual-rev`
  - Fixer: `t<n>-fix`
  - Parallel independent workers: `<topic>-1`, `<topic>-2`, ...
  - Final reviewer: `final-rev`
- **`workspace`**:
  - `"inherit"`: Default for sequential SDD implementers working in the
    coordinator's current branch/worktree, and for all read-only reviewers,
    researchers, and verifiers.
  - `"share"` (or `"branch"`): Required when spawning 2+ parallel workers that
    edit or build files simultaneously so they do not overwrite each other.
    Integrate/merge their changes before calling `kill`.
- **`brief`**: Because each worker starts fresh with no conversation history,
  the `brief` MUST be self-contained:
  1. Exact task/review objective and relevant file paths, commit hashes, or spec/plan sections.
  2. Concrete definition of done and verification commands to run.
  3. Explicit constraint: *"Do NOT spawn descendant agents (`swarm` add or `invoke_subagent`). Report back to `@coordinator` when done or blocked."*

## Post-Spawn Reporting & Auditability

Immediately after each `swarm(action="add", ...)` call, report:
- Worker `name` (agent ID)
- Assigned task
- Requested `model` (`gemini-4-hydrogen-high`)

The visible `swarm` tool-call arguments are the auditable source of truth.

## Worker Lifecycle & Cleanup

- Wait reactively for worker replies on the board (do not poll in a loop).
- For follow-up fixes with an existing waiting worker in the same task, you may
  reuse it by messaging it, or spawn a fresh scoped worker within the confirmed
  run scope.
- Once a worker's task is complete (and any `share`/`branch` edits are landed
  into the coordinator's working copy), retire it permanently with
  `swarm(action="kill", name="<worker-name>")` so finished workers do not linger
  on the board.
