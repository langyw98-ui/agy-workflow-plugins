# 全局 Spec / PRD / TDD 对账与回补规范

- 每当一个 Spec 或实施计划完成全部任务与最终代码审查后——在调用 `superpowers:finishing-a-development-branch`、合并功能分支、创建 PR、推送发布提交或将里程碑更新为 `待验收` / `已通过` **之前**——必须检查仓库是否存在基线需求、技术设计、里程碑或 Spec 文档（如 `docs/original_doc/PRD*.md`、`docs/original_doc/TDD*.md`、`docs/development-milestones.md`、`docs/superpowers/specs/*.md`）。
- 只要存在上述文档，就**必须**加载并执行 `spec-reconciliation` 技能。
- **修改文档前强制用户确认**：完成对比后，必须向用户**完整列出全部差异**（已满足项、本阶段遗漏/偏差、按里程碑规划在后续阶段的项、超出范围/工程增强项、以及需求矛盾/冲突），并**等待用户明确同意后**才允许修改任何 PRD、TDD、Spec 或里程碑文档。
- 严禁静默修改产品需求或擅自裁决需求矛盾；发现矛盾时必须给出具体证据与可选方案，交由用户拍板。
