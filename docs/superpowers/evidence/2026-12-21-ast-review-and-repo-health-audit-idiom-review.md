# AST 代码审查增强与 `repo-health-audit` 框架/插件惯用法偏离复核记录（第二阶段）

- **日期**：2026-12-21
- **分支与审查范围**：`feat/ast-review-and-repo-health-audit`（`main..2b0ec56`，严格限定本轮增量，不含历史存量代码）
- **审查执行者**：`final-rev`（`gemini-4-hydrogen-high`，独立全新上下文）+ `final-fix`（`gemini-4-hydrogen-high`，定向修复后二次复审通过）
- **验证结果**：
  - `python -X utf8 -m unittest discover -s tests -v`：**22/22 OK**
  - `codex.tests.test_workflow_hooks.WorkflowHookTests.test_marketplace_packages_repo_health_audit_and_ast_scripts`：**1/1 OK**
  - 全部 16 个 `plugin.json` / `hooks.json` 经 `python -m json.tool` 校验通过
  - `python codex/build_marketplace.py` 构建成功
  - `ast_idiom_scan.py --mode incremental --base main --format json`：**`active=0`**（`total=1, waived=1`）
- **审查结论**：**Approved**（零 Critical / 零 Important 残留）。

---

## AST 增量预扫描信号认领

1. **`plugins/post-deploy-acceptance/scripts/check_acceptance_assets.py:231` (`_has_ast_function`)** —— `DEAD_CODE_CANDIDATE`（首轮 `waived=false`）：确认为 Task 3 重构后残留死代码，已于 `2b0ec56` 删除清理。
2. **`plugins/repo-health-audit/scripts/repo_health_audit.py:1420` (`register_provider`)** —— `DEAD_CODE_CANDIDATE`（`waived=true`，reason: `"可扩展 Provider 公共注册入口"`）：确认为合理公共扩展注册入口，保留豁免。

---

## 框架/插件惯用法偏离提醒（本轮增量全面复核）

### 1. 跨插件脚本子进程复用替代独立复制
- **来源标签**：`[Spec 阶段已确认]`
- **代码位置**：`plugins/repo-health-audit/scripts/repo_health_audit.py:254-265`、`codex/build_marketplace.py:92-100`
- **与框架/插件推荐做法的差异或矛盾**：常规单插件做法是各自复制一份公共脚本；本方案让 `framework-idiom-review`、`spec-reconciliation`、`post-deploy-acceptance` 的脚本各自保持零外部依赖独立可运行，`repo-health-audit` 通过有序路径探测（Codex `scripts/` & `policies/` → 源码仓库/AGY 运行时兄弟目录）以子进程方式调用同级脚本，缺失时优雅标记 `skipped`。
- **升级与维护代价**：低（无跨插件 Python import 耦合，单一规则源避免多份同步漂移）。
- **可选处理建议**：保留为 Spec 已确认的有意架构设计。
