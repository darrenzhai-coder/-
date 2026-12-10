"""关键要素抽取 Agent（AC-18）。"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class ExtractorAgent(BaseAgent):
    name = C.AGENT_EXTRACTOR
    state = C.STATE_EXTRACTING
    payload_keys = ("contract_text", "clauses")
