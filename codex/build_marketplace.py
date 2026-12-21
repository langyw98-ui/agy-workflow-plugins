"""Build the local Codex marketplace from this repository."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
REPO = SOURCE.parent
OUTPUT = SOURCE / ".marketplace"
NAME = "workflow-plugins"
MARKETPLACE = "agy-workflows-local"
SKILL_NAMES = (
    "branch-merge-protocol",
    "framework-idiom-review",
    "human-acceptance-triage",
    "post-deploy-acceptance",
    "repo-health-audit",
    "spec-reconciliation",
)
SKILL_EDITS = {
    "framework-idiom-review": {
        "按 `subagent-model-policy` 经 `swarm` 派发": "按 Codex 全局子代理策略派发",
        "审查者 `brief` 中": "审查者的任务说明中",
    },
    "post-deploy-acceptance": {
        "AGY 视觉巡检": "Codex 视觉巡检",
        "AGY 逐项看图审视": "Codex 逐项看图审视",
        "使用 `read_file` 读取": "读取",
        "使用 `read_file` 逐张查看": "使用 Codex 的原生图片查看工具（如 `view_image`）逐张查看",
    },
}


def write_json(path: Path, content: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build(root: Path) -> None:
    plugin = root / "plugins" / NAME
    write_json(
        root / ".agents/plugins/marketplace.json",
        {
            "name": MARKETPLACE,
            "interface": {"displayName": "本地工程工作流"},
            "plugins": [
                {
                    "name": NAME,
                    "source": {"source": "local", "path": f"./plugins/{NAME}"},
                    "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                    "category": "Productivity",
                }
            ],
        },
    )
    write_json(
        plugin / ".codex-plugin/plugin.json",
        {
            "name": NAME,
            "version": "1.0.0",
            "description": "工程设计、评审、验收、规范对账与分支收尾工作流。",
            "skills": "./skills/",
            "hooks": "./hooks/hooks.json",
        },
    )
    shutil.copytree(SOURCE / "hooks", plugin / "hooks", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(SOURCE / "skills", plugin / "skills")
    context = (SOURCE / "workflow.md").read_text(encoding="utf-8")
    (plugin / "workflow.md").write_text(f"{context}\n本机安装对应的源码仓库位于 `{REPO}`。\n", encoding="utf-8")

    for name in SKILL_NAMES:
        source = REPO / "plugins" / name / "skills" / name / "SKILL.md"
        content = source.read_text(encoding="utf-8")
        for original, replacement in SKILL_EDITS.get(name, {}).items():
            if original not in content:
                raise ValueError(f"{source} 已变化，需更新 Codex 技能适配")
            content = content.replace(original, replacement)
        target = plugin / "skills" / name / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    policies = plugin / "policies"
    policies.mkdir()
    for path in (REPO / "plugins").glob("*/scripts/check_*.py"):
        if path.name != "check_subagent_model_policy.py":
            shutil.copyfile(path, policies / path.name)

    scripts = plugin / "scripts"
    scripts.mkdir()
    for relative_script in (
        "plugins/framework-idiom-review/scripts/ast_idiom_scan.py",
        "plugins/spec-reconciliation/scripts/extract_django_facts.py",
        "plugins/repo-health-audit/scripts/repo_health_audit.py",
    ):
        source = REPO / relative_script
        shutil.copyfile(source, scripts / source.name)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix=".marketplace-build-", dir=SOURCE) as temporary:
        staged = Path(temporary) / "marketplace"
        build(staged)
        backup = Path(temporary) / "previous"
        if OUTPUT.exists():
            if not (OUTPUT / ".agents/plugins/marketplace.json").is_file() or OUTPUT.is_symlink():
                raise ValueError(f"构建目标已存在且无法识别：{OUTPUT}")
            os.replace(OUTPUT, backup)
        try:
            os.replace(staged, OUTPUT)
        except OSError:
            if backup.exists():
                os.replace(backup, OUTPUT)
            raise
    print(OUTPUT)


if __name__ == "__main__":
    main()
