"""导出标准 JSON Schema（供嵌入 Prompt、外部校验与接口对接使用）。

背景：评审意见清单第「提示词-2」条指出"JSON Schema 仍不够严格、应可嵌入 Prompt 并用代码强制校验"。
本项目的 Schema 已具备类型/必填/枚举/区间/数组长度等约束，并已有零依赖校验器强制校验
（`contract_review/validation.py`，离线与在线同一标准）。本脚本把内部 Schema 导出为标准
JSON Schema 文件，使：
1. Prompt 可直接嵌入完整 Schema（而不是只给字段名示例）；
2. 外部系统（Pydantic / jsonschema / 前端表单生成）可直接消费；
3. 无需为本项目引入第三方运行时依赖。

用法：
    python tools/export_json_schema.py --out schemas
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from contract_review import constants as C  # noqa: E402
from contract_review.schemas import envelope_schema  # noqa: E402


def _to_json_schema(node):
    """内部 Schema 已是 JSON Schema 子集；此处仅把 type 列表里的 null 转成 JSON Schema 惯用写法。"""
    if isinstance(node, dict):
        converted = {}
        for key, value in node.items():
            if key == "type" and isinstance(value, list) and "null" in value:
                remaining = [item for item in value if item != "null"]
                if len(remaining) == 1:
                    converted["type"] = remaining[0]
                    converted["nullable"] = True
                    continue
            converted[key] = _to_json_schema(value)
        return converted
    if isinstance(node, list):
        return [_to_json_schema(item) for item in node]
    return node


def main() -> int:
    parser = argparse.ArgumentParser(description="导出各 Agent 的标准 JSON Schema")
    parser.add_argument("--out", default="schemas", help="输出目录（默认 schemas/）")
    args = parser.parse_args()

    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    index = {"$schema": "https://json-schema.org/draft/2020-12/schema", "agents": {}}

    for agent_name in C.ALL_AGENTS:
        schema = _to_json_schema(envelope_schema(agent_name))
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["title"] = f"{agent_name} 输出 Schema"
        schema["description"] = (
            "统一 envelope：agent_name / status / confidence / output / errors / warnings。"
            "required 只要求键存在，允许值为 null（规范要求缺失填 null 并标注未识别）。"
        )
        filename = agent_name.replace("与", "_").replace("Agent", "") + ".schema.json"
        (out_dir / filename).write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
        index["agents"][agent_name] = {"file": filename, "title": schema["title"]}

    (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[export_json_schema] 已导出 {len(index['agents'])} 个 Agent 的 JSON Schema → {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
