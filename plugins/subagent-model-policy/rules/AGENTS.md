# 全局子 Agent 模型规范（AGY）

- 主控（Primary Orchestrator）继续使用当前会话选定的模型与推理深度。
- 所有子 Agent（包括实现、调研、代码审查、验证等各类子 Agent）**必须**显式指定 `model: "gemini-4-hydrogen-high"`（`Gemini 4 Hydrogen (High)`）。
- 本规范适用于所有委派场景（无论是直接委派还是由 Skill 触发），明确覆盖 `superpowers:subagent-driven-development`、`superpowers:dispatching-parallel-agents`、`superpowers:requesting-code-review` 以及任何其他创建子 Agent 的技能或工作流。
- 任何 Skill 默认配置或继承模型设置**不得**覆盖本规范。
- **AGY 委派通道约束**：由于 AGY 的 `invoke_subagent` 与 `run_workflow` 仅支持粗粒度模型档位（`inherit`、`flash_lite`、`flash`、`pro`），无法显式锁定 `gemini-4-hydrogen-high`，主控**禁止**使用 `invoke_subagent` 或 `run_workflow` 执行受本规范约束的子 Agent 委派；必须加载并遵循 `superpowers-swarm-bridge` 技能，通过 `swarm(action="add", model="gemini-4-hydrogen-high", ...)` 派发。
- **仅允许全新上下文（禁止历史 fork）**：受本规范约束的子 Agent 必须以全新上下文启动——在 `swarm(action="add", ...)` 中**省略 `fork`**（等效 `fork_turns: "none"`），并在 `brief` 中提供全部必要上下文或指引其读取已提交文件。
- **单次启动前确认**：在一次编排运行中派发第一个子 Agent 之前，主控必须向用户声明本轮所有子 Agent 将通过 `swarm` 使用 `gemini-4-hydrogen-high`（`Gemini 4 Hydrogen (High)`），并清晰说明本轮运行范围（对于计划驱动流程，范围包含该计划的全部实现者、任务审查者、修复 Agent、局部复审者与最终审查者）。
- 主控必须在编排开始时**等待用户明确确认一次**；该授权覆盖已声明范围内的全部子 Agent，同一轮运行中的后续任务与审查/修复轮次**不得**重复询问模型确认。
- 仅在更换模型、开启新计划/新编排运行、前一次运行已结束或取消后重启、或派发超出已确认范围的子 Agent 时，才需重新获取用户确认。
- **失败关闭（Fail-closed）**：在每次编排派发第一个 worker 前，必须通过 `swarm(action="models", all=true)` 校验 `gemini-4-hydrogen-high` 可用；若无法显式设置或不可用，**禁止**派发子 Agent，应在合适时由主控继续执行或向用户汇报限制。
- **禁止未授权子孙嵌套**：除非已确认的编排范围明确包含子孙 Agent，否则子 Agent 禁止自行派生下级 Agent（不得调用 `swarm(action="add", ...)` 或 `invoke_subagent`）。每个被允许的子孙 Agent 同样必须显式使用 `model: "gemini-4-hydrogen-high"`，否则主控须先重新获取确认。必须在每个 worker 的 `brief` 中明文写入该禁令。
- **派发后汇报**：每次派发后，主控必须向用户汇报 worker 的名册名称 `name`（Agent ID）、分配任务及请求的模型 `gemini-4-hydrogen-high`。
- **可审计事实来源**：唯一可审计依据是可见的 `swarm` 工具调用实参（`action: "add"`、`model: "gemini-4-hydrogen-high"`、未传 `fork`）。Agent 自述或主控摘要仅作补充，不得替代对工具实参的核查。
- **程序级硬门禁（`PreToolUse` Hook）**：Hook 自动拦截 `invoke_subagent`、`run_workflow`，以及未显式锁定 `model: "gemini-4-hydrogen-high"` 或携带 `fork` 参数的 `swarm(action="add")` 调用。
