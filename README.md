# AGY 工作流插件集

本仓库用于备份并版本化管理自定义的 Antigravity（AGY）全局工作流插件。

## 包含插件

| 插件名 | 组件 | 核心用途 |
| --- | --- | --- |
| `agy-workflow-plugins-registry` | 规则 | 全局登记本仓库路径及新增/更新自定义插件的标准同步与 Git 提交流程，确保新会话始终知晓如何维护自定义插件。 |
| `subagent-model-policy` | 规则 + 技能（`superpowers-swarm-bridge`） + `PreToolUse` Hook | 强制所有子 Agent 委派通过 `swarm` 显式锁定 `gemini-4-hydrogen-high`（全新上下文、单次启动前确认、禁止未授权子孙嵌套、以可见工具实参为准），并通过 Hook 硬拦截 `invoke_subagent`/`run_workflow`、非指定模型及 `fork` 参数。 |
| `spec-plan-gate` | 规则 + `PreToolUse` Hook | 在使用 `docs/superpowers/` 的仓库中拦截代码文件的 `edit_file`/`write_file`，从程序层面强制要求先有活跃的 Spec 与 Plan 才能修改代码。 |
| `human-acceptance-triage` | 规则 + 技能 | 人类手工验收期间坚持“先记录、不零碎改代码”，将问题持续追加到里程碑验收反馈清单，验收结束后一次性汇总拍板并按 `Spec → Plan → Impl` 批量处理。 |
| `spec-reconciliation` | 规则 + 技能 + `PreToolUse` Hook + AST 抽取脚本 | 合并前执行增量与结构性事实全量核对，内置零依赖 Django/Wagtail 静态代码事实 AST 抽取器（`extract_django_facts.py`）自动提取目录树、模型字段/约束、URL 路由、权限矩阵与角色常量，对照 PRD / TDD / Spec / 里程碑产出四象限差异清单（含 Spec 确认的架构妥协与演进 Trigger 回补候选），冲突逐项拍板并**经用户明确同意后再修改文档**，改后强制执行二次交叉复检；在 `git merge` / `gh pr create` / `git push` 前做防漏门禁拦截。 |
| `branch-merge-protocol` | 规则 + 技能 + `PreToolUse` Hook | 分支合并回 `main` 前执行变更文件审计、呈报完整待执行操作清单等待用户确认、清理已完成过程 Spec/Plan、默认采用 Squash 合并并编写分模块结构化中文 Commit Message；并通过 Hook 硬拦截非 `--squash` 合并、脏工作区合并、未落盘 Staging 验收凭证（含 `docs/baseline/development-milestones.md` 且存在非文档改动时，除非显式加 `SKIP_STAGING_GATE=1`）以及未经确认的 `git merge`/`git push`/`git branch -d`。 |
| `framework-idiom-review` | 规则 + 技能 + `PreToolUse` Hook + AST 扫描脚本 | 两阶段增量框架/插件惯用法审查与硬门禁：Spec 进 Plan 前校验 Spec 含惯用法偏离检查章节（超出初始设计时附带条件触发的「架构假设与绿地对照」与三档决策），编码全部完成后内置零依赖 Python AST 增量与全仓预扫描器（`ast_idiom_scan.py`）先行排查 ORM/N+1/草稿隔离/死代码等规则信号并复核架构坏味道，校验已落盘 `*-idiom-review.md` 增量全面复核记录（默认不做全项目扫描）。 |
| `post-deploy-acceptance` | 规则 + 技能 + `PreToolUse` Hook | 通用部署后拟人使用测试与资产沉淀闭环工作流：位于部署之后、人工实机验收之前，编排阶段 A 确定性浏览器剧本与阶段 B AI 多视口视觉巡检并生成统一 `report.md`（绝不自动改代码，生产环境只读 Fail-Closed），并通过 AST 空壳测试门禁校验（`check_acceptance_assets.py`，同步支持 `--audit-all-tests` 全仓测试质量审计）在 Hook 中强制将已修复问题沉淀为真实可复用测试资产。 |
| `repo-health-audit` | 规则 + 技能 + 编排脚本 | 按需主动触发的可扩展全仓健康体检插件（严禁日常自动触发，绝不做 `PreToolUse` 硬拦截，全程只读不改业务代码）：通过 `repo_health_audit.py` 编排 L1 原生工具、L2 同级 AST 扫描与结构事实抽取、L3 仓库卫生/硬编码密钥扫描与 Git 修改热点 Top 10 统计（`git-hotspots`）、L4 基线文档断链与清单核查，支持 `.repo-health-audit.json` 扩展契约，并由 L5 LLM 完成误报过滤、架构演进 Trigger 复盘与分级证据落盘。 |

## 恢复与安装

将 `plugins/` 下的插件目录复制（或软链接）到 `~/.gemini/config/plugins/` 即可生效（新开会话自动加载）：

```bash
cp -a plugins/* ~/.gemini/config/plugins/
```

## 在 Codex 中安装和更新

Codex 使用独立的本地 marketplace `agy-workflows-local`。构建时，从本仓库的 AGY 源文件提取通用技能和校验逻辑，再打包 Codex 专用技能、规则与 Hook。

```bash
python3 codex/build_marketplace.py
codex plugin marketplace add "$PWD/codex/.marketplace"
codex plugin add workflow-plugins@agy-workflows-local
codex features enable multi_agent_v2
```

更新时在仓库根目录重新构建并运行 `codex plugin add workflow-plugins@agy-workflows-local`，然后新开 Codex 会话。首次安装和 Hook 内容变更后，在终端运行 Codex 并打开 `/hooks`。选中事件按 Enter，核对来源为 `workflow-plugins` 的单条 Hook 后按 `t` 保存信任。分别处理 `PreToolUse`、`SessionStart` 和 `SubagentStart`。桌面设置仅显示列表时，使用同一台机器上的终端 Codex 完成审查。技能以 `workflow-plugins:<技能名>` 显示。

| Codex 入口 | 工作流 |
| --- | --- |
| `SessionStart` / `SubagentStart` | 提供工作流触发条件、确认要求和源码登记信息 |
| `apply_patch` 的 `PreToolUse` | 校验 Spec/Plan、框架惯用法章节与证据、验收资产，覆盖新增、编辑、删除和重命名涉及的路径 |
| `Bash` 的 `PreToolUse` | 检查直接调用的合并、推送、删分支及创建 PR 命令，按操作所属仓库校验 |
| `spawn_agent` 的 `PreToolUse` | 校验显式模型、推理级别和上下文参数，委派范围与用户确认由会话规则约束 |

Codex 门禁使用内置资产审计。项目契约中的 `asset_audit_command` 可通过普通工具调用单独运行。文件编辑走 `apply_patch`，Git 收尾命令直接调用 `git` 或 `gh`，便于 Hook 检查。任意脚本、交互式 Shell 中后续发送的命令以及 Codex 未交给 Hook 的工具路径，超出该门禁的覆盖范围。

```bash
python3 -m unittest discover -s codex/tests -v
```
