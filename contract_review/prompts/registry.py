"""提示词注册表（AC-7 / AC-26 / AC-27 / AC-29）。

设计要点：
- 每个 Agent 的 Prompt 是独立对象（PromptSpec），带版本号、变更说明、few-shot、采样参数；
- 版本以"追加"方式管理，历史版本永不删除，可随时 `--prompt-version` 回放对比（AC-35 效果数据来源）；
- `render_user_prompt` 负责用上一步输出填充 {{变量}}（AC-27），并报告缺失变量；
- 未提供某 Agent 的指定版本时，回落到该 Agent 的最新版本并产生 warning（不静默失败）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import constants as C

_VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


@dataclass(frozen=True)
class PromptSpec:
    agent_name: str
    version: str
    system_prompt: str
    user_template: str
    few_shots: Tuple[Dict[str, Any], ...] = ()
    changelog: str = ""
    temperature: float = 0.2
    max_tokens: int = 3000

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["few_shots"] = list(self.few_shots)
        data["system_prompt_chars"] = len(self.system_prompt)
        data["user_template_variables"] = sorted(set(_VAR.findall(self.user_template)))
        return data


def _build_library() -> Dict[str, Dict[str, PromptSpec]]:
    # 函数内延迟导入：v1_0/v1_1 需要从本模块导入 PromptSpec，
    # 模块级导入会形成循环导入（registry 尚未定义 PromptSpec 时就被 v1_0 反向导入）。
    from . import v1_0, v1_1

    library: Dict[str, Dict[str, PromptSpec]] = {}
    for spec in list(v1_0.SPECS) + list(v1_1.SPECS):
        library.setdefault(spec.agent_name, {})[spec.version] = spec
    return library


PROMPT_LIBRARY: Dict[str, Dict[str, PromptSpec]] = _build_library()


def versions_of(agent_name: str) -> List[str]:
    def key(version: str) -> Tuple[int, ...]:
        return tuple(int(part) for part in version.lstrip("v").split("."))

    return sorted(PROMPT_LIBRARY.get(agent_name, {}), key=key)


def latest_version(agent_name: str) -> str:
    versions = versions_of(agent_name)
    if not versions:
        raise KeyError(f"未注册任何 Prompt：{agent_name}")
    return versions[-1]


def get_prompt(agent_name: str, version: Optional[str] = None) -> Tuple[PromptSpec, Optional[str]]:
    """返回 (PromptSpec, warning)。版本不存在时回落最新版并返回 warning。"""
    if agent_name not in PROMPT_LIBRARY:
        raise KeyError(f"未注册任何 Prompt：{agent_name}")
    versions = PROMPT_LIBRARY[agent_name]
    if version is None:
        return versions[latest_version(agent_name)], None
    if version in versions:
        return versions[version], None
    fallback = latest_version(agent_name)
    return versions[fallback], (
        f"{agent_name} 未注册版本 {version}，已回落至 {fallback}（可选版本：{versions_of(agent_name)}）"
    )


def render_user_prompt(spec: PromptSpec, variables: Dict[str, Any]) -> Tuple[str, List[str]]:
    """渲染 User Prompt 模板；返回 (文本, 缺失变量列表)。"""
    missing: List[str] = []

    def replace(match: "re.Match[str]") -> str:
        key = match.group(1)
        if key not in variables:
            missing.append(key)
            return ""
        value = variables[key]
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, indent=2)
        if value is None:
            return "null"
        return str(value)

    return _VAR.sub(replace, spec.user_template), sorted(set(missing))


def export_all(output_dir: Path) -> Path:
    """导出全部版本的 Prompt 与元数据（AC-26 / AC-29 提交材料用）。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    index: Dict[str, Any] = {"library_version": "v1.1", "agents": {}}
    for agent_name in C.ALL_AGENTS + [C.AGENT_ORCHESTRATOR]:
        if agent_name not in PROMPT_LIBRARY:
            continue
        index["agents"][agent_name] = {}
        for version in versions_of(agent_name):
            spec = PROMPT_LIBRARY[agent_name][version]
            index["agents"][agent_name][version] = spec.to_dict()
            safe = agent_name.replace("与", "_").replace("Agent", "")
            path = output_dir / f"{safe}_{version}.txt"
            path.write_text(
                "=== SYSTEM PROMPT ===\n"
                + spec.system_prompt
                + "\n\n=== USER PROMPT TEMPLATE ===\n"
                + spec.user_template
                + "\n\n=== FEW-SHOT ===\n"
                + json.dumps(list(spec.few_shots), ensure_ascii=False, indent=2)
                + "\n",
                encoding="utf-8",
            )
    index_path = output_dir / "prompt_index.json"
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return index_path
