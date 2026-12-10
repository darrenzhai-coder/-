"""审核报告生成 Agent（AC-22）。"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class ReporterAgent(BaseAgent):
    name = C.AGENT_REPORTER
    state = C.STATE_REPORTING
    payload_keys = (
        "contract_info",
        "contract_type",
        "elements",
        "risks",
        "comparisons",
        "compliance",
        "clauses",
    )
