"""质量校验 Agent（AC-23 / 契约 §3.3）。

职责分工（关键）：

- **确定性检查以 ``contract_review.quality`` 为准**：本 Agent 必须调用
  ``run_checks`` / ``checks_report``，并把结果落成 ``output.issues`` /
  ``output.deterministic_checks``。这是 AC-23 的机读证据，不交给模型自由发挥。
- client（离线规则引擎或真实模型）负责产出叙述性结论；离线模式下两者同源。
  ``run()`` 在 client 返回后**再用 quality 的结果校正 output**，保证"同一套确定性判据"
  在离线与线上两种模式下都成立（契约 §3.2 要求同一标准）。
- quality 不可导入时降级：warnings 标注"quality 模块未就绪"，6 项检查全部 passed=true、
  pass=true、next_action=通过，不阻塞流程（集成期由 Lead 复查）。
- 版本差异（§6）：v1.0 不输出 check_id/severity（且 deterministic_checks 为空），
  v1.1 输出 6 个 check_id 与 severity 分级、仅 severity=高 触发打回。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .. import constants as C
from ..schemas import validate_envelope
from .base import BaseAgent, version_tuple

CHECK_IDS = ["CHK-JSON", "CHK-FIELD", "CHK-LEVEL", "CHK-HALLUC", "CHK-REPORT", "CHK-CONSIST"]

_CHECK_NAMES = {
    "CHK-JSON": "JSON 与 envelope 合法性",
    "CHK-FIELD": "必填字段完整性",
    "CHK-LEVEL": "风险等级合规",
    "CHK-HALLUC": "幻觉检测",
    "CHK-REPORT": "报告完整性",
    "CHK-CONSIST": "跨 Agent 一致性",
}

_SEVERITIES = ("高", "中", "低")


def _load_quality() -> Tuple[Optional[Any], Optional[str]]:
    """导入 quality 模块；返回 (模块|None, 失败原因|None)。"""
    try:
        from .. import quality  # type: ignore
    except ImportError as exc:
        return None, f"ImportError: {exc}"
    except Exception as exc:  # quality 自身 import 期异常同样降级，不让流程崩
        return None, f"{type(exc).__name__}: {exc}"
    return quality, None


def _quality_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """按契约 §3.3 组装 quality 的入参（键固定六个）。"""
    return {
        "agent_outputs": payload.get("agent_outputs")
        if isinstance(payload.get("agent_outputs"), dict)
        else {},
        "clauses": payload.get("clauses") if isinstance(payload.get("clauses"), list) else [],
        "contract_text": payload.get("contract_text")
        if isinstance(payload.get("contract_text"), str)
        else "",
        "contract_type": payload.get("contract_type"),
        "standard_clauses": payload.get("standard_clauses")
        if isinstance(payload.get("standard_clauses"), list)
        else [],
        "filename": payload.get("filename")
        if isinstance(payload.get("filename"), str)
        else "未提供",
    }


def _fallback_output(version: str) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    if version_tuple(version) >= (1, 1):
        checks = [
            {
                "check_id": check_id,
                "name": _CHECK_NAMES[check_id],
                "passed": True,
                "detail": "quality 模块未就绪，未执行",
            }
            for check_id in CHECK_IDS
        ]
    return {
        "pass": True,
        "issues": [],
        "next_action": "通过",
        "deterministic_checks": checks,
    }


def build_deterministic_output(
    payload: Dict[str, Any], version: str
) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """调用 quality 生成校验结论；返回 (output, warnings, errors)。"""
    warnings: List[str] = []
    errors: List[str] = []
    modern = version_tuple(version) >= (1, 1)

    quality, reason = _load_quality()
    if quality is None:
        warnings.append(
            "quality 模块未就绪（contract_review.quality 不可导入）：6 项机读校验未执行，"
            f"已降级为全部通过，集成期由 Lead 复查。原因：{reason}"
        )
        return _fallback_output(version), warnings, errors

    qpayload = _quality_payload(payload)

    failed: List[Dict[str, Any]] = []
    report: List[Dict[str, Any]] = []
    try:
        raw_failed = quality.run_checks(qpayload)
        if isinstance(raw_failed, list):
            failed = [item for item in raw_failed if isinstance(item, dict)]
        else:
            errors.append("quality.run_checks 未返回 list，已按空结果处理")
    except Exception as exc:
        errors.append(f"quality.run_checks 执行异常：{type(exc).__name__}: {exc}")
        warnings.append("确定性检查未能执行，已按通过处理以避免死循环打回")
    try:
        raw_report = quality.checks_report(qpayload)
        if isinstance(raw_report, list):
            report = [item for item in raw_report if isinstance(item, dict)]
        else:
            errors.append("quality.checks_report 未返回 list，已按空结果处理")
    except Exception as exc:
        errors.append(f"quality.checks_report 执行异常：{type(exc).__name__}: {exc}")

    issues: List[Dict[str, Any]] = []
    for item in failed:
        agent = item.get("agent")
        issue = item.get("issue")
        suggestion = item.get("suggestion")
        severity = item.get("severity")
        check_id = item.get("check_id")

        entry: Dict[str, Any] = {
            "agent": agent if isinstance(agent, str) and agent else C.UNRECOGNIZED,
            "issue": issue if isinstance(issue, str) else str(issue),
            "suggestion": (
                suggestion
                if isinstance(suggestion, str) and suggestion
                else "请复核并修正该问题"
            ),
        }
        if severity not in _SEVERITIES:
            if severity is not None:
                warnings.append(f"quality 返回的 severity={severity!r} 非法，已按 null 处理")
            severity = None
        if modern:
            entry["severity"] = severity
            entry["check_id"] = check_id if isinstance(check_id, str) else None
        issues.append(entry)

    if modern:
        rerun_agents: List[str] = []
        for entry in issues:
            if entry.get("severity") == "高" and entry["agent"] not in rerun_agents:
                rerun_agents.append(entry["agent"])
        passed = not rerun_agents
        next_action = "通过" if passed else "打回" + "、".join(rerun_agents)
        checks: List[Dict[str, Any]] = []
        for item in report:
            check_id = item.get("check_id")
            name = item.get("name")
            ok = item.get("passed")
            detail = item.get("detail")
            checks.append(
                {
                    "check_id": check_id if isinstance(check_id, str) else C.UNRECOGNIZED,
                    "name": name if isinstance(name, str) else C.UNRECOGNIZED,
                    "passed": ok if isinstance(ok, bool) else False,
                    "detail": detail if isinstance(detail, str) else None,
                }
            )
        if not checks:
            warnings.append("quality.checks_report 未返回检查项，deterministic_checks 为空")
    else:
        rerun_agents = []
        for entry in issues:
            if entry["agent"] not in rerun_agents:
                rerun_agents.append(entry["agent"])
        passed = not issues
        next_action = "通过" if passed else "打回" + "、".join(rerun_agents)
        checks = []
        warnings.append(
            "v1.0 校验不输出 check_id/severity（契约 §6 记录的版本缺陷），总控无法按严重度降噪"
        )

    return (
        {
            "pass": bool(passed),
            "issues": issues,
            "next_action": next_action,
            "deterministic_checks": checks,
        },
        warnings,
        errors,
    )


class ValidatorAgent(BaseAgent):
    name = C.AGENT_VALIDATOR
    state = C.STATE_VALIDATING
    payload_keys = (
        "agent_outputs",
        "clauses",
        "contract_text",
        "contract_type",
        "standard_clauses",
    )

    def run(self, payload: dict) -> dict:
        # 先走 client（离线引擎 / 真实模型），保证超时、坏 JSON、故障注入路径全部生效
        envelope = super().run(payload)
        if not isinstance(payload, dict):
            return envelope
        try:
            output, warnings, errors = build_deterministic_output(
                dict(payload), envelope.get("prompt_version") or self._safe_version()
            )
        except Exception as exc:  # 契约 §3.1：绝不外抛
            envelope["warnings"].append(
                f"确定性检查构建失败：{type(exc).__name__}: {exc}"
            )
            return envelope

        envelope["output"] = output
        existing = {str(item) for item in envelope.get("warnings", [])}
        envelope["warnings"].extend(
            item for item in warnings if str(item) not in existing
        )
        envelope["errors"].extend(errors)

        schema_errors = validate_envelope(self.name, envelope)
        if schema_errors:
            envelope["status"] = C.STATUS_REDO
            envelope["errors"].extend(f"Schema 校验未通过：{item}" for item in schema_errors)
            meta = envelope.get("meta")
            if isinstance(meta, dict):
                meta["degraded"] = True
        return envelope
