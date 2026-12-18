# post-deploy-acceptance

通用「部署后拟人使用测试与资产沉淀闭环」全局 AGY 插件。

## 核心定位与生命周期位置

本插件严格位于**「系统部署完成之后、人工实机验收之前」**，与现有全局工作流插件共同构成 7 步闭环：

1. **Spec 设计**（`brainstorming` + `framework-idiom-review` 第一阶段）
2. **Plan 与编码**（`spec-plan-gate` + `writing-plans` + `subagent-model-policy` + TDD 单元测试；**所有端到端用例、测试数据与 AI 探索任务书均须在此阶段同步创建或更新**）
3. **最终代码审查**（`framework-idiom-review` 第二阶段，落盘 `*-idiom-review.md`）→ 部署到本地 Docker / Staging
4. **★ 部署后自动化拟人使用测试（`post-deploy-acceptance`，严格先于人工测试）**
   - 阶段 A（确定性浏览器剧本，硬校验）+ 阶段 B（AI 多视口采图与视觉体验巡检，软建议）→ 合并生成 `report.md` 交人类拍板；
   - 若发现阻断或需修复问题 → 记入验收反馈清单并回到第 1–3 步修复、沉淀测试资产、重部署后重跑本步；通过后才进入第 5 步。
5. **人工实机验收与批量收口（`human-acceptance-triage`）**
   - 基于第 4 步已通过的基线，人工只需聚焦细节体验与复杂业务判断；
   - 若人工验收存在任意「本轮修复」条目 → 回到第 1–3 步修复代码并沉淀测试资产 → 重部署（仅调整测试资产时无需重部署）→ **必须循环回到第 4 步重跑部署后测试 → 再回到第 5 步人工复验**，直到所有问题全部解决且自动化与人工验收均通过。
6. **收尾对账（`spec-reconciliation`）** → 触发本插件 `PreToolUse` Hook 校验测试资产沉淀
7. **分支合并回主干（`branch-merge-protocol`）** → Hook 再次兜底校验资产沉淀后合并

## 通用项目契约（`e2e/manifest.json`）

任何 Web 项目只需在仓库根目录放置 `e2e/manifest.json`（或 `.post-deploy-acceptance.json`），即可自动被本插件识别并启用：

| 字段 | 说明 |
| --- | --- |
| `schema_version` | 契约版本号（当前为 `1`） |
| `project_name` | 项目名称 |
| `runner_command` | 阶段 A 固定剧本运行命令 |
| `explore_command` | 阶段 B AI 探索采图命令 |
| `report_merge_command` | 合并阶段 A 与阶段 B 结果生成 `report.md` 的命令 |
| `asset_audit_command` | 资产沉淀校验命令（Hook 调用时会自动追加 `--json`；未配置时使用插件内置纯标准库兜底校验器） |
| `runs_dir` | 运行报告与附件输出目录（如 `e2e/runs`） |
| `checklists_dir` | AI 探索任务书目录（如 `e2e/checklists`） |
| `feedback_glob` | 验收反馈清单匹配路径（默认 `docs/superpowers/evidence/*-acceptance-feedback.md`） |
| `baseline_exempt_feedback_files` | 历史已归档豁免清单列表（不追溯旧账） |
| `allowed_asset_types` | 允许的沉淀类型（`e2e_case` / `test_data` / `ai_checklist` / `unit_only` / `exempt`） |

## `PreToolUse` 资产沉淀门禁（Hook 行为）

- **触发时机**：
  - `edit_file` / `write_file` 写入 `docs/superpowers/reconciliation/*.md` 时；
  - `run_command` 执行 `git merge`（不含 `--ff-only` / `--abort` / `--continue`）、`gh pr create` 或 `git push`（不含 `--delete`）时。
- **零误伤原则**：若当前仓库根目录不存在 `e2e/manifest.json` 与 `.post-deploy-acceptance.json`，Hook 立即放行（`{"decision": "allow"}`），不影响任何其他项目。
- **校验规则**：在 5 秒超时限制内（纯 Python 标准库），优先执行契约声明的 `asset_audit_command --json`（超时 3 秒），未配置时运行内置标准库校验器；凡非豁免反馈清单中状态含 `本轮修复`、`已修复`、`已验证通过` 的条目，必须声明合法的 `沉淀类型` 与真实存在的 `资产引用`（或不少于 6 字符的 `exempt` 豁免理由），否则阻断并输出清晰中文整改指引。
- **紧急跳过**：若用户明确要求跳过命令行门禁，可在命令前加 `SKIP_ACCEPTANCE_ASSET_AUDIT=1`。
