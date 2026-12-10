"""合同类型分类 Agent（AC-17）。"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class ClassifierAgent(BaseAgent):
    name = C.AGENT_CLASSIFIER
    state = C.STATE_CLASSIFYING
    payload_keys = ("contract_text", "clauses")
