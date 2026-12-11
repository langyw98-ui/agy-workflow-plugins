# AGY Workflow Plugins

Backup and version-controlled source of custom Antigravity (AGY) global workflow plugins.

## Included Plugins

| Plugin | Components | Purpose |
| --- | --- | --- |
| `subagent-model-policy` | Rule + Skill (`superpowers-swarm-bridge`) | Route all sub-agent delegation via `swarm` pinned to `gemini-4-hydrogen-high` with fresh context and single upfront confirmation. |
| `spec-plan-gate` | Rule + `PreToolUse` Hook | Programmatically block `edit_file`/`write_file` on code files unless an active Spec (`docs/superpowers/specs/`) and Plan (`docs/superpowers/plans/`) exist. |
| `spec-reconciliation` | Rule + Skill + `PreToolUse` Hook | Compare implementation against PRD/TDD/Spec/Milestones, report ALL differences for explicit user approval before editing docs, and gate `git merge`/`gh pr create`/`git push`. |
| `human-acceptance-triage` | Rule + Skill | Continuously log live manual acceptance feedback into `docs/superpowers/evidence/` without piecemeal code churn, then batch-triage and resolve after acceptance finishes. |

## Restore / Install

Copy (or symlink) each plugin into `~/.gemini/config/plugins/`:

```bash
cp -a plugins/* ~/.gemini/config/plugins/
```
