# dataprep/ —— 数据准备、RAG 构建与数据集台账

面向**后续微调与评测扩充**的数据工具。全部仅依赖标准库；`pandas` / `pyarrow` /
`sentence-transformers` / `chromadb` / `pymilvus` 一律**可选**，缺失时优雅降级并给出可执行的安装提示。

> **定位说明**：命题的三项指标由**自有脱敏样例 + 人工金标**达成，公开数据集的定位是
> **后续微调与扩充评测**，不是当前指标的依赖。完整方案见
> [`../docs/数据集使用方案.md`](../docs/数据集使用方案.md)。

| 脚本 | 作用 | 用法 |
|---|---|---|
| [`registry.py`](registry.py) | **数据集台账（单一真源）**：只收录已核实事实，34 条（规模 / 许可 / 可获取性 / 结论） | `python dataprep/registry.py --table`（打印台账）<br>`--counts`（状态计数）<br>`--check-doc`（核对文档与台账一致，0 = 一致） |
| [`unify.py`](unify.py) | 把外部数据集 / 自有语料统一为**统一 JSONL**（`clause_id/text/risk_type/level/contract_type/elements/meta`） | `python dataprep/unify.py --input <文件> --format cuad --field-map ... --risk-map ... --out out/unified --license-gate strict` |
| [`build_rag_index.py`](build_rag_index.py) | **RAG 知识库构建**：法条库 + 标准条款库 + 模板库 → `corpus.jsonl` / `vectors.jsonl` / `manifest.json` | `python dataprep/build_rag_index.py --out out/rag --backend hash`（离线冒烟）<br>`--backend sentence-transformers --model BAAI/bge-large-zh`（真实检索） |
| [`common.py`](common.py) | 公共工具：枚举副本、字段/标签映射、许可闸门、条款切分 | 被上面脚本导入 |
| [`selftest.py`](selftest.py) | 端到端自测（**73/73**）：字段映射、标签映射、许可闸门、划分可复现、RAG 建库与检索 | `python dataprep/selftest.py` |

## 三条不可违背的数据纪律

写进脚本 docstring 并有自测断言：

1. **不猜字段名**：`text` 必须由 `--field-map` 显式声明，或由结构探测**明确命中**；探测不到就
   **报错退出**并打印实际可用键名供人写映射，绝不硬凑。
2. **不猜标签**：外部风险标签只经 `--risk-map` / `--level-map` 映射到本项目闭集（12 类风险 /
   高·中·低）；映射不上的如实写 `null` 并计入 `label_mapping.unmapped`，原始标签保留在
   `meta.raw_risk_type` / `meta.raw_level`。**绝不"挑一个最接近的"。**
3. **许可闸门**：许可未声明 / 禁商用 / gated 的来源，在 `--license-gate strict` 下
   **不产出任何记录**（自测用例 `unify_laws_gate` 断言产出 0 条）。

## 关于 `hash` 向量后端（重要）

默认后端 `hash` 是**字符 n-gram 的哈希投影，不是语义向量**，只能反映字面重叠，
**不得用于任何检索质量结论**。脚本会打印该警告并写入 `manifest.json`。
生产检索必须用 BGE / M3E 等真实句向量模型。

## 自测产物

`python dataprep/selftest.py` 的全部产物落在 `dataprep/_selftest_out/`（**不写入仓库其他目录**），
使用**合成小样例**，不下载任何真实数据集——它验证的是脚本自身正确性，不代表任何真实数据集上的效果。
