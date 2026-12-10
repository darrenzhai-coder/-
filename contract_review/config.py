"""运行配置（AC-11 / AC-12 / AC-28 / AC-30）。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, Optional


@dataclass
class Config:
    # --- 模型接入（AC-28：OpenAI 兼容接口） --------------------------------
    model: str = field(default_factory=lambda: os.environ.get("CONTRACT_LLM_MODEL", "deepseek-chat"))
    base_url: str = field(
        default_factory=lambda: os.environ.get(
            "CONTRACT_LLM_BASE_URL", os.environ.get("OPENAI_BASE_URL", "https://api.deepseek.com/v1")
        )
    )
    api_key: Optional[str] = field(
        default_factory=lambda: os.environ.get("CONTRACT_LLM_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
    )
    temperature: float = 0.2          # AC-28：0.1-0.3
    max_tokens: int = 3000
    force_json: bool = True           # AC-28：response_format={"type":"json_object"}
    offline: bool = False             # True 时强制使用离线规则引擎

    # --- 状态机（AC-12） ---------------------------------------------------
    agent_timeout: float = 60.0       # 每个 Agent 调用超时 60 秒
    timeout_retries: int = 1          # 超时后重试 1 次
    redo_max_retries: int = 2         # 质量校验打回最多重试 2 次（AC-10）
    parallel: bool = True             # 分类/抽取/风险/比对并行（AC-11）
    max_workers: int = 4

    # --- 流程开关（AC-30） -------------------------------------------------
    enable_ocr: str = "auto"          # auto | always | never
    enable_compliance: bool = True    # 合规审查默认启用
    enable_feedback: bool = False     # 反馈学习默认不进入主流程，由 CLI 单独触发

    # --- 提示词版本（AC-7） ------------------------------------------------
    prompt_versions: Dict[str, str] = field(default_factory=dict)  # agent_name -> version
    default_prompt_version: str = "v1.1"

    # --- 输出 -------------------------------------------------------------
    report_formats: tuple = ("md", "html")

    def is_offline(self) -> bool:
        return self.offline or not self.api_key

    def mode_label(self) -> str:
        return "离线规则引擎模式（非 LLM）" if self.is_offline() else f"LLM 模式（{self.model}）"

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        if data.get("api_key"):
            data["api_key"] = "***已设置***"
        return data

    def version_for(self, agent_name: str) -> str:
        return self.prompt_versions.get(agent_name, self.default_prompt_version)
