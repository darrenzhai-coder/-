"""文档解析与条款切分 Agent（AC-15）。

只声明契约 §3.1 要求的元数据；规则逻辑在 ``contract_review.offline_engine``
（离线模式）或真实模型（``--live``）中，二者共用同一套 Schema 校验。
"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class DocParserAgent(BaseAgent):
    name = C.AGENT_PARSER
    state = C.STATE_PARSING
    payload_keys = ("contract_text",)
