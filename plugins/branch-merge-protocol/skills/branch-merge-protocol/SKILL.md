---
name: branch-merge-protocol
description: >-
  标准化分支合并回主干（main）流程：执行变更文件分类审计、呈报完整待执行操作清单并等待
  用户明确确认后，再按约定清理已完成的过程 Spec/Plan、默认采用 Squash 合并，并编写分模块
  结构化中文 Commit Message。在准备合并开发分支回主干时必须使用。
---

# 分支合并回主干标准流程（Branch Merge Protocol）

当功能或里程碑已通过验收与 `spec-reconciliation` 对账，准备将开发分支合并回 `main`（或目标主干分支）时使用本技能。

## 第一步：只读检查与变更文件审计（严禁提前修改 Git 状态）

1. 确认当前分支工作区干净（无未提交改动）。
2. 若仓库存在 `docs/baseline/development-milestones.md` 且本分支包含代码/模板/部署改动，确认已完成独立 Staging 公网部署验收并落盘不早于最新代码提交的 `docs/superpowers/evidence/<YYYY-MM-DD>-<milestone>-staging.md`（纯免部署专项需获用户明确确认后使用 `SKIP_STAGING_GATE=1`）。
3. 确认已完成本轮 `spec-reconciliation` 对账（若仓库存在 PRD/TDD/Spec/里程碑文档）。
4. 运行只读命令 `git diff --name-status <base>..HEAD`，将全部变更分为三类：
   - **敏感与本地产物检查**：确认 `.env`、私钥（`*.pem`）、备份、虚拟环境、编译产物（如 `.mo`）等均未被 Git 跟踪；
   - **必合入文件**：业务代码、迁移、模板/静态资源、部署与 CI 配置、自动化测试、长期基线文档（PRD/TDD/里程碑/部署手册）以及本轮最新凭证（最新 1 份 `docs/superpowers/reconciliation/*.md`、最新 1 份 `docs/superpowers/evidence/*-idiom-review.md` 与仍具参考价值的最新基线/评测/体检报告）；
   - **待清理过程文档与历史旧凭证**：
     - 本轮已完成的 `docs/superpowers/specs/` 与 `docs/superpowers/plans/`（核心结论已回补基线文档，删除后仍保留在 Git 历史中）；
     - **滚动清理旧里程碑证据与旧对账记录**：盘点 `docs/superpowers/evidence/` 与 `docs/superpowers/reconciliation/` 中已过期的早期里程碑历史文件（已永久留存于 Git 历史），随本次合并一并列入待清理清单供用户确认，防止目录无限膨胀；但**必须保留 `docs/superpowers/`、`evidence/`、`reconciliation/` 目录及最新 1 份凭证**，确保 `spec-plan-gate`、`framework-idiom-review` 与 `spec-reconciliation` 等 `PreToolUse` Hook 正常运作。

## 第二步：呈报完整待执行操作清单并等待用户确认（强制门禁）

在执行**任何** `git rm`、`git checkout`、`git merge`、`git commit`、`git branch -d` 或 `git push` **之前**，必须向用户一次性清晰列出将要执行的全部操作并暂停等待确认：

1. **文件审计结论**：确认无敏感文件泄露，列出必合入文件概要、拟清理的已完成 `specs/`、`plans/` 清单，以及拟滚动清理的早期 `evidence/`、`reconciliation/` 历史旧记录（保留最新 1 份凭证与目录本身）；
2. **合并动作与顺序**：明确源分支、目标主干分支（`main`）、是否先在源分支清理过程文档、以及合并方式（默认 `git merge --squash`）；
3. **拟使用的完整 Commit Message 草案**：按第四步格式给出完整的分模块结构化中文提交说明供用户审阅；
4. **后续动作声明**：明确标注「默认不删除原开发分支、不执行 `git push`」（若用户希望顺带执行则按用户确认结果处理）。

**必须等待用户明确确认后，才允许进入第三步执行任何变更命令。**

## 第三步：按确认清单执行合并与校验

仅在获得用户明确确认后，严格按确认的操作清单执行：
1. 若用户确认清理过程文档，在开发分支上 `git rm` 已完成的 Spec/Plan 并提交（如 `docs: remove completed <milestone> specs and plans`）。
2. 切回主干分支（`git checkout main`），按确认方式合并（默认 `git merge --squash <feature-branch>`）。
3. 使用用户确认的分模块结构化中文 Commit Message 提交。
4. 运行 `git diff <feature-branch> main` 确认代码树零字节差异，并确认 `git status -s` 干净。

## 第四步：分模块结构化中文 Commit Message 规范

提交信息必须清晰完整，仅看 `git log -1` 即可掌握本次合并的全部改动：

```text
<type>(<模块1,模块2,...>): <简明中文总述>

- <模块/目录名>（<本次主题>）：
  - 新增/修改 <文件路径>，实现 <核心类/函数/接口> 与 <关键行为不变量>
  - ...

- <模块/目录名>（<本次主题>）：
  - ...

- tests 与 docs（<测试与文档摘要>）：
  - 新增/更新 <N> 份自动化测试（附核心覆盖面与通过结果）
  - 回补 PRD/TDD/里程碑文档与验收/对账证据，清理已完成过程 Spec/Plan
```

撰写要求：
- 标题不超过一行，明确 `type`（如 `feat`、`fix`、`refactor`）、受影响的顶层模块列表与总述；
- 正文按模块分组，每条必须落到具体文件/模块与行为，避免空泛描述；
- 全文使用简洁准确的中文（代码标识符、文件路径与配置键名保持原样）。

## 第五步：汇报结果

向用户汇报合并后的最新主干 Commit SHA、标题与差异校验结果；仅在用户明确要求时才执行删除已合并分支或推送远端操作。
