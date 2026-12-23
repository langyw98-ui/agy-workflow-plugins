---
name: repo-health-audit
description: >-
  按需触发的可扩展全仓健康体检（L1–L5 编排引擎）：动态发现并执行项目原生检查（L1）、
  全仓 AST 惯用法/空壳测试/结构事实抽取（L2）、仓库卫生与敏感文件扫描（L3）、
  基线文档断链与清单核查（L4），再由 LLM 完成误报过滤、基线语义复核与分级证据落盘（L5）。
---

# 全仓健康体检工作流（repo-health-audit）

仅在用户**主动发起**全仓扫描、大扫除、里程碑建基线或升级前体检时使用本技能；日常增量开发严禁自动触发。体检全程对业务代码保持**绝对只读**，严禁擅自改代码或改库。

## 架构概览（L1–L5 分层）

- **L1（`L1-native` 原生工具层）**：自动探测项目环境并运行 `ruff-check`、`ruff-format`、`django-check`、`django-migrations-check`、`pip-audit`、`code-conventions-test`，缺失工具或未配环境优雅标 `skipped`，绝不阻塞。
- **L2（`L2-ast` 确定性 AST 层）**：复用同级插件零依赖 AST 引擎（自动兼容源码仓库、AGY `~/.gemini/config/plugins/` 与 Codex marketplace 布局）：
  - `ast-idiom`：全仓框架惯用法与死代码预扫描（`ast_idiom_scan.py --mode full`）；
  - `ast-test-quality`：全仓空壳测试审计（`check_acceptance_assets.py --audit-all-tests`）；
  - `django-facts`：静态代码结构事实快照抽取（`extract_django_facts.py`），写入顶层 `facts_snapshot`。
- **L3（`L3-hygiene` 仓库卫生与安全层）**：
  - `repo-hygiene`：纯 Python 扫描 Git 跟踪敏感文件（`.env`、`*.pem`、`*.key`、`*.p12`、`*.mo`、`*.bak`、`*.sqlite3`、`*.db` 等，豁免 `.env.example`/`.env.template`）与业务文本中的硬编码密钥/私钥候选（`P0`）；
  - `git-hotspots`：只读统计最近 200 次提交中高频修改的现存文件 Top 10（写入顶层 `git_hotspots`，不产生误报性告警），辅助 L5 识别反复打补丁的架构天花板。
- **L4（`L4-docs` 基线文档健康层）**：纯 Python 扫描 `docs/**/*.md`（排除 `docs/learning/*/snapshots`）中的相对链接断链（`P2`），并汇总 `baseline_docs` 清单供 L5 对照。
- **L5（LLM 语义审查与收口层）**：由主控 Agent 结合业务上下文与基线文档完成误报过滤、结构事实核对、分级定案与证据落盘，然后**停下来等待用户拍板**。

---

## 第一步：运行 L1–L4 确定性编排引擎

1. 定位并执行 `repo_health_audit.py`（优先使用源码仓库路径 `plugins/repo-health-audit/scripts/repo_health_audit.py`；若在 AGY 运行时执行则使用 `~/.gemini/config/plugins/repo-health-audit/scripts/repo_health_audit.py`；若在 Codex 插件中执行则使用 `scripts/repo_health_audit.py`）：
   ```bash
   python3 plugins/repo-health-audit/scripts/repo_health_audit.py \
     --repo . \
     --format json \
     --out /tmp/repo-health-audit.json
   ```
2. **常用按需过滤与重型检查参数**：
   - `--only <csv>`：仅运行指定层或 Provider（例如 `--only L2-ast,L3-hygiene` 或 `--only ast-idiom,repo-hygiene`）。
   - `--skip <csv>`：跳过指定层或 Provider（例如 `--skip L1-native,django-migrations-check`）。
   - `--include-heavy`：启用 `.repo-health-audit.json` 中定义的 `optional_heavy_checks`（如完整 `pytest` / 耗时集成检查）；未显式指定时默认跳过。
   - `--format json|markdown` 与 `--out <file>`：支持输出 JSON 或 Markdown 报告并落盘（自动创建父目录）。

## 可选项目级扩展契约（`.repo-health-audit.json`）

零配置即可开箱运行；若目标仓库根目录存在 `.repo-health-audit.json`，编排引擎自动加载以下扩展配置（若 JSON 损坏则记入 `warnings` 与 `contract_error` 并以默认配置继续扫描）：

```json
{
  "schema_version": 1,
  "exclude_paths": ["docs/learning/*/snapshots/**"],
  "disabled_providers": [],
  "disabled_rules": [],
  "extra_checks": [
    {
      "name": "custom-check",
      "layer": "L1-native",
      "command": ["python3", "scripts/custom_check.py", "--json"],
      "format": "unified-json",
      "timeout_seconds": 30
    }
  ],
  "optional_heavy_checks": [
    {
      "name": "full-pytest",
      "layer": "L1-native",
      "command": ["pytest"],
      "format": "exit-code",
      "timeout_seconds": 180
    }
  ]
}
```

- `extra_checks` 的 `format` 支持 `"unified-json"`（stdout 输出包含 `findings` 的 Unified Finding Schema JSON）或 `"exit-code"`（非零退出码转为 `P1` 发现）。
- 任一 `extra_checks` 命令缺失、超时或输出非法 JSON 时，该 Provider 标记为 `status: "error"` 并继续执行其余全部检查，绝不中断体检。

---

## 第二步：执行 L5 LLM 误报过滤与语义补充审查

读取编排引擎产出的 JSON 结果（`providers`、`findings`、`waived_findings`、`facts_snapshot`、`baseline_docs`、`warnings`）：

1. **逐条审视并过滤误报**：
   - 核实每条 `P0`/`P1`/`P2` 发现的源码上下文（`file:line`）：区分真实风险与合理例外（例如测试夹具伪密钥、有意的管理员后台查询等）；
   - 将确认有效的发现按 `P0`（阻断/安全/敏感泄漏）、`P1`（高危框架偏离/N+1/草稿隔离/空壳测试）、`P2`（可维护性/死代码/文档断链）重新归档，并注明被过滤的误报及理由。
2. **结构事实与基线文档语义对照**：
   - 结合 `facts_snapshot`（目录树、Model/字段/Meta 约束、URL 路由、权限矩阵、角色常量）与 `baseline_docs` 中的核心文档（PRD / TDD / 里程碑），补充 L1–L4 确定性脚本无法覆盖的语义级漂移或架构隐患。
3. **审计已豁免技术债台账与架构演进拐点**：
   - 核对 `waived_findings`（行内 `# ast-audit: ignore=...` 注释）是否均附带清晰理由，检查是否存在过期或可顺带清理的技术债；
   - 结合 `git_hotspots`（高频修改热点文件）识别是否出现同一批核心文件反复打补丁的“架构演进拐点”；
   - 复核 TDD / 里程碑等基线文档中登记的**架构妥协与演进触发条件（Trigger）**，判断是否已被当前业务规模或需求叠加触达，并给出是否立项升级的建议。

---

## 第三步：落盘分级体检报告并停下来等待用户拍板

1. 将最终分级报告写入 `docs/superpowers/evidence/<YYYY-MM-DD>-repo-health-audit.md`，内容必须包含：
   - 扫描范围、过滤参数、各 Layer / Provider 执行状态与跳过说明（`skipped` / `error` 原因）；
   - **P0 / P1 / P2** 分级有效问题清单（含文件路径、行号、规则 ID、证据片段与建议修复方向）；
   - **已过滤误报说明**（如有）；
   - **已登记有意技术债台账**（`waived_findings`）；
   - **L2 结构事实快照摘要与基线文档语义核查结论**；
   - **建议后续修复优先级与拆包提案**。
2. 向用户呈报报告摘要与关键决策项，**立即停止操作等待用户拍板**：
   - **绝对禁令**：在用户明确拍板并进入正式 `Spec -> Plan -> Impl` 流程前，严禁擅自修改任何业务代码、测试或项目配置。
