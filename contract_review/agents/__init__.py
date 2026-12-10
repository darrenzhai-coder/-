"""11 个子 Agent 的注册表（契约 §3.1）。

``AGENT_CLASSES`` 的键是 ``constants.AGENT_*``，插入顺序与 ``constants.ALL_AGENTS`` 一致，
保证遍历顺序确定（离线引擎与总控都依赖这个顺序做可复现输出）。
"""

from __future__ import annotations

from typing import Dict, Type

from .. import constants as C
from ..config import Config
from ..llm import BaseClient
from .base import BaseAgent, TEMPLATE_ALIASES, version_tuple  # noqa: F401  (对外导出)
from .classifier import ClassifierAgent
from .comparator import ComparatorAgent
from .compliance import ComplianceAgent
from .extractor import ExtractorAgent
from .feedback import FeedbackAgent
from .ocr import OcrPostAgent
from .parser import DocParserAgent
from .reporter import ReporterAgent
from .reviser import ReviserAgent
from .risk import RiskAgent
from .validator import ValidatorAgent

_CLASSES: tuple = (
    DocParserAgent,
    OcrPostAgent,
    ClassifierAgent,
    ExtractorAgent,
    RiskAgent,
    ComparatorAgent,
    ComplianceAgent,
    ReporterAgent,
    ValidatorAgent,
    ReviserAgent,
    FeedbackAgent,
)

_BY_NAME: Dict[str, Type[BaseAgent]] = {cls.name: cls for cls in _CLASSES}

# 严格按 constants.ALL_AGENTS 的顺序建表；缺失或多出都在导入期立即暴露
AGENT_CLASSES: Dict[str, Type[BaseAgent]] = {}
for _agent_name in C.ALL_AGENTS:
    if _agent_name not in _BY_NAME:
        raise RuntimeError(f"缺少 Agent 实现：{_agent_name}")
    AGENT_CLASSES[_agent_name] = _BY_NAME[_agent_name]
if len(AGENT_CLASSES) != len(_BY_NAME):
    raise RuntimeError(f"AGENT_CLASSES 与实现数量不一致：{sorted(_BY_NAME)}")


def build_agent(name: str, client: BaseClient, config: Config) -> BaseAgent:
    """按 Agent 名构造实例；未知名称直接报错（不静默回落）。"""
    try:
        cls = AGENT_CLASSES[name]
    except KeyError as exc:
        raise KeyError(
            f"未注册的 Agent：{name!r}；可选：{sorted(AGENT_CLASSES)}"
        ) from exc
    return cls(client, config)


__all__ = [
    "AGENT_CLASSES",
    "BaseAgent",
    "TEMPLATE_ALIASES",
    "build_agent",
    "version_tuple",
    "ClassifierAgent",
    "ComparatorAgent",
    "ComplianceAgent",
    "DocParserAgent",
    "ExtractorAgent",
    "FeedbackAgent",
    "OcrPostAgent",
    "ReporterAgent",
    "ReviserAgent",
    "RiskAgent",
    "ValidatorAgent",
]
