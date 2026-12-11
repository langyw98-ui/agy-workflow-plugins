# 全局 Spec -> Plan -> Impl 门禁规范

- 在任何使用 `docs/superpowers/` 的仓库中，所有代码修改（包括新功能、验收批量修复、非平凡重构）**必须**严格按以下顺序推进：
  1. **Spec（`docs/superpowers/specs/<YYYY-MM-DD>-<topic>-design.md`）**：明确范围、行为、接口、边界条件与验收标准，并获得用户确认。
  2. **Plan（`docs/superpowers/plans/<YYYY-MM-DD>-<topic>.md`）**：将已确认的 Spec 拆解为具体、可验证的 TDD 任务，列出文件路径与验证命令。
  3. **Impl**：只有在活跃的 Spec 和 Plan 均已存在后，才允许修改代码、模板、配置或测试。
- 该顺序由独立的 `spec-plan-gate` 插件通过 `PreToolUse` Hook 在 `edit_file` 与 `write_file` 上从程序层面强制执行。
- 当上一轮 Spec/Plan 已完成对账（`docs/superpowers/reconciliation/` 下存在对账记录）后，任何新一轮代码修改必须先新建对应的 Spec 与 Plan 才可放行。
