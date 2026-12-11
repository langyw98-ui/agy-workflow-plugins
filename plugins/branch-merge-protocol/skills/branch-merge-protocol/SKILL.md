---
name: branch-merge-protocol
description: >-
  标准化分支合并回主干（main）流程：执行变更文件分类审计、按约定清理已完成的过程
  Spec/Plan 文档、默认使用 Squash 合并保持主干整洁，并编写分模块结构化中文 Commit
  Message（含核心文件、符号、行为与验证摘要）。在准备合并开发分支回主干时必须使用。
---

# 分支合并回主干标准流程（Branch Merge Protocol）

当功能或里程碑已通过验收与 `spec-reconciliation` 对账，准备将开发分支合并回 `main`（或目标主干分支）时使用本技能。

## 第一步：前置条件确认

1. 确认当前分支工作区干净（无未提交改动）。
2. 确认已完成本轮 `spec-reconciliation` 对账（若仓库存在 PRD/TDD/Spec/里程碑文档）。

## 第二步：合并前变更文件审计（等待用户确认）

运行 `git diff --name-status <base>..HEAD`，将全部变更分为三类向用户汇报：
1. **敏感与本地产物检查**：确认 `.env`、私钥（`*.pem`）、备份、虚拟环境、编译产物（如 `.mo`）等均未被 Git 跟踪。
2. **必合入文件**：业务代码、迁移、模板/静态资源、部署与 CI 配置、自动化测试、长期基线文档（PRD/TDD/里程碑/部署手册）及长期凭证（`docs/superpowers/evidence/`、`docs/superpowers/reconciliation/`）。
3. **待清理过程文档**：本轮已完成的 `docs/superpowers/specs/` 与 `docs/superpowers/plans/`（核心结论已回补基线文档，且删除后仍保留在 Git 历史中）。

向用户确认：
- 是否在合并前删除已完成的过程 `specs/` 与 `plans/`；
- 是否采用默认的 **Squash 合并**（主干只留 1 个干净提交）。

## 第三步：执行清理与 Squash 合并

获用户确认后：
1. 如确认清理过程文档，在开发分支上 `git rm` 已完成的 Spec/Plan 并提交（如 `docs: remove completed <milestone> specs and plans`）。
2. 切回主干分支（`git checkout main`），执行 `git merge --squash <feature-branch>`。
3. 使用 **分模块结构化中文 Commit Message** 提交（见第四步）。
4. 运行 `git diff <feature-branch> main` 确认差异为空（零字节差异），并检查 `git status -s` 干净。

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

## 第五步：汇报与安全收尾

向用户汇报合并后的最新主干 Commit SHA、标题与摘要，并询问是否需要删除已合并的本地开发分支或推送主干到远端（**严禁未经指示自动 `git push` 或删分支**）。
