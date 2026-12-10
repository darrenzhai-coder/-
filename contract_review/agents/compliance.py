"""合规审查 Agent（AC-21）。"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class ComplianceAgent(BaseAgent):
    name = C.AGENT_COMPLIANCE
    state = C.STATE_COMPLIANCE
    payload_keys = ("risks", "comparisons", "clauses", "suggestions")
