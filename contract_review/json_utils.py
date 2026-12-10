"""宽松 JSON 解析（AC-13：捕获 JSON 解析失败并降级）。

真实 LLM 常见问题：```json 代码围栏、前后有解释性文字、尾随逗号、中文引号。
本模块做"最小修复"，并返回修复动作清单，写入 envelope.warnings，便于审计。
"""

from __future__ import annotations

import json
import re
from typing import Any, List, Tuple

_FENCE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)
_TRAILING_COMMA = re.compile(r",\s*([}\]])")


def parse_json_loose(text: str) -> Tuple[Any, List[str]]:
    """解析 JSON 文本，返回 (对象, 修复动作列表)。解析失败抛 ValueError。"""
    if text is None:
        raise ValueError("空响应")
    repairs: List[str] = []
    raw = text.strip()

    if not raw:
        raise ValueError("空响应")

    # 1) 去掉代码围栏
    fence_match = _FENCE.search(raw)
    if fence_match:
        raw = fence_match.group(1).strip()
        repairs.append("剥离 Markdown 代码围栏")

    # 2) 直接尝试
    try:
        return json.loads(raw), repairs
    except json.JSONDecodeError:
        pass

    # 3) 截取最外层花括号
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = raw[start : end + 1]
        if candidate != raw:
            repairs.append("截取最外层 JSON 对象")
        raw = candidate
        try:
            return json.loads(raw), repairs
        except json.JSONDecodeError:
            pass

    # 4) 去尾随逗号
    stripped = _TRAILING_COMMA.sub(r"\1", raw)
    if stripped != raw:
        repairs.append("移除尾随逗号")
        raw = stripped
        try:
            return json.loads(raw), repairs
        except json.JSONDecodeError:
            pass

    # 5) 中文引号 / 单引号替换（仅当键名被包裹时）
    if re.search(r"[‘’“”]", raw):
        replaced = raw.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
        repairs.append("统一中文引号")
        raw = replaced
        try:
            return json.loads(raw), repairs
        except json.JSONDecodeError:
            pass

    raise ValueError(f"JSON 解析失败（已尝试 {len(repairs)} 项修复）：{text[:200]!r}")
