"""多轮修改建议 Agent（AC-24）。"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class ReviserAgent(BaseAgent):
    name = C.AGENT_REVISER
    state = None  # 不参与状态机（契约 §3.1）
    payload_keys = ("clauses", "version", "user_request")
