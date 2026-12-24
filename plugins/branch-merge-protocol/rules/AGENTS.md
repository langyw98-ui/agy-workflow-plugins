# 全局分支合并回主干规范

- 在将已完成验收的功能分支或里程碑分支合并回 `main`（或目标主干分支）之前，**必须**加载并遵循 `branch-merge-protocol` 技能。
- **执行前强制确认操作清单**：在执行任何 Git 变更操作（包括删除过程文档、`git checkout`、`git merge`、`git commit`、删分支或推送）**之前**，必须先向用户清晰列出**完整的待执行操作清单**（包含文件审计结果、拟清理的过程文档、合并方式、拟提交的结构化中文 Commit Message 草案、以及是否删分支/推送），**等待用户明确同意后**才允许动手执行。
- **合并前强制文件审计**：必须先完整盘点 `git diff --name-status <base>..HEAD`，排查敏感/本地产物并向用户确认是否清理已完成的过程文档（`docs/superpowers/specs/` 与 `docs/superpowers/plans/`），以及按**滚动保留策略**清理早期已完结里程碑的历史 `evidence/` 与 `reconciliation/` 记录（`reconciliation/` 默认仅保留本轮最新 1 份，`evidence/` 默认仅保留最新 1 份 `*-idiom-review.md` 及仍具参考价值的最新基线报告，严禁删除 `docs/superpowers/` 目录本身及最新 1 份凭证以免破坏门禁 Hook）。
- **默认 Squash 合并**：除非用户明确要求保留完整过程提交历史，否则合并回主干默认采用 `git merge --squash`，确保每个功能/里程碑在主干上对应 1 个干净、完整、可回滚的提交。
- **结构化中文 Commit Message**：禁止只写一句话的薄弱提交说明；必须采用「`<type>(<scopes>): <中文总述>` + 按模块分组的中文变更要点」格式，清晰列出核心文件、类/函数、关键行为、测试与文档变更。
- **禁止擅自推送或删分支**：合并完成后验证代码树零差异并汇报结果；未经用户明确同意，不得自动 `git push` 或删除原开发分支。
- **程序级硬门禁（`PreToolUse` Hook）**：Hook 自动拦截在 `main`/`master` 上工作区不干净或未带 `--squash` 的 `git merge`（除非用户明确允许并加 `ALLOW_NON_SQUASH_MERGE=1`）；当仓库存在 `docs/baseline/development-milestones.md` 且待合并分支含非文档代码改动时，自动校验待合并分支已落盘不早于最新代码提交的 `docs/superpowers/evidence/*-staging.md` 公网 Staging 验收记录（免部署专项获用户明确同意后可加 `SKIP_STAGING_GATE=1`）；同时拦截未在用户明确同意后显式加 `BRANCH_MERGE_CONFIRMED=1` 前缀的 `git merge`、`git push` 与 `git branch -d/-D`。
