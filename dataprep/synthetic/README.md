# 合成夹具（dataprep/synthetic/）

**这里的每一个文件都是人工虚构的合成数据，不是任何真实数据集的样本，也不代表任何真实数据集的
内部 schema。** 它们只做一件事：让 `dataprep/selftest.py` 能在不下载 GB 级真实数据集的前提下，
把预处理与 RAG 流水线真实跑通。

| 文件 | 仿的对象 | 用途 |
|---|---|---|
| `cuad_squad_mini.json` | SQuAD 风格结构（`data[].paragraphs[].qas[]`） | 验证 `unify.py --adapter cuad_squad` |
| `sft_mini.jsonl` | 指令微调格式（instruction/input/output） | 验证 `--adapter records` 的 SFT 路径 |
| `clause_risk_mini.jsonl` | 条款+风险标签格式 | 验证字段映射、标签映射、许可闸门、划分 |
| `field_map_clause_risk.json` | 字段映射表 | 声明 `clause_text/clause_id/contract_id/risk_label/severity` |
| `risk_map_mini.json` | 标签映射表 | 外部标签 → 12 类风险闭集（含 1 条映射为 null 的） |
| `laws_mini.jsonl` | 法条语料 | 验证 RAG 外部语料入库与许可闸门 |
| `contract_mini.txt` | 中文合同条款编号 | 验证 `split_clauses` 的 `第X条 / N1.1 / 前言` 切分 |

**真实数据集的字段名未经核实，不得照抄这些夹具的键名。** 正确做法是：下载后先看实际字段，
再把键名写进自己的 `--field-map`。`field_map_clause_risk.json` 给出的是"映射表长什么样"，
**不是"真实字段名是什么"**；本仓库不提供任何声称已核实的真实数据集字段名。
