---
name: superpowers-swarm-bridge
description: >-
  将所有子 Agent 委派（含 superpowers:subagent-driven-development、
  superpowers:dispatching-parallel-agents、superpowers:requesting-code-review
  及直接委派）统一桥接至 AGY swarm 工具，使每个 worker 显式锁定为
  gemini-4-hydrogen-high，而主控保持当前会话模型。在派发任何子 Agent 前必须先阅读。
---

# Superpowers-to-Swarm 桥接规范（Hydrogen High）

本技能显式授权并要求主控在委派子 Agent 工作时使用 `swarm` 工具（`models`、`title`、`add`、`status`、`kill`）替代 `invoke_subagent`，从而确保每个 worker 都显式锁定 `model: "gemini-4-hydrogen-high"`（`Gemini 4 Hydrogen (High)`）。

## 启动前必做检查（每轮编排执行一次）

1. **校验模型可用性**：调用 `swarm(action="models", all=true)`，确认返回列表包含 `"gemini-4-hydrogen-high"`。若不可用，立即停止——不得派发任何子 Agent，向用户汇报限制或在合适时由主控执行。
2. **声明范围并获取单次确认**：在首次调用 `swarm(action="add", ...)` 前告知用户：
   - 本轮所有子 Agent 均通过 `swarm` 锁定 `gemini-4-hydrogen-high`（`Gemini 4 Hydrogen (High)`），且采用全新上下文（不传 `fork`）；
   - 本轮完整运行范围（计划驱动流程需涵盖该计划的全部实现者、规范审查者、代码质量审查者、修复 Agent、局部复审者与最终审查者）。
   等待用户明确确认一次；已确认范围内的后续任务与审查/修复不得重复询问。
3. **设置标题（可选）**：通过 `swarm(action="title", title="<简短标题>")` 命名本次编排。

## 派发 Worker 规范（Superpowers 角色映射到 `swarm`）

调用 `swarm(action="add", ...)` 时严格遵守：

- **`model`**：始终传 `"gemini-4-hydrogen-high"`（不得省略、不得继承）。
- **`fork`**：始终省略（全新上下文，等效 `fork_turns: "none"`）。
- **`name`**：小写字母/数字/`-`/`_`，不超过 24 字符，清晰体现任务与角色：
  - 实现者：`t<n>-impl`（如 `t5-impl`）
  - 规范合规审查者：`t<n>-spec-rev`
  - 代码质量审查者：`t<n>-qual-rev`
  - 修复者：`t<n>-fix`
  - 并行独立任务：`<topic>-1`、`<topic>-2` ...
  - 最终审查者：`final-rev`
- **`workspace`**：
  - `"inherit"`：顺序 SDD 实现者（在主控当前分支/工作区工作）及所有只读审查者、调研者、验证者默认使用；
  - `"share"`（或 `"branch"`）：当并行派发 2 个及以上会同时修改代码或构建的 worker 时必须使用，防止互相覆盖；调用 `kill` 前须先合入其改动。
- **`brief`**：因 worker 以全新上下文启动，看不到主对话历史，`brief` 必须自包含：
  1. 明确的任务/审查目标、涉及文件路径、commit SHA 或 Spec/Plan 章节；
  2. 清晰的完成标准（Definition of Done）与验证命令；
  3. 明文禁令：「禁止自行派生子孙 Agent（不得调用 `swarm(action="add", ...)` 或 `invoke_subagent`）。完成或受阻时向 `@coordinator` 汇报。」

## 派发后汇报与审计

每次调用 `swarm(action="add", ...)` 后，立即向用户汇报：
- worker 名称 `name`（Agent ID）
- 分配的任务
- 请求的模型（`gemini-4-hydrogen-high`）

可见的 `swarm` 工具调用实参是唯一可审计依据。

## 生命周期与回收

- 响应式等待消息板回复（不要轮询）。
- 同一任务内的后续修复可直接给已处于 `waiting` 的 worker 发消息，或在已确认范围内派发新的定向 worker。
- worker 完成任务（且若使用 `share`/`branch`，改动已合入主控工作区）后，使用 `swarm(action="kill", name="<worker-name>")` 永久回收，保持消息板整洁。
