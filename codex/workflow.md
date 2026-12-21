# Codex 工作流规则

- 在使用 `docs/superpowers/` 的仓库中，先完成经确认的 Spec 与对应的 Plan，再修改代码。文件编辑使用 `apply_patch`，Shell 用于运行命令和验证。
- Spec 呈报前以及全部实现完成后的最终增量代码审查，使用 `workflow-plugins:framework-idiom-review`。结束时将第二阶段证据写入 `docs/superpowers/evidence/`。
- 有部署后测试契约的项目，在部署后、人工验收前使用 `workflow-plugins:post-deploy-acceptance`，生产环境只读。人工验收期间用 `workflow-plugins:human-acceptance-triage` 持续记录，待用户确认修复清单后集中处理。
- 实现与审查完成后，若存在项目基线或 Spec，先用 `workflow-plugins:spec-reconciliation` 对账，再进入分支收尾。合并主干前用 `workflow-plugins:branch-merge-protocol` 审计文件、呈报操作清单并等待用户明确同意。仅在已获得相应确认后传递门禁确认或跳过标记。
- 按需主动发起全仓扫描、技术债大扫除或升级前排查时，使用 `workflow-plugins:repo-health-audit` 执行全仓只读健康体检（调动原生检查、AST 分析、仓库卫生与基线文档核查，仅产出分级报告不改业务代码）；日常增量开发严禁自动触发。
- 委派时使用 `workflow-plugins:superpowers-swarm-bridge`，遵循全局和会话授权要求。派发工具参数须显式指定 `gpt-6-luna`、`max` 和允许的 `fork_turns`，并报告实际工具调用。整轮委派范围、模型及推理级别须获用户确认，子孙派发和 Astra 仍按现行授权规则执行。
- 自建工作流的维护以 `agy-workflow-plugins` 源仓库为准。按该仓库 README 构建和更新 Codex 本地插件，保留 AGY 和第三方插件的独立安装入口。
