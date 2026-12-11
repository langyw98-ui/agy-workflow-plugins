---
name: spec-reconciliation
description: >-
  Structured post-implementation reconciliation comparing actual code against
  PRD, TDD, Spec, and Milestone documents. Surfaces gaps, scope additions
  (backfill candidates), and requirement contradictions, presents the COMPLETE
  list of differences to the user, and waits for explicit user approval before
  updating any documentation. MUST be run after completing a spec/plan and
  before finishing a branch, merging, or creating a PR.
---

# Spec / PRD / TDD Reconciliation Workflow

Use this skill after completing the implementation and code review of a spec or
milestone plan — before merging, creating a PR, pushing final release commits,
or marking a milestone complete.

## Step 1: Discover Baseline Documents & Implementation Scope

1. Locate all baseline documents present in the repository:
   - Product requirements (e.g. `docs/original_doc/PRD*.md`, `PRD.md`)
   - Technical design (e.g. `docs/original_doc/TDD*.md`, `TDD.md`)
   - Milestones / roadmap (e.g. `docs/development-milestones.md`)
   - Active spec & plan (e.g. `docs/superpowers/specs/*.md`, `docs/superpowers/plans/*.md`)
2. Inspect the actual implementation on the current branch (`git log`, `git diff`,
   and the key models, views, routes, templates, scripts, configs, and tests).
   - If delegating deep read-only comparison to a sub-agent, follow the active
     Global Sub-Agent Model Policy.

## Step 2: Produce the Complete Four-Category Diff Report

Compare the actual implementation against every relevant baseline document and
list **ALL** findings — do not omit minor deviations or hide details behind
vague summaries:

1. **已满足（Aligned）**
   - Baseline requirements satisfied by the current implementation, citing the
     concrete files/symbols.
2. **未满足 / 偏差（Gaps & Deviations）** — MUST be split into two sub-lists:
   - **本阶段遗漏 / 偏差（In-Scope Gaps）**: Required by the current spec or
     milestone, yet missing or different in code. Clearly flag whether code
     should be fixed now or explicitly deferred.
   - **后续阶段规划（Deferred by Milestone）**: Present in the global PRD/TDD
     but explicitly assigned to future milestones (listed transparently so they
     are not confused with in-scope bugs).
3. **超出范围 / 工程增强（Scope Additions & Backfill Candidates）**
   - Concrete behaviors, constraints, security controls, operational safeguards,
     or architectural adaptations implemented beyond what PRD/TDD/Spec currently
     describe (candidates to backfill into the docs).
4. **需求矛盾 / 冲突（Contradictions & Conflicts）**
   - Any contradiction discovered during implementation (e.g. PRD vs TDD
     conflict, Spec vs PRD mismatch, or requirement vs upstream framework /
     security constraint).
   - For EVERY contradiction, provide:
     - Exact conflicting clauses (file + section)
     - Concrete technical/product evidence from implementation
     - 2–3 actionable resolution options with a clear recommendation

## Step 3: Mandatory User Approval Gate (DO NOT EDIT YET)

Present to the user:
1. The **complete** four-category difference list from Step 2.
2. The exact proposed document edits (target files, sections, version bump, and
   what will be added/changed in each file).

**STOP AND WAIT for explicit user confirmation.**
- Do NOT edit PRD, TDD, Spec, or Milestone files before the user confirms.
- If contradictions or in-scope gaps exist, wait for the user's decision on each
  item before applying changes.

## Step 4: Apply Approved Updates & Write Reconciliation Marker

Only after explicit user approval:
1. Apply the approved backfills / resolutions to the target documents, updating
   version numbers, revision dates, and revision history entries consistently.
2. Write a concise reconciliation record at
   `docs/superpowers/reconciliation/<YYYY-MM-DD>-<short-slug>.md` containing:
   - Reconciled branch and code commit SHA
   - Compared baseline documents
   - Summary of all 4 categories and the user's explicit decisions
   - List of updated documents (or note that the user chose no doc edits)
   This record serves as the auditable marker checked by the `PreToolUse`
   reconciliation gate hook.
3. Commit the approved documentation updates cleanly (if appropriate for the
   user's workflow).
