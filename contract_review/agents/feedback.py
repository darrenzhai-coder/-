"""反馈学习 Agent（AC-25）。

payload 键按裁决 D-1 为 ``user_feedback``（= 规范 User Prompt 模板变量 ``{{user_feedback}}``）。
"""

from __future__ import annotations

from .. import constants as C
from .base import BaseAgent


class FeedbackAgent(BaseAgent):
    name = C.AGENT_FEEDBACK
    state = None  # 不参与状态机（契约 §3.1）
    payload_keys = ("user_feedback",)
