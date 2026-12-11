---
name: human-acceptance-triage
description: >-
  Structured workflow for human manual acceptance testing: continuously capture
  bugs, UX friction, and improvement ideas into a milestone acceptance feedback
  log during live testing without piecemeal code churn, then run a single batch
  triage and resolution pass once testing finishes.
---

# Human Acceptance Feedback & Batch-Triage Workflow

Use this skill whenever the user is manually testing a deployed milestone (local
or Staging) and iteratively discussing observed behavior, bugs, or UX polish.

## Phase 1: Initialize the Milestone Feedback Log

When the first issue or observation is raised during a milestone's acceptance:
1. Create (or reuse) the milestone feedback log at:
   `docs/superpowers/evidence/<YYYY-MM-DD>-<milestone>-acceptance-feedback.md`
2. Record metadata: milestone name, environment & URL, tested git commit SHA,
   date, and status (`持续收集中`).

## Phase 2: Continuous Capture During Testing (No Piecemeal Churn)

For every question or issue raised during active acceptance:
1. **Diagnose & answer clearly first**: Explain whether the observed behavior is
   intended, a bug, a spec gap, or a UX improvement opportunity.
2. **Classify severity**:
   - **阻断 Bug（Blocker）**: Prevents continuing acceptance testing — ask if the
     user wants an immediate hotfix before continuing.
   - **功能偏差（Functional Bug）**: Real bug, non-blocking — log for batch fix.
   - **体验优化（UX / Polish）**: Friction or clarity improvement — log with
     concrete options.
   - **后续里程碑建议（Future Enhancement）**: Out-of-scope idea — log as
     deferral candidate.
3. **Append to the feedback log**: Assign a stable ID (e.g. `M1-FB-01`,
   `M1-FB-02`), update both the summary table and the detail section (symptom,
   options, current status `待汇总处理`), and confirm to the user that it has
   been logged — leaving code untouched until batch triage unless explicitly
   instructed otherwise.

## Phase 3: End-of-Acceptance Batch Triage & Resolution

When the user says testing is complete (or asks to review/resolve the list):
1. Present the **complete** accumulated list grouped by severity/category with
   recommended actions for each item (`本轮修复` / `转入下一里程碑` / `暂不处理`).
2. Wait for the user's explicit one-shot decisions on every item.
3. Execute all approved `本轮修复` items together in a clean batch (following
   TDD, code review, and the active sub-agent model policy), re-run full
   verification, and redeploy for final re-check.
4. Update item statuses in the feedback log (`已修复` + commit SHA / `已转 M<n>` /
   `暂不处理`), and if any decisions change product/design baselines, run
   `spec-reconciliation` before closing the milestone.
