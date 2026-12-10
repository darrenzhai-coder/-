"""标准条款比对 Agent（AC-20）。"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class ComparatorAgent(BaseAgent):
    name = C.AGENT_COMPARATOR
    state = C.STATE_COMPARING
    payload_keys = ("clauses", "standard_clauses")
