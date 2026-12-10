"""LLM 客户端（AC-28 / AC-32）。

两种后端，对 Agent 层完全同构（同一 `generate()` 签名）：
1. `OpenAICompatibleClient` —— 仅用标准库 urllib 调用 OpenAI Chat Completions 兼容接口，
   支持 `response_format={"type":"json_object"}`，可指向 DeepSeek / 通义 / vLLM / Ollama 等。
   不引入 openai 依赖，保证交付环境开箱可跑。
2. `OfflineEngineClient` —— 离线确定性规则引擎（见 offline_engine.py）。无 API Key 时自动启用。

Agent 只依赖 `generate()`，因此"离线可复现"与"线上真实模型"走同一套 Schema 与校验，
不因模式不同而降低标准。
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .config import Config


class LLMError(RuntimeError):
    """模型调用失败（HTTP 错误、响应结构异常等）。"""


class LLMTimeout(LLMError):
    """模型调用超时（AC-12：超时重试 1 次）。"""


@dataclass
class LLMResult:
    text: str
    attempts: int = 1
    duration: float = 0.0
    backend: str = "unknown"
    warnings: List[str] = field(default_factory=list)


class BaseClient:
    backend = "base"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        agent_name: str,
        prompt_version: str,
        context: Optional[Dict[str, Any]] = None,
        temperature: float = 0.2,
        max_tokens: int = 3000,
        json_mode: bool = True,
        timeout: float = 60.0,
    ) -> LLMResult:
        raise NotImplementedError


class OpenAICompatibleClient(BaseClient):
    """OpenAI Chat Completions 兼容客户端（零第三方依赖）。"""

    backend = "openai-compatible"

    def __init__(self, config: Config):
        self.config = config
        if not config.api_key:
            raise LLMError("缺少 API Key，无法使用在线模型")
        self.endpoint = config.base_url.rstrip("/") + "/chat/completions"

    def _post(self, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read().decode("utf-8")
        except socket.timeout as exc:  # 读超时
            raise LLMTimeout(f"请求超时（{timeout}s）：{exc}") from exc
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="ignore")[:500]
            except Exception:  # pragma: no cover - 读取错误体失败不影响主流程
                pass
            raise LLMError(f"HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            if isinstance(getattr(exc, "reason", None), socket.timeout):
                raise LLMTimeout(f"连接超时（{timeout}s）：{exc}") from exc
            raise LLMError(f"网络错误：{exc}") from exc
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise LLMError(f"响应不是合法 JSON：{body[:300]!r}") from exc

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        agent_name: str,
        prompt_version: str,
        context: Optional[Dict[str, Any]] = None,
        temperature: float = 0.2,
        max_tokens: int = 3000,
        json_mode: bool = True,
        timeout: float = 60.0,
    ) -> LLMResult:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        payload: Dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        warnings: List[str] = []
        started = time.time()
        try:
            data = self._post(payload, timeout)
        except LLMError as exc:
            # 部分兼容服务不支持 response_format：降级去掉该参数重试一次
            if json_mode and "response_format" in str(exc):
                warnings.append("服务端不支持 response_format，已降级为提示词强制 JSON")
                payload.pop("response_format", None)
                data = self._post(payload, timeout)
            else:
                raise

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"响应结构异常：{str(data)[:300]}") from exc

        return LLMResult(
            text=content,
            attempts=1,
            duration=time.time() - started,
            backend=self.backend,
            warnings=warnings,
        )


class OfflineEngineClient(BaseClient):
    """离线确定性规则引擎（AC-32）。"""

    backend = "offline-rule-engine"

    def __init__(self, config: Config):
        from .offline_engine import OfflineEngine

        self.config = config
        self.engine = OfflineEngine()

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        agent_name: str,
        prompt_version: str,
        context: Optional[Dict[str, Any]] = None,
        temperature: float = 0.2,
        max_tokens: int = 3000,
        json_mode: bool = True,
        timeout: float = 60.0,
    ) -> LLMResult:
        started = time.time()
        payload = self.engine.dispatch(
            agent_name=agent_name,
            prompt_version=prompt_version,
            context=context or {},
            user_prompt=user_prompt,
        )
        return LLMResult(
            text=json.dumps(payload, ensure_ascii=False),
            attempts=1,
            duration=time.time() - started,
            backend=self.backend,
        )


def build_client(config: Config) -> BaseClient:
    if config.is_offline():
        return OfflineEngineClient(config)
    return OpenAICompatibleClient(config)
