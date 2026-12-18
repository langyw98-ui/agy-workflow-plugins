# 自定义 AGY 全局插件仓库与维护规范

- 本机所有自建 AGY 全局工作流插件的源码与 Git 备份仓库位于：
  - **Git 仓库路径**：`/home/kgcda/data/projects/Agent/agy-workflow-plugins/`（主干分支 `main`）
  - **AGY 运行时加载路径**：`~/.gemini/config/plugins/`
- 当前由该仓库统一管理的自定义插件：
  - `subagent-model-policy`（子 Agent 模型锁定 `gemini-4-hydrogen-high` via `swarm` 与 `PreToolUse` 硬门禁）
  - `spec-plan-gate`（`Spec -> Plan -> Impl` `PreToolUse` 代码修改门禁）
  - `human-acceptance-triage`（人类手工验收“先记录、后批量收口”流程）
  - `spec-reconciliation`（完成后四象限对账、用户确认回补与收尾 `PreToolUse` 门禁）
  - `branch-merge-protocol`（合并回 `main` 前文件审计、待执行操作清单确认、Squash 合并、中文结构化 Commit 与 `PreToolUse` 硬门禁）
  - `framework-idiom-review`（Spec 确认前与全部编码完成后两阶段增量框架/插件惯用法审查与 `PreToolUse` 硬门禁）
  - `post-deploy-acceptance`（部署后、人工验收前的自动化与 AI 拟人使用测试工作流及测试资产沉淀 `PreToolUse` 硬门禁）
  - `agy-workflow-plugins-registry`（本登记规范本身）
- **新增、修改或删除任何自建全局插件时，必须遵循以下标准步骤**：
  1. **绝不修改第三方插件本体**（如 `~/.gemini/config/plugins/superpowers/`、`rtk/` 等），所有扩展以独立自定义插件形式实现。
  2. 在 `/home/kgcda/data/projects/Agent/agy-workflow-plugins/plugins/<plugin-name>/` 中新增或修改插件文件；所有 `README.md`、`plugin.json` 描述、`rules/AGENTS.md` 与 `skills/*/SKILL.md` 均使用中文编写（`name` 字段保持小写连字符英文）。
  3. 同步更新仓库根目录 `README.md` 以及本登记规则中的插件清单，并用 `python3 -m json.tool` 校验所有 `plugin.json` 与 `hooks.json`。
  4. 将变更同步到 AGY 运行时目录：`cp -a /home/kgcda/data/projects/Agent/agy-workflow-plugins/plugins/<plugin-name> ~/.gemini/config/plugins/`（若修改了本登记插件也需同步）。
  5. 在 `/home/kgcda/data/projects/Agent/agy-workflow-plugins/` 中使用中文提交说明提交 Git 记录，确保源码仓库与 `~/.gemini/config/plugins/` 保持一致。
