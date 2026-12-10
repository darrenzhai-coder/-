"""BaseAgent：11 个子 Agent 的统一执行骨架（接口契约 §3.1）。

职责全部集中在基类，子类只声明 ``name`` / ``state`` / ``payload_keys``：

1. 取 ``PromptSpec``：版本回落必须产生 warning，不静默失败（AC-7）；
2. ``render_user_prompt`` 渲染 User Prompt，模板变量缺失即报错（status=失败，AC-27）；
3. 调用 ``client.generate``：``timeout=config.agent_timeout``，
   ``LLMTimeout`` 按 ``config.timeout_retries`` 重试（AC-12）；
4. ``parse_json_loose`` 解析响应（AC-13）：失败时追加"只输出 JSON"修复提示重试一次，
   仍失败 → status=失败；
5. ``validate_envelope`` 校验：未通过 → status=需重做，并把 schema 错误逐条写入 errors（AC-3/4/5）；
6. 组装统一 envelope：六字段 + ``prompt_version`` + ``meta``。

硬性纪律：

- ``run()`` **绝不向上抛异常**，任何异常都转成 ``status=失败`` 的 envelope；
- 不读文件、不使用随机数、不取当前时间：``meta.duration`` 只来自 client 返回的耗时，
  需要时间信息时一律从 payload / ``context["audit_time"]`` 取，缺省固定为 ``"未提供"``。

命名铁律（裁决 D-1）：**模板变量名 = payload 键名**。FEEDBACK 的 payload 键是
``user_feedback``（契约 §4），与 ``{{user_feedback}}`` 一致，因此这里不做任何别名兜底——
一旦出现变量缺失就是真缺失，直接报错，不允许猜。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .. import constants as C
from ..config import Config
from ..json_utils import parse_json_loose
from ..llm import BaseClient, LLMError, LLMTimeout
from ..prompts import PromptSpec, get_prompt, render_user_prompt
from ..schemas import validate_envelope

# 模板变量名 -> payload 键名：按裁决 D-1，二者必须一致，别名表恒为空。
# 保留常量是为了让"不得引入未登记别名"这条纪律可被测试断言（tests 可断言 TEMPLATE_ALIASES == {}）。
TEMPLATE_ALIASES: Dict[str, str] = {}

_JSON_REPAIR_INSTRUCTION = (
    "\n\n上一次输出无法解析为合法 JSON。请重新输出："
    "只输出一个 JSON 对象，不要任何解释性文字，不要 Markdown 代码围栏，不要尾随逗号。"
)

# 结构化上下文里"算得上输入"的键；一个都没有时 dispatch 才启用 user_prompt 兜底
INPUT_KEYS = (
    "contract_text",
    "clauses",
    "ocr_text",
    "agent_outputs",
    "user_feedback",
    "user_request",
    "standard_clauses",
    "elements",
    "comparisons",
    "risks",
    "compliance",
    "contract_info",
    "contract_type",
    "version",
    "suggestions",
)


def version_tuple(version: Any) -> Tuple[int, int]:
    """把 ``"v1.1"`` 这类版本号解析为 ``(1, 1)``，供 §6 版本差异分支使用。

    只比较前两段；非数字段按 0 处理，保证任何输入都不会抛异常。
    """
    text = str(version or "").strip().lstrip("vV")
    parts: List[int] = []
    for piece in text.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 2:
        parts.append(0)
    return (parts[0], parts[1])


class BaseAgent:
    """子 Agent 基类。子类只需声明 name / state / payload_keys。"""
    name: str = ""
    state: Optional[str] = None
    payload_keys: Tuple[str, ...] = ()

    def __init__(self, client: BaseClient, config: Config) -> None:
        self.client = client
        self.config = config

    # ------------------------------------------------------------------ 对外
    def run(self, payload: dict) -> dict:
        """执行一次，返回**已通过 validate_envelope 的 envelope dict**（除非 schema 不通过）。"""
        try:
            if not isinstance(payload, dict):
                return self._envelope(
                    prompt_version=self._safe_version(),
                    status=C.STATUS_FAILED,
                    confidence=0.0,
                    output={},
                    errors=[f"payload 必须是 dict，实际为 {type(payload).__name__}"],
                    warnings=[],
                    meta=self._meta(0, 0.0, None, False, True),
                )
            return self._run(dict(payload))
        except Exception as exc:  # 契约 §3.1：绝不向上抛异常
            return self._envelope(
                prompt_version=self._safe_version(),
                status=C.STATUS_FAILED,
                confidence=0.0,
                output={},
                errors=[f"未捕获异常：{type(exc).__name__}: {exc}"],
                warnings=[],
                meta=self._meta(0, 0.0, None, False, True),
            )

    # ------------------------------------------------------------------ 主流程
    def _run(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        warnings: List[str] = []

        spec, fallback_warning = self._resolve_spec()
        if fallback_warning:
            warnings.append(fallback_warning)

        variables, alias_warnings = self._render_variables(payload)
        warnings.extend(alias_warnings)

        user_prompt, missing = render_user_prompt(spec, variables)
        if missing:
            return self._envelope(
                prompt_version=spec.version,
                status=C.STATUS_FAILED,
                confidence=0.0,
                output={},
                errors=[
                    "User Prompt 模板变量缺失："
                    f"{missing}（payload 现有键：{sorted(payload)}）"
                ],
                warnings=warnings,
                meta=self._meta(0, 0.0, None, False, True),
            )

        absent = [key for key in self.payload_keys if key not in payload]
        if absent:
            warnings.append(f"payload 缺少声明的键：{absent}（模板未引用则不影响执行）")

        context = self._build_context(payload)

        attempts = 0
        timed_out = False
        degraded = False

        result, used, hit_timeout, error = self._call(spec, user_prompt, context, warnings)
        attempts += used
        timed_out = timed_out or hit_timeout
        if result is None:
            return self._envelope(
                prompt_version=spec.version,
                status=C.STATUS_FAILED,
                confidence=0.0,
                output={},
                errors=[error or "模型调用失败"],
                warnings=warnings,
                meta=self._meta(attempts, 0.0, None, timed_out, True),
            )

        duration = float(getattr(result, "duration", 0.0) or 0.0)
        backend = getattr(result, "backend", None)
        warnings.extend(self._as_text_list(getattr(result, "warnings", None)))

        parsed, repairs, parse_error = self._parse_text(getattr(result, "text", ""))
        if parsed is None:
            warnings.append(f"JSON 解析失败（{parse_error}），追加修复提示重试一次")
            degraded = True
            retry_result, used, hit_timeout, error = self._call(
                spec, user_prompt + _JSON_REPAIR_INSTRUCTION, context, warnings
            )
            attempts += used
            timed_out = timed_out or hit_timeout
            if retry_result is None:
                return self._envelope(
                    prompt_version=spec.version,
                    status=C.STATUS_FAILED,
                    confidence=0.0,
                    output={},
                    errors=[f"JSON 解析失败后重试仍失败：{error or '模型调用失败'}"],
                    warnings=warnings,
                    meta=self._meta(attempts, duration, backend, timed_out, True),
                )
            duration += float(getattr(retry_result, "duration", 0.0) or 0.0)
            backend = getattr(retry_result, "backend", backend)
            warnings.extend(self._as_text_list(getattr(retry_result, "warnings", None)))
            parsed, repairs2, parse_error = self._parse_text(
                getattr(retry_result, "text", "")
            )
            repairs = repairs + repairs2
            if parsed is None:
                return self._envelope(
                    prompt_version=spec.version,
                    status=C.STATUS_FAILED,
                    confidence=0.0,
                    output={},
                    errors=[f"JSON 解析失败（已重试一次）：{parse_error}"],
                    warnings=warnings,
                    meta=self._meta(attempts, duration, backend, timed_out, True),
                )

        if repairs:
            warnings.extend(f"JSON 修复：{item}" for item in repairs)
            degraded = True

        if not isinstance(parsed, dict):
            return self._envelope(
                prompt_version=spec.version,
                status=C.STATUS_FAILED,
                confidence=0.0,
                output={},
                errors=[f"响应顶层不是 JSON 对象，而是 {type(parsed).__name__}"],
                warnings=warnings,
                meta=self._meta(attempts, duration, backend, timed_out, True),
            )

        envelope = self._build_envelope(spec.version, parsed, warnings)
        schema_errors = validate_envelope(self.name, envelope)
        if schema_errors:
            envelope["status"] = C.STATUS_REDO
            envelope["errors"].extend(f"Schema 校验未通过：{item}" for item in schema_errors)
            degraded = True

        envelope["meta"] = self._meta(
            attempts,
            duration,
            backend,
            timed_out,
            degraded or envelope["status"] != C.STATUS_OK,
        )
        return envelope

    # ------------------------------------------------------------------ 调用
    def _call(
        self,
        spec: PromptSpec,
        user_prompt: str,
        context: Dict[str, Any],
        warnings: List[str],
    ) -> Tuple[Optional[Any], int, bool, Optional[str]]:
        """执行一次模型调用；返回 (LLMResult|None, attempts, timed_out, error)。"""
        attempts = 0
        timed_out = False
        allowed = max(0, int(self.config.timeout_retries))
        while True:
            try:
                result = self.client.generate(
                    spec.system_prompt,
                    user_prompt,
                    agent_name=self.name,
                    prompt_version=spec.version,
                    context=context,
                    temperature=spec.temperature,
                    max_tokens=spec.max_tokens,
                    json_mode=True,
                    timeout=self.config.agent_timeout,
                )
                attempts += 1
                return result, attempts, timed_out, None
            except LLMTimeout as exc:
                attempts += 1
                timed_out = True
                if allowed > 0:
                    allowed -= 1
                    warnings.append(f"模型调用超时，按 timeout_retries 重试：{exc}")
                    continue
                return None, attempts, timed_out, f"模型调用超时（共 {attempts} 次尝试）：{exc}"
            except LLMError as exc:
                attempts += 1
                return None, attempts, timed_out, f"模型调用失败：{exc}"
            except Exception as exc:  # 未知异常同样不得外抛
                attempts += 1
                return (
                    None,
                    attempts,
                    timed_out,
                    f"模型调用异常：{type(exc).__name__}: {exc}",
                )

    # ------------------------------------------------------------------ 组装
    def _resolve_spec(self) -> Tuple[PromptSpec, Optional[str]]:
        return get_prompt(self.name, self.config.version_for(self.name))

    def _safe_version(self) -> str:
        try:
            spec, _ = self._resolve_spec()
            return spec.version
        except Exception:
            return self.config.version_for(self.name)

    def _render_variables(
        self, payload: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], List[str]]:
        """payload -> 模板变量（裁决 D-1：模板变量名 = payload 键名，不做别名猜测）。"""
        variables: Dict[str, Any] = dict(payload)
        warnings: List[str] = []
        for variable, key in TEMPLATE_ALIASES.items():
            if variable not in variables and key in payload:
                variables[variable] = payload[key]
                warnings.append(f"使用已登记模板变量别名：{variable} <- payload[{key!r}]")
        return variables, warnings

    def _build_context(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """交给 client/离线引擎的结构化上下文；时间一律从 audit_time 取（缺省"未提供"）。"""
        context: Dict[str, Any] = dict(payload)
        info = payload.get("contract_info")
        info = info if isinstance(info, dict) else {}
        if not context.get("audit_time"):
            context["audit_time"] = info.get("audit_time") or "未提供"
        if not context.get("filename"):
            context["filename"] = info.get("filename") or "未提供"
        return context

    def _build_envelope(
        self, prompt_version: str, parsed: Dict[str, Any], warnings: List[str]
    ) -> Dict[str, Any]:
        extra: List[str] = []

        status = parsed.get("status")
        if status not in C.STATUS_ENUM:
            if status is not None:
                extra.append(f"响应 status={status!r} 非法，已按成功处理")
            status = C.STATUS_OK

        confidence = parsed.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            if confidence is not None:
                extra.append(
                    f"响应 confidence={confidence!r} 不是 0-1 数值，已按 0.0 处理"
                )
            confidence = 0.0
        confidence = float(min(1.0, max(0.0, float(confidence))))

        output = parsed.get("output")
        if not isinstance(output, dict):
            extra.append("响应 output 不是 JSON 对象，已置为空对象（将触发 Schema 需重做）")
            output = {}

        env_errors = self._as_message_list(parsed.get("errors"), "errors", extra)
        env_warnings = self._as_message_list(parsed.get("warnings"), "warnings", extra)

        return {
            "agent_name": self.name,
            "prompt_version": prompt_version,
            "status": status,
            "confidence": confidence,
            "output": output,
            "errors": env_errors,
            "warnings": extra + warnings + env_warnings,
        }

    def _envelope(
        self,
        *,
        prompt_version: str,
        status: str,
        confidence: float,
        output: Dict[str, Any],
        errors: List[Any],
        warnings: List[Any],
        meta: Dict[str, Any],
    ) -> Dict[str, Any]:
        return {
            "agent_name": self.name,
            "prompt_version": prompt_version,
            "status": status,
            "confidence": float(min(1.0, max(0.0, confidence))),
            "output": output,
            "errors": list(errors),
            "warnings": list(warnings),
            "meta": dict(meta),
        }

    # ------------------------------------------------------------------ 工具
    @staticmethod
    def _parse_text(text: Any) -> Tuple[Optional[Any], List[str], Optional[str]]:
        try:
            obj, repairs = parse_json_loose(text if isinstance(text, str) else "")
            return obj, list(repairs or []), None
        except ValueError as exc:
            return None, [], str(exc)
        except Exception as exc:  # parse_json_loose 的未知异常同样不得外抛
            return None, [], f"{type(exc).__name__}: {exc}"

    @staticmethod
    def _as_text_list(value: Any) -> List[str]:
        if not isinstance(value, (list, tuple)):
            return []
        return [item for item in value if isinstance(item, str)]

    @staticmethod
    def _as_message_list(value: Any, label: str, extra: List[str]) -> List[Any]:
        """errors/warnings 允许 string 或 object；其他类型转字符串并记录。"""
        if value is None:
            return []
        if not isinstance(value, (list, tuple)):
            extra.append(f"响应 {label} 不是数组，已忽略")
            return []
        result: List[Any] = []
        for item in value:
            if isinstance(item, (str, dict)):
                result.append(item)
            else:
                extra.append(f"响应 {label} 中的 {item!r} 不是 string/object，已转为字符串")
                result.append(str(item))
        return result

    def _meta(
        self,
        attempts: int,
        duration: float,
        backend: Optional[str],
        timed_out: bool,
        degraded: bool,
    ) -> Dict[str, Any]:
        return {
            "duration": round(float(duration), 6),
            "attempts": int(attempts),
            "backend": backend if isinstance(backend, str) else self.config.mode_label(),
            "timed_out": bool(timed_out),
            "degraded": bool(degraded),
        }
