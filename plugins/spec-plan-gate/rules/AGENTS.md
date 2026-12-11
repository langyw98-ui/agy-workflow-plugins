# Global Spec -> Plan -> Impl Gate Policy

- In any repository using `docs/superpowers/`, every code modification (including new features, acceptance batch fixes, and non-trivial refactors) MUST strictly follow the sequence:
  1. **Spec (`docs/superpowers/specs/<YYYY-MM-DD>-<topic>-design.md`)**: Define scope, behavior, interfaces, edge cases, and acceptance criteria, and obtain user confirmation.
  2. **Plan (`docs/superpowers/plans/<YYYY-MM-DD>-<topic>.md`)**: Break the confirmed Spec into concrete TDD tasks with file paths and verification commands.
  3. **Impl**: Only modify code, templates, configs, or tests AFTER both the active Spec and active Plan exist.
- This sequence is programmatically enforced by the standalone `spec-plan-gate` `PreToolUse` hook on `edit_file` and `write_file`.
- After a previous spec/plan has been reconciled (a record exists under `docs/superpowers/reconciliation/`), any subsequent round of code edits MUST create a new Spec and a new Plan before editing code again.
