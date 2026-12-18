---
name: post-deploy-acceptance
description: >-
  通用部署后拟人使用测试与资产沉淀闭环工作流：在部署后、人工实机验收前执行确定性浏览器剧本（阶段 A）
  与 AI 多视口采图及视觉体验巡检（阶段 B），合并产出统一 report.md 供人类拍板（绝不自动改代码，
  生产环境强制只读），并在修复后通过资产沉淀校验完成闭环验证。
---

# 部署后拟人使用测试工作流（Post-Deploy Acceptance）

当用户要求对已部署实例（本地 Docker、Staging 或生产环境）执行部署后自动化拟人使用测试 / 实机自动验收时使用本技能。

## 在 7 步标准生命周期中的位置与严格边界

```text
1. Spec 设计（brainstorming + framework-idiom-review 第一阶段）
2. Plan 与编码（spec-plan-gate + writing-plans + 单元测试 + 测试资产创建/更新）
3. 最终代码审查（framework-idiom-review 第二阶段）→ 部署
4. ★ 部署后自动化拟人使用测试（本技能，严格先于人工测试）
   ├─ 阶段 A（确定性剧本）+ 阶段 B（AI 视觉巡检）→ report.md → 人类拍板
   └─ 通过且无阻断项 → 进入第 5 步；存在需修复项 → 回到第 1–3 步修复
5. 人工实机验收与批量收口（human-acceptance-triage）
   └─ 存在「本轮修复」条目 → 回到第 1–3 步修复并沉淀测试资产 → 重部署 → 必须回到第 4 步复跑 → 再回第 5 步复验（循环直至全部问题解决）
6. 收尾对账（spec-reconciliation，触发本插件 PreToolUse 资产沉淀门禁）
7. 分支合并回主干（branch-merge-protocol，Hook 再次兜底校验）
```

**铁律**：
- **先自动化、后人工**：部署后默认先执行本技能，把回归报错、裂图、溢出与交互断链拦在人工测试之前；
- **测试资产不临时现写**：用例、测试数据与任务书均在第 2 步创建/更新，本技能只负责执行、巡检与出报告；
- **绝不自动改代码**：本技能只产出实证与报告，所有修复必须等用户拍板后走 `Spec -> Plan -> Impl`。

---

## 第一阶段：契约读取与环境安全闸门确认

1. **读取项目契约**：在仓库根目录查找 `e2e/manifest.json`（若无则查找 `.post-deploy-acceptance.json`）；若均不存在，明确告知用户当前项目尚未接入部署后测试契约，不要擅自编造运行命令。
2. **确认运行参数与安全闸门（Fail-Closed）**：
   - 明确目标 URL（如 `http://127.0.0.1:8080` 或线上域名）与环境模式（`local` / `staging` / `production`）。
   - **生产环境强制只读**：若目标为 `production`（或用户未明确授权写操作），**严禁**传递写操作开关，仅执行只读访客冒烟检查；即使外部同时传入写操作标志，也必须确保测试套件在生产模式下拒绝写操作。
   - 仅当目标明确为 `local` 或 `staging` 且用户同意执行带自动清场的完整链路测试时，才启用读写模式。
   - **被测站点大模型调用策略**：默认跟随被测环境自身启用的大模型（纯黑盒从浏览器触发业务页面 AI 交互，不额外读取或配置外部 Key）；仅当用户要求离线快速冒烟或被测环境未配置模型时，才传 `--skip-llm`。

---

## 第二阶段：阶段 A —— 确定性浏览器剧本执行（硬校验）

1. 执行契约中的 `runner_command`（传入目标 `--base-url`、`--env` 及按需 `--allow-mutations` / `--capture-explore` / `--skip-llm`）。
2. 等待执行完成并实时收集：
   - 命令退出码（非 0 代表存在硬校验失败）；
   - 本次运行产出目录 `<runs_dir>/<run_id>/`；
   - `summary.json`（通过/失败用例清单、耗时、清场核验结果）；
   - `playwright-report/index.html` 与失败截图 / 录屏 / Trace 附件路径。
3. **禁止在失败后直接动手改业务代码**；若出现清场失败或环境异常，如实记录到下一步报告中。

---

## 第三阶段：阶段 B —— AI 多视口采图与 AGY 视觉巡检（软建议）

若启用阶段 B（默认推荐，除非用户明确跳过）：

1. **执行采图脚本**：确认阶段 A 已附带 `--capture-explore`，或直接执行契约中的 `explore_command`（传入本次 `--run-dir`、`--base-url`、`--env`），按 `checklists_dir` 下的任务书采集桌面（`1440x900`）与手机（`390x844`）多视口截图、页面 DOM 摘要、横向滚动溢出检测（`scrollWidth > clientWidth`）、Console 报错与失败网络请求，产出 `explore_manifest.json`。
2. **AGY 逐项看图审视**：
   - 使用 `read_file` 读取 `checklists_dir/*.md` 中的每项巡检要求与 `explore_manifest.json`；
   - 使用 `read_file` 逐张查看采集到的桌面端与手机端截图，从真实人类访客/编辑视角审视：
     - **P0（阻断级）**：白屏、HTTP 500、核心交互无法完成、未发布/敏感信息泄露、裂图或静态资源加载失败；
     - **P1（功能/适配偏差）**：手机端明显横向溢出、按钮遮挡不可点击、语言切换错误、文案截断影响理解；
     - **P2（视觉与体验摩擦）**：排版错位、间距失衡、多语种文案生硬或易误操作提示。
3. **写入 `ai_findings.json`**：将巡检结论写入 `<run_dir>/ai_findings.json`（即使 0 问题也写入空数组 `[]` 以便统一报告生成）。每条发现必填以下字段：
   - `id`（稳定编号，如 `AI-VIS-01`）
   - `severity`（`P0` / `P1` / `P2`）
   - `title`（简明标题）
   - `url`（发现问题的页面 URL）
   - `viewport`（`desktop` / `mobile`）
   - `steps`（复现步骤列表或说明）
   - `screenshot`（对应截图相对或绝对路径）
   - `observation`（真实观察描述与改进建议）
4. **合并生成统一报告**：执行契约中的 `report_merge_command`（如 `... --run-dir <run_dir> --ai-findings <run_dir>/ai_findings.json`），将阶段 A `summary.json`、阶段 B `ai_findings.json` 与清场核验结果合并为统一的 `<run_dir>/report.md`。

---

## 第四阶段：只汇报不擅自改代码 —— 呈报统一报告

1. 向用户呈现清晰摘要，必须明确区分：
   - **阶段 A 硬故障**（确定性剧本失败用例、断言报错、失败录屏/Trace 路径）；
   - **阶段 B 软建议**（按 `P0` / `P1` / `P2` 分级的 AI 体验与视觉发现，附截图路径）；
   - **清场核验结论**（非生产读写测试结束后是否已确认无残留测试数据）；
   - 完整可读报告路径 `<run_dir>/report.md` 与 HTML 报告路径。
2. **停下来等待用户拍板**：严禁未获用户确认即修改代码或配置文件。

---

## 第五阶段：人类拍板与测试资产沉淀闭环

1. **登记验收反馈清单**：将用户拍板需要处理的条目记入 `feedback_glob` 匹配的验收反馈清单（与 `human-acceptance-triage` 共用同一份 `docs/superpowers/evidence/<YYYY-MM-DD>-<topic>-acceptance-feedback.md`）。
2. **分流推进**：
   - 若自动化主链路通过且无阻断项：通知用户可进入第 5 步 `human-acceptance-triage` 人工实机验收；人工验收结束后若产生新的「本轮修复」条目，同样归集至同一份反馈清单。
   - 若存在任意需本轮修复的条目：严格回到第 1–3 步（`Spec -> Plan -> Impl` + 代码审查）集中修复，并在第 2 步**同步创建/更新对应测试资产**。
3. **强制填写沉淀元数据**：每条状态更新为 `本轮修复`、`已修复` 或 `已验证通过` 的反馈条目，必须在详情节附带：
   - `- **沉淀类型**：`（取值来自 `allowed_asset_types`：`e2e_case` / `test_data` / `ai_checklist` / `unit_only` / `exempt`）
   - `- **资产引用**：`（真实存在的文件与函数/键/检查项标识，如 `e2e/journeys/test_xxx.py::test_yyy`、`e2e/fixtures/xxx.json#key`、`e2e/checklists/xxx.md#CHK-VIS-01`、`tests/test_xxx.py::test_yyy`，或不少于 6 字符的中文豁免理由）
4. **重新部署与循环复跑**：代码修复并重新部署后，**必须再次回到本技能（第 4 步）重跑验证**，确认全绿且无残留后，再交由第 5 步人工复验；直到所有问题解决，方可进入第 6 步 `spec-reconciliation` 与第 7 步 `branch-merge-protocol`（由 `PreToolUse` Hook 自动兜底校验资产沉淀）。
