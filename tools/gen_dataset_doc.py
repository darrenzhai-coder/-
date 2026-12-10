"""生成 `docs/数据集使用方案.md`：叙事部分由本脚本提供，台账表格由 dataprep/registry.py 直接生成并注入。

为什么要用脚本生成而不是手写：台账表有 34 行、含状态/许可/可获取性等易错字段，
手写必然与 `registry.py`（机器可读单一真源）漂移；`registry.py --check-doc` 会核对两者一致性。
本脚本保证"文档里的表 = registry 里的表"。
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]  # tools/ 的上一级即仓库根
sys.path.insert(0, str(ROOT))


def registry_table() -> str:
    result = subprocess.run(
        [sys.executable, str(ROOT / "dataprep" / "registry.py"), "--table"],
        capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
    )
    if result.returncode != 0:
        raise SystemExit(f"registry --table 失败：{result.stderr[:400]}")
    return result.stdout.strip()


def registry_counts() -> str:
    result = subprocess.run(
        [sys.executable, str(ROOT / "dataprep" / "registry.py"), "--counts"],
        capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
    )
    return result.stdout.strip() if result.returncode == 0 else "{}"


NARRATIVE_HEAD = """# 数据集使用方案

> 用途：为 A24「基于大模型的企业合同智能审核与风险预警系统」的数据准备、微调、RAG 知识库构建与评测提供方案。
> **核实声明**：本文件的台账由独立核实任务**实测约 60 个 URL**（HuggingFace 页面 + HF API + raw README、Zenodo、GitHub、Kaggle API、ACL Anthology、6 个数据交易/聚合站点）得出，**所有结论均来自实际 HTTP 响应**，不含推测。
> 台账的机器可读单一真源是 `dataprep/registry.py`，本文件表格由它生成，`python dataprep/registry.py --check-doc` 可核对一致性。

---

## 1. 三条最重要的结论（先说结论）

1. **清单里 6 个 HuggingFace 仓库全部真实存在**，没有一个是编造的——这一点与"看起来可疑"的直觉相反，是实测结论。
2. **真正不存在的只有 2 个**：`Lanqiao-Data/contract-risk-labeling-dataset` 与 `Lanqiao-Data/chinese-contract-law-dataset`（HTTP 404，且 `Lanqiao-Data` 组织本身也 404）。
3. **最大的坑不是"编造"，而是"真实但不是数据集"与"许可缺失/禁商用"**：
   - `mcp-clauses` 是 MCP 工具（25 条英文模板 + 付费 Pro），`david0718/steedos-app-contract` 是合同管理系统应用——**都不是数据集**；
   - `presencesw/contractnli` 不是官方 ContractNLI（是句对级 NLI），且**无许可声明**；
   - `kiddothe2b/contract-nli` 是官方可用镜像但为 **cc-by-nc-sa-4.0（禁商用）**；
   - `selectdataset.com` / `haidatas.com` / `juhe.cn/dataset` / `langhuiai.com` / `lawpro.cnki.net` 均为**商业撮合、需注册或订阅**，**不能直接下载**（"需登录/订阅"为页面证据推断，非直接观测到下载拦截）。

**对本项目的直接影响**：命题指标（分类准确率 ≥85%、要素 F1 ≥80%、风险召回与精准 ≥75%）已由**自建脱敏样例 + 人工金标**达成并可复现（见 §7）。公开数据集的定位是**后续微调与扩充评测**，不是当前指标的依赖——这一点必须如实说明，避免"靠公开数据集刷指标"的误读。

---
"""

NARRATIVE_BODY = """
## 3. 按模块的数据集使用方案

| 模块 | 首选数据 | 备选/补充 | 说明 |
|---|---|---|---|
| **合同分类**（5 类） | 自建脱敏样例 + 人工金标（已具备） | CUAD（多类型英文合同）、`ShengbinYue/DISC-Law-SFT` | CUAD 覆盖采购/NDA/雇佣等多类型，可扩充类型边界；中文类型判据仍以自建为准 |
| **要素抽取**（6 字段） | 自建金标（已具备，F1=1.0000） | `CSHaitao/LexEval`（中文法律要素识别 / NER）、建筑行业合同抽取数据集（18 类实体） | LexEval 提供中文法律要素与实体标注，是提升"当事人/金额/日期"泛化的最相关来源 |
| **风险识别**（12 类） | 自建金标（已具备，P=R=1.0000） | CUAD（条款级标注）、`ClauseGuard_Legal_Audit_SFT_v1.0`（条款抽取+风险分级）、`brimbim/legal-contract-redlines-expert-v2`（无许可，仅内部试验） | CUAD 是条款抽取金标准；ClauseGuard 需 Kaggle 账号；**无许可来源不得用于交付** |
| **标准条款比对** | 自建 `data/standard_clauses.json` + `data/templates/`（已具备，可界面配置） | 中文合同条款-法律条文匹配数据集（未找到公开直链） | 比对依赖企业模板，公开数据集价值有限；模板可配置比数据更重要 |
| **报告生成** | 自建模板 + 规则拼装（已具备） | `legal-contract-redlines-expert-v2`（红线修改建议，无许可） | 报告为模板化生成，不需要训练数据 |
| **RAG 知识库** | `data/legal_basis.json`（68 条白名单，已具备） | `taburise/Chinese-Laws-folk`（中文法条结构化文本，**许可未声明**）、`kiddothe2b/contract-nli`（禁商用） | 见 §6；白名单已达成"防编造 + 可追溯"，RAG 的增量价值是**长尾法条召回** |

## 4. 数据预处理流水线

实现：`dataprep/unify.py`（统一为 JSONL）+ `dataprep/common.py`（公共工具）+ `dataprep/registry.py`（台账）。

**三条不可违背的纪律**（写进脚本 docstring 并有自测断言）：

1. **不猜字段名**：`text` 字段必须由 `--field-map` 显式声明，或由结构探测**明确命中**（仅 CUAD/SQuAD 风格与 `.txt/.csv/.parquet` 已实现路径）；探测不到就**报错退出**并打印实际可用键名供人写映射，绝不硬凑。
2. **不猜标签**：外部风险标签只经 `--risk-map` / `--level-map` 映射到本项目闭集（12 类风险 / 高·中·低）；映射不上的如实写 `null` 并计入 `label_mapping.unmapped`，原始标签保留在 `meta.raw_risk_type` / `meta.raw_level`。**绝不"挑一个最接近的"**。
3. **许可闸门**：许可未声明 / 禁商用 / gated 的来源，在 `--license-gate strict` 下**不产出任何记录**（自测中 `unify_laws_gate` 用例断言产出 0 条）。

统一 JSONL 字段（`--field-map` 的目标结构）：

```json
{"record_id": "...", "source": "cuad|selfmade|...", "doc_id": "...",
 "clause_id": "第8条", "text": "条款原文",
 "risk_type": "无限责任", "level": "高", "contract_type": "采购合同",
 "elements": {"party_a": "...", "amount": "..."},
 "meta": {"raw_risk_type": "...", "raw_level": "...", "license": "..."}}
```

**训练/验证/测试划分**：按 `doc_id` 划分（同一合同的所有条款必须落在同一 split，避免条款级泄漏），默认 8:1:1，划分种子固定以保证可复现；`dataprep/selftest.py` 断言两次运行产物一致（确定性）。

## 5. 预处理脚本用法

```bash
# 台账（已核实事实的单一真源）
python dataprep/registry.py --table          # 打印 Markdown 台账
python dataprep/registry.py --counts         # 状态计数
python dataprep/registry.py --check-doc      # 核对本文档与台账的一致性

# 统一为 JSONL（示例：CUAD SQuAD 风格）
python dataprep/unify.py --input <cuad.json> --format cuad --field-map dataprep/synthetic/field_map_clause_risk.json \\
    --risk-map dataprep/synthetic/risk_map_mini.json --out out/unified --license-gate strict

# 端到端自测（用合成小样例真实跑通流水线，不下载真实数据集）
python dataprep/selftest.py                  # 73/73 通过，产物落在 dataprep/_selftest_out/
```

> `dataprep/selftest.py` 的输出是**合成样例**，只验证脚本自身正确性（字段映射、标签映射、许可闸门、划分可复现、条款切分、RAG 建库与检索），**不代表任何真实数据集上的效果**。

## 6. RAG 知识库构建

实现：`dataprep/build_rag_index.py`。产出：

| 文件 | 内容 |
|---|---|
| `corpus.jsonl` | 检索语料（`chunk_id / source / type / title / text / metadata`） |
| `vectors.jsonl` | 向量（`chunk_id / dim / backend / vector`） |
| `manifest.json` | 来源、许可、后端、维度、**降级原因**、检索自测结果 |

三类语料：**法条库**（`data/legal_basis.json` 68 条白名单，含条文摘要）、**标准条款库**（`data/standard_clauses.json` 10 条）、**模板库**（`data/templates/` 3 份）。

```bash
python dataprep/build_rag_index.py --out out/rag --backend hash            # 离线冒烟（默认）
python dataprep/build_rag_index.py --out out/rag --backend sentence-transformers --model BAAI/bge-large-zh
```

**诚实性约束（硬性）**：默认后端 `hash` 是**字符 n-gram 的哈希投影，不是语义向量**，只能反映字面重叠，**不得用于任何检索质量结论**；脚本会打印该警告并写入 `manifest.json`。生产检索必须用 BGE/M3E 等真实句向量模型（`sentence-transformers`，可选依赖）。向量库选型：小规模用 **Chroma**（本地文件即可），大规模用 **Milvus**。

**与现有系统的关系**：当前法条防幻觉已由**白名单 + 格式校验 + 白名单外"待人工复核"**实现，无需 RAG 即达成"可追溯、防编造"。引入 RAG 的目的是在保持可追溯的前提下**召回白名单外的长尾法条**，属改进项而非当前缺陷。

## 7. 评估方案

**本项目已实现且正在使用**（不依赖任何公开数据集）：

| 指标 | 命题要求 | 实测 | 实现 |
|---|---|---|---|
| 合同类型分类准确率 | ≥85% | **100%**（6/6） | `tools/evaluate.py` → `out/eval/metrics.json` |
| 关键要素抽取 micro-F1 | ≥80% | **100%**（6 字段全部 1.000） | 同上 |
| 风险识别召回率 / 精准度 | 均 ≥75% | **100% / 100%**（误报 0） | 同上 |

评测口径（冻结于 `contract_review/evaluation.py` docstring）：风险按 `(risk_type, clause_id)` 匹配；金标 `must_not_detect` 记误报；既不在 `must_detect`、类型也不在 `must_not_detect` 的预测记 `unlabeled` 且不计误报，另以 `clause_mismatch` 单独暴露"位置错"；要素金标为 `null` 的字段不计入分母；金标 `clause_id="全文"` 按通配匹配。

```bash
python -m contract_review.cli evaluate --samples data/samples --out out/eval --offline
```

**公开数据集如何接入评测**：用 `dataprep/unify.py` 统一为 JSONL 后，按同一口径转成 `data/expected/*.json` 金标格式即可复用 `tools/evaluate.py`；CUAD 的条款级标注需先经 `--risk-map` 映射到本项目 12 类风险闭集（映射不上的记 `null`，不强行对齐）。

**缺口（如实标注）**：
- **样本量小（n=6）**：100% 的指标不能外推为业务精度，扩大测试集是最高优先的后续工作；
- **无人工评分一致性验证（Kappa）**：应邀请 2–3 人独立标注同一批合同并计算 Cohen/Fleiss Kappa；
- **无线上 LLM 实测**：现有指标来自离线规则引擎回归。

## 8. 微调方案（当前**未做**，如实说明）

当前为 **Prompt 工程路线，未做权重微调**。若做微调，建议：

| 项 | 建议 |
|---|---|
| 方法 | LoRA / QLoRA（在 7B–14B 中文底座上，如 Qwen2.5 系列），保持基座权重冻结 |
| 数据 | 自建金标（6 份样例扩至 ≥300 份）+ CUAD 映射后的条款级样本 + `CSHaitao/LexEval` 的中文要素/NER 样本；统一为 §4 的 JSONL |
| 任务 | 三任务分别微调或指令混合：①条款切分与要素抽取；②风险类型 + 等级分类；③修改建议生成 |
| 划分 | 按 `doc_id` 8:1:1，固定种子 |
| 评测 | 同一 `tools/evaluate.py` 口径，**与 Prompt 路线做对照**；风险类需报告 per_type 指标 |
| 许可 | 训练数据必须过 `--license-gate strict`；**禁商用/无许可来源（如 `kiddothe2b/contract-nli`、`brimbim/...`、`taburise/...`）不得进入交付模型** |
| 成本 | 单卡 24G 可跑 7B QLoRA；若不可用，保留 Prompt 路线即可满足命题指标 |

## 9. 已知局限

1. 台账中 **17 项为"需核实或不可用"**（`registry.py --counts`），不得在交付材料中当作可用数据引用。
2. `stanfordnlp.github.io/contract-nli/` 在核实环境**无法直连**（非 404），故以 GitHub 仓库 + ACL 论文旁证；未逐条打开验证的数据集（Syncora 条数、ClauseGuard 文件内容、brimbim 真实样本数）已在台账标注。
3. 数据交易/聚合站点的"需登录/订阅"为**页面证据推断**，非直接观测到下载拦截。
4. `dataprep/selftest.py` 使用合成样例，**不构成任何真实数据集上的效果证据**。
5. 本方案未下载任何真实数据集（体量与网络约束），因此"预处理脚本可用"的结论限于合成样例验证 + 真实 PDF/PNG 等本地语料路径。
"""


def main() -> int:
    table = registry_table()
    counts = registry_counts()
    doc = (
        NARRATIVE_HEAD
        + "\n## 2. 数据集台账（已核实）\n\n"
        + table
        + "\n\n状态计数（机器可读块；`python dataprep/registry.py --check-doc` 会核对本块与台账是否一致）：\n\n<!-- registry-counts\n"
        + counts
        + "\n-->\n"
        + NARRATIVE_BODY
    )
    out = ROOT / "docs" / "数据集使用方案.md"
    out.write_text(doc, encoding="utf-8")
    print(f"[gen] 已写入 {out}（{len(doc)} 字符，台账 {len(table.splitlines())} 行）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
