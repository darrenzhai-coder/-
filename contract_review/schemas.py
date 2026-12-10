"""各 Agent 的输出 Schema（AC-3 / AC-4 / AC-5 / AC-6）。

每个 Agent 的 `output` 字段都有一份显式 Schema，供：
1. 质量校验 Agent 检查"必填字段是否完整"（AC-23）；
2. 离线规则引擎与真实 LLM 输出走同一套校验（同一标准，不因模式而异）。

Schema 中出现的枚举全部引用 constants，避免枚举漂移。
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List

from . import constants as C

# --------------------------------------------------------------------------
# 基础片段
# --------------------------------------------------------------------------
STRING = {"type": "string"}
STRING_OR_NULL = {"type": ["string", "null"]}
NUMBER_01 = {"type": "number", "minimum": 0.0, "maximum": 1.0}

# errors / warnings 允许字符串或结构化对象（规范未限定元素类型）
MESSAGE_ARRAY = {"type": "array", "items": {"type": ["string", "object"]}}

ENVELOPE_BASE: Dict[str, Any] = {
    "type": "object",
    "required": ["agent_name", "status", "confidence", "output", "errors", "warnings"],
    "properties": {
        "agent_name": STRING,
        "prompt_version": STRING,
        "status": {"type": "string", "enum": list(C.STATUS_ENUM)},
        "confidence": NUMBER_01,
        "output": {"type": "object"},
        "errors": MESSAGE_ARRAY,
        "warnings": MESSAGE_ARRAY,
        # 运行元数据（超时、重试、耗时）——规范允许扩展，不影响六字段要求
        "meta": {"type": "object"},
    },
}

# 关键要素条目：值 + 原文位置 + 置信度（AC-18）
ELEMENT_ENTRY = {
    "type": "object",
    "required": ["value", "position", "confidence"],
    "properties": {
        "value": STRING_OR_NULL,
        "position": STRING_OR_NULL,
        "confidence": NUMBER_01,
        "note": STRING_OR_NULL,  # 用于承载"未识别"标注
    },
}

RISK_ITEM = {
    "type": "object",
    "required": [
        "clause_id",
        "original_text",
        "risk_type",
        "level",
        "reason",
        "legal_basis",
        "suggestion",
        "confidence",
    ],
    "properties": {
        "clause_id": STRING,
        "original_text": STRING,
        "risk_type": {"type": "string", "enum": list(C.RISK_TYPES)},
        "level": {"type": "string", "enum": list(C.RISK_LEVELS)},
        "reason": STRING,
        "legal_basis": STRING,
        "suggestion": STRING,
        "confidence": NUMBER_01,
    },
}

COMPARISON_ITEM = {
    "type": "object",
    "required": [
        "standard_clause_id",
        "name",
        "status",
        "contract_clause",
        "legal_basis",
        "suggestion",
        "confidence",
    ],
    "properties": {
        "standard_clause_id": STRING,
        "name": STRING,
        "status": {"type": "string", "enum": ["一致", "偏离", "缺失"]},
        "contract_clause": STRING_OR_NULL,
        "legal_basis": STRING_OR_NULL,
        "suggestion": STRING_OR_NULL,
        "confidence": NUMBER_01,
    },
}

# --------------------------------------------------------------------------
# 各 Agent 的 output Schema
# --------------------------------------------------------------------------
OUTPUT_SCHEMAS: Dict[str, Dict[str, Any]] = {
    C.AGENT_PARSER: {
        "type": "object",
        "required": ["clauses", "definitions", "parse_issues"],
        "properties": {
            "clauses": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["clause_id", "title", "content", "position", "cross_references"],
                    "properties": {
                        "clause_id": STRING,
                        "title": STRING_OR_NULL,
                        "content": STRING,
                        "position": STRING_OR_NULL,
                        "cross_references": {"type": "array", "items": STRING},
                    },
                },
            },
            "definitions": {"type": "object"},
            "parse_issues": {"type": "array", "items": {"type": ["string", "object"]}},
            "anomaly": {"type": "boolean"},  # 解析异常标记（AC-15）
        },
    },
    C.AGENT_OCR: {
        "type": "object",
        "required": ["cleaned_text", "seals", "signatures", "dates"],
        "properties": {
            "cleaned_text": STRING,
            "seals": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["type", "position", "content"],
                    "properties": {
                        "type": STRING,
                        "position": STRING_OR_NULL,
                        "content": STRING_OR_NULL,
                        "confidence": NUMBER_01,
                    },
                },
            },
            "signatures": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["type", "position", "content"],
                    "properties": {
                        "type": STRING,
                        "position": STRING_OR_NULL,
                        "content": STRING_OR_NULL,
                        "confidence": NUMBER_01,
                    },
                },
            },
            "dates": {"type": "array", "items": STRING},
            "corrections": {"type": "array", "items": {"type": ["string", "object"]}},
        },
    },
    C.AGENT_CLASSIFIER: {
        "type": "object",
        "required": ["contract_type", "candidates", "evidence", "uncertain"],
        "properties": {
            "contract_type": {
                "type": "string",
                "enum": list(C.CONTRACT_TYPES) + [C.CONTRACT_TYPE_UNKNOWN],
            },
            "candidates": {"type": "array", "items": STRING},
            "evidence": {"type": "array", "items": STRING},
            "uncertain": {"type": "boolean"},
        },
    },
    C.AGENT_EXTRACTOR: {
        "type": "object",
        "required": [
            "parties",
            "sign_date",
            "amount",
            "performance_period",
            "dispute_resolution",
            "missing_fields",
        ],
        "properties": {
            "parties": {
                "type": "object",
                "required": ["party_a", "party_b"],
                "properties": {
                    "party_a": {"type": ["object", "null"], "properties": ELEMENT_ENTRY["properties"]},
                    "party_b": {"type": ["object", "null"], "properties": ELEMENT_ENTRY["properties"]},
                },
            },
            "sign_date": {"type": ["object", "null"], "properties": ELEMENT_ENTRY["properties"]},
            "amount": {"type": ["object", "null"], "properties": ELEMENT_ENTRY["properties"]},
            "performance_period": {"type": ["object", "null"], "properties": ELEMENT_ENTRY["properties"]},
            "dispute_resolution": {"type": ["object", "null"], "properties": ELEMENT_ENTRY["properties"]},
            "missing_fields": {"type": "array", "items": STRING},
        },
    },
    C.AGENT_RISK: {
        "type": "object",
        "required": ["risks", "risk_summary"],
        "properties": {
            "risks": {"type": "array", "items": RISK_ITEM},
            "risk_summary": {
                "type": "object",
                "required": ["high", "medium", "low"],
                "properties": {
                    "high": {"type": "integer", "minimum": 0},
                    "medium": {"type": "integer", "minimum": 0},
                    "low": {"type": "integer", "minimum": 0},
                },
            },
        },
    },
    C.AGENT_COMPARATOR: {
        "type": "object",
        "required": ["comparisons", "missing_count", "deviated_count"],
        "properties": {
            "comparisons": {"type": "array", "items": COMPARISON_ITEM},
            "missing_count": {"type": "integer", "minimum": 0},
            "deviated_count": {"type": "integer", "minimum": 0},
        },
    },
    C.AGENT_COMPLIANCE: {
        "type": "object",
        "required": ["compliance_issues", "overall_compliance", "risk_alert"],
        "properties": {
            "compliance_issues": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["clause_id", "issue", "legal_basis", "suggestion"],
                    "properties": {
                        "clause_id": STRING,
                        "issue": STRING,
                        "legal_basis": STRING,
                        "suggestion": STRING,
                        "dimension": STRING_OR_NULL,  # 数据隐私/反垄断/反腐败/行业规范/企业制度
                        "severity": {"type": ["string", "null"], "enum": ["高", "中", "低", None]},
                    },
                },
            },
            "overall_compliance": STRING,
            "risk_alert": STRING,
        },
    },
    # 规范要求报告生成 Agent 输出 Markdown/HTML；为满足 AC-3（纯 JSON），
    # 正文作为 JSON 字段承载，由流水线落盘为 .md/.html。此适配在文档中显式说明。
    C.AGENT_REPORTER: {
        "type": "object",
        "required": ["report_markdown", "sections", "report_html"],
        "properties": {
            "report_markdown": STRING,
            "report_html": STRING,
            "sections": {"type": "array", "items": STRING},
            "statistics": {"type": "object"},
        },
    },
    C.AGENT_VALIDATOR: {
        "type": "object",
        "required": ["pass", "issues", "next_action", "deterministic_checks"],
        "properties": {
            "pass": {"type": "boolean"},
            "issues": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["agent", "issue", "suggestion"],
                    "properties": {
                        "agent": STRING,
                        "issue": STRING,
                        "suggestion": STRING,
                        "severity": {"type": ["string", "null"], "enum": ["高", "中", "低", None]},
                        "check_id": STRING_OR_NULL,
                    },
                },
            },
            "next_action": STRING,
            "deterministic_checks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["check_id", "name", "passed"],
                    "properties": {
                        "check_id": STRING,
                        "name": STRING,
                        "passed": {"type": "boolean"},
                        "detail": STRING_OR_NULL,
                    },
                },
            },
        },
    },
    C.AGENT_REVISER: {
        "type": "object",
        "required": [
            "clause_id",
            "original_text",
            "modified_text",
            "reason",
            "conflicts",
            "version",
            "need_clarification",
        ],
        "properties": {
            "clause_id": STRING_OR_NULL,
            "original_text": STRING_OR_NULL,
            "modified_text": STRING_OR_NULL,
            "reason": STRING,
            "conflicts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "clause_id": STRING,
                        "description": STRING,
                        "alternative": STRING_OR_NULL,
                    },
                },
            },
            "version": {"type": "integer", "minimum": 1},
            "need_clarification": {"type": "boolean"},
            "rollback_to": {"type": ["integer", "null"]},
        },
    },
    C.AGENT_FEEDBACK: {
        "type": "object",
        "required": ["feedback_summary", "error_patterns", "rule_updates", "need_human_review"],
        "properties": {
            "feedback_summary": {
                "type": "object",
                "required": ["total", "correct", "wrong"],
                "properties": {
                    "total": {"type": "integer", "minimum": 0},
                    "correct": {"type": "integer", "minimum": 0},
                    "wrong": {"type": "integer", "minimum": 0},
                },
            },
            "error_patterns": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["risk_type", "issue", "suggestion", "confidence"],
                    "properties": {
                        "risk_type": STRING,
                        "issue": {"type": "string", "enum": ["漏报", "误报", "等级错误", "建议不合适"]},
                        "suggestion": STRING,
                        "confidence": NUMBER_01,
                    },
                },
            },
            "rule_updates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["risk_type", "new_keywords", "version"],
                    "properties": {
                        "risk_type": STRING,
                        "new_keywords": {"type": "array", "items": STRING},
                        "version": STRING,
                        "effect": STRING_OR_NULL,
                    },
                },
            },
            "need_human_review": {"type": "boolean"},
        },
    },
}


def envelope_schema(agent_name: str) -> Dict[str, Any]:
    """返回带具体 output Schema 的 envelope Schema。"""
    schema = copy.deepcopy(ENVELOPE_BASE)
    output_schema = OUTPUT_SCHEMAS.get(agent_name)
    if output_schema is None:
        raise KeyError(f"未定义 output Schema 的 Agent：{agent_name}")
    schema["properties"]["output"] = output_schema
    schema["properties"]["agent_name"] = {"type": "string", "const": agent_name}
    return schema


def validate_envelope(agent_name: str, envelope: Dict[str, Any]) -> List[str]:
    from .validation import validate

    return validate(envelope, envelope_schema(agent_name))


def empty_envelope(agent_name: str, prompt_version: str = "v1.0") -> Dict[str, Any]:
    return {
        "agent_name": agent_name,
        "prompt_version": prompt_version,
        "status": C.STATUS_FAILED,
        "confidence": 0.0,
        "output": {},
        "errors": [],
        "warnings": [],
    }
