# 企业标准条款模板（data/templates/）

供 Web `/api/templates`、CLI 与标准条款比对 Agent 使用的**企业侧**标准条款模板。
每份文件是一个 JSON 数组，元素格式与 `data/standard_clauses.json`（契约 §5.1）**逐字一致**：

```json
{"standard_clause_id": "TPL-COM-01", "name": "合同主体与标的", "required": true,
 "standard_text": "……", "keywords": ["甲方", "乙方"], "key_elements": ["甲方名称"]}
```

| 文件 | 模板 | 条款数 | ID 前缀 |
|---|---|---|---|
| `template_commercial_general.json` | 通用商事合同（采购/销售/服务） | 12 | `TPL-COM-` |
| `template_labor.json` | 劳动合同 | 9 | `TPL-LAB-` |
| `template_nda.json` | 保密协议（NDA） | 7 | `TPL-NDA-` |

说明：

- `keywords` 用于离线引擎的关键词匹配，`key_elements` 用于「一致 / 偏离」判定；两者的写法与
  `data/standard_clauses.json` 保持同一风格，便于共用匹配逻辑。
- 模板 ID 前缀与全局标准条款的 `STD-01…STD-10` 刻意区分：全局标准条款是**审查基准**
  （`data/standard_clauses.json`），模板是**用户可选择的比对基准**，二者互不覆盖。
- 入库：`Store.save_template(template_id, name, clauses)`；`clauses` 即本文件的 JSON 数组。
  建议 `template_id` 取文件名去掉 `.json` 后的部分（如 `template_labor`），`name` 取上表模板名。
- 校验：每份文件均须满足「数组非空、`standard_clause_id` 唯一、六个键齐全、`keywords` 与
  `key_elements` 为非空字符串数组、`required` 为布尔值」。
