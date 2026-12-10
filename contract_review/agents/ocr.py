"""OCR 后处理 Agent（AC-16）。"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class OcrPostAgent(BaseAgent):
    name = C.AGENT_OCR
    state = C.STATE_OCR
    payload_keys = ("ocr_text",)
