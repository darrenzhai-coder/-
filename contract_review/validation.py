"""极简 JSON Schema 校验器（仅依赖标准库）。

为什么不用 jsonschema 包：交付环境不保证可安装第三方依赖（AC-32 要求开箱可跑）。
本校验器覆盖规范用到的全部关键字：type / required / properties / items /
enum / minimum / maximum / minItems / additionalProperties。

与 JSON Schema 的一处有意差异：**required 只要求"键存在"**，允许值为 null。
因为规范要求"字段缺失填 null 并标注未识别"，把 null 判为错误会与规范冲突；
"null 必须同时登记在 missing_fields" 由 quality.py 作为业务规则单独校验。
"""

from __future__ import annotations

from typing import Any, Dict, List

_SCALAR_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    py_type = _SCALAR_TYPES.get(expected)
    if py_type is None:
        return True  # 未知类型名不拦截，避免校验器自身成为故障源
    return isinstance(value, py_type)


def _describe(value: Any) -> str:
    return "null" if value is None else type(value).__name__


def validate(instance: Any, schema: Dict[str, Any], path: str = "$") -> List[str]:
    """返回错误信息列表，空列表表示通过。"""
    errors: List[str] = []
    _validate(instance, schema, path, errors)
    return errors


def _validate(instance: Any, schema: Any, path: str, errors: List[str]) -> None:
    if not isinstance(schema, dict):
        return

    declared = schema.get("type")
    if declared is not None:
        allowed = [declared] if isinstance(declared, str) else list(declared)
        if not any(_type_ok(instance, t) for t in allowed):
            errors.append(
                f"{path}: 类型应为 {'/'.join(allowed)}，实际为 {_describe(instance)}"
            )
            return

    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: 取值 {instance!r} 不在允许枚举 {schema['enum']} 内")

    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: 取值应为 {schema['const']!r}，实际为 {instance!r}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: 取值 {instance} 小于下限 {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: 取值 {instance} 大于上限 {schema['maximum']}")

    if isinstance(instance, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}.{key}: 缺少必填字段")
        for key, sub_schema in properties.items():
            if key in instance:
                _validate(instance[key], sub_schema, f"{path}.{key}", errors)
        if schema.get("additionalProperties") is False:
            for key in instance:
                if key not in properties:
                    errors.append(f"{path}.{key}: 出现未定义字段")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: 数组长度 {len(instance)} 小于下限 {schema['minItems']}")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: 数组长度 {len(instance)} 大于上限 {schema['maxItems']}")
        item_schema = schema.get("items")
        if item_schema is not None:
            for index, item in enumerate(instance):
                _validate(item, item_schema, f"{path}[{index}]", errors)


def is_valid(instance: Any, schema: Dict[str, Any]) -> bool:
    return not validate(instance, schema)
