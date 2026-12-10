"""风险识别与分级 Agent（AC-19）。"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class RiskAgent(BaseAgent):
    name = C.AGENT_RISK
    state = C.STATE_RISK
    payload_keys = ("clauses", "contract_type", "contract_text")
