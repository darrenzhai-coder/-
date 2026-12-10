# 企业合同智能审核系统（多 Agent 参考实现）

<img src="docs/assets/logo.png" alt="项目 logo" width="120" align="right">

一套面向中文商事合同的**多 Agent 智能审核系统**：把合同文本变成结构化审核报告——合同类型、关键要素、逐条风险（等级 + 法条依据 + 可直接替换的修改建议）、标准条款偏离/缺失、合规审查结论。

- 语言/依赖：**Python 3.13，仅标准库**（无 pip 安装步骤）
- 双模式：**在线 LLM**（任意 OpenAI Chat Completions 兼容服务）或 **离线规则引擎**（无密钥即可完整跑通）
- 11 个 Agent + 确定性总控状态机（并行 / 重试 / 超时 / 降级 / 打回）
- 6 项确定性质量校验（防幻觉、防格式漂移、防上下游矛盾）
- 提示词版本化管理，带**可复现的版本效果回归数据**

---

## 最简单的方式：双击即用（推荐给法务/业务同事）

**不需要敲任何命令。**

| 你的电脑 | 怎么做 |
|---|---|
| **Windows** | 双击 **`start.bat`**（或 `启动合同审核系统.bat`）→ 浏览器自动打开界面 → 上传合同 → 看结果 → 导出报告 |
| **macOS / Linux** | 终端里执行 `bash start.sh`（等价于双击）→ 浏览器自动打开 |
| **任何系统（Docker）** | `docker compose up` → 访问 `http://127.0.0.1:8000` |

一键脚本会自动：检测 Python → 启动本地服务（**无需联网、无需密钥、无需 GPU**）→ 打开浏览器；
**关闭那个窗口即停止服务**。端口被占用时会自动顺延到 8001/8002… 并在窗口里提示。

界面是 9 步向导：**① 上传合同 → ② 审核结论 → ③ 关键要素 → ④ 风险识别与反馈标注 → ⑤ 标准条款比对 → ⑥ 合规结论 → ⑦ 跨条款冲突 → ⑧ 多轮对话修改 → ⑨ 报告导出（打印/存 PDF）**，另有"审核记录"与"评测指标"两个面板。上传支持 `.docx / .pdf / 图片 / 纯文本`，也可以直接粘贴合同正文。

### 跨端可用性说明

- **依赖全是可选的**：核心只用 Python 标准库；`.pdf` 需要 `pypdf`、图片 OCR 需要 `pytesseract`、`--fastapi` 需要 `fastapi`——缺哪个都会给出可执行的安装提示，**不会崩溃**。
- **不依赖任何绝对路径**：所有路径以仓库根为基准；`out/`、`out/app.db` 等目录在首次运行时**自动创建**（已在"删掉整个 `out/` 目录"的全新机器场景下实测：248 项测试全绿）。
- **自带测试夹具**：PDF/`.docx`/扫描件样例都在 `data/samples/` 内，换台电脑也能完整跑测试；若想额外验证长文档，设 `CONTRACT_TEST_PDF=<你的PDF路径>` 即可。
- **脚本按平台分开**：`.bat` 用 CRLF 行尾（`cmd.exe` 要求），`start.sh` 用 LF 行尾（否则 Linux 报 `bad interpreter`）。
- **编码已处理**：中文 Windows 的 GBK 控制台下不会乱码、也不会因无法编码的字符而中断。

---

## 命令行方式（批量/自动化）

```bash
python -m contract_review.cli run --input data/samples/sample_purchase_server.txt --out out/run_purchase --offline
```

输出：

```
[run] 文件=sample_purchase_server.txt 合同类型=采购合同 打回次数=0 输出=out\run_purchase
STATE=DONE MODE=offline-rule-engine RISKS=高5/中5/低1
```

产物目录 `out/run_purchase/`：

| 文件 | 内容 |
|---|---|
| `01_parse.json` … `09_validate.json` | 各 Agent 的完整 JSON 输出（统一 envelope） |
| `report.md` / `report.html` | 审核报告（HTML 可直接用浏览器打印为 PDF，或用 pandoc 转 Word） |
| `trace.json` | 状态机审计轨迹（状态、耗时、重试、并行批次、降级标记） |
| `run_summary.json` | 运行配置（脱敏）、模式、提示词版本矩阵、风险计数、warnings |

> 离线模式使用内置确定性规则引擎，报告与 trace 中会**显式标注"非 LLM 输出"**。

## 在线模式（真实模型）

```bash
# 任意 OpenAI 兼容服务；以 DeepSeek 为例
export CONTRACT_LLM_API_KEY=sk-xxx
export CONTRACT_LLM_BASE_URL=https://api.deepseek.com/v1
export CONTRACT_LLM_MODEL=deepseek-chat

python -m contract_review.cli run --input data/samples/sample_purchase_server.txt --out out/run_purchase
```

---

## 常用命令

```bash
# 批量跑全部样例（只遍历 *.txt；.docx/.png 用 run --file 单份验证）
python -m contract_review.cli batch --samples data/samples --out out/batch

# 上传真实文件（.docx 零依赖解析；.pdf 需 pypdf；图片需 pytesseract）
python -m contract_review.cli run --file data/samples/sample_purchase_server.docx --out out/docx --offline

# 命题量化指标：分类准确率 / 要素 F1 / 风险召回与精准
python -m contract_review.cli evaluate --samples data/samples --out out/eval --offline

# 提示词版本效果对比（v1.0 vs v1.1，基于人读原文得出的金标）
python -m contract_review.cli compare-versions --samples data/samples --out out/compare

# 用 v1.0 整链回放（验证版本可复现）
python -m contract_review.cli run --input data/samples/sample_purchase_server.txt --out out/v1_0 --prompt-version v1.0 --offline

# Web 可视化界面（上传 / 查看 / 导出报告 / 反馈标注 / 多轮对话 / 模板切换）
python -m webapp.server --port 8000        # 打开 http://127.0.0.1:8000

# 多轮修改建议（含冲突检测与版本回滚）
python -m contract_review.cli revise --input data/samples/sample_purchase_server.txt \
    --request "将违约责任上限改为合同金额的20%" --out out/revise

# 反馈学习：生成规则库更新建议（需人工审核后上线）
python -m contract_review.cli feedback --input data/feedback/demo_feedback.json --out out/feedback

# 导出全部提示词（每个 Agent × 每个版本：System Prompt / User 模板 / few-shot）
python -m contract_review.cli export-prompts --out prompts_export

# 自检：跑完整测试套件
python -m contract_review.cli selftest
python -m unittest discover -s tests -t .
```

---

## 实测指标（回归集 6 份样例，离线模式）

| 指标 | 命题要求 | 实测 |
|---|---|---|
| 合同类型分类准确率 | ≥85% | **100%**（6/6） |
| 关键要素抽取 micro-F1 | ≥80% | **100%** |
| 风险识别召回率 | ≥75% | **100%** |
| 风险识别精准度 | ≥75% | **100%**（误报 0） |
| 提示词版本效果 | 须有量化数据 | v1.0 漏报 **10** → v1.1 漏报 **0**（严格口径，两工具已统一） |
| 测试套件 | — | **247 通过 / 1 skip / 0 失败** |

> 数字来源：`out/eval/metrics.json`、`out/compare/effect_data.json`。
> **诚实声明**：这些数据来自**离线规则引擎**回归（无 API Key 环境），度量的是提示词判据的具体化程度，**不是线上 LLM 实测**；线上效果需配置 `CONTRACT_LLM_*` 后重跑对照。

---

## 架构一览

```
合同文本 ──► 总控调度（状态机）
              ├─ 文档解析与条款切分
              ├─ OCR 后处理（auto）
              ├─ 并行组 ─┬─ 合同类型分类
              │          ├─ 关键要素抽取
              │          ├─ 风险识别与分级（12 类，量化分级）
              │          └─ 标准条款比对（一致/偏离/缺失）
              ├─ 合规审查（法律/隐私/反垄断/反腐败）
              ├─ 报告生成（Markdown + HTML）
              ├─ 质量校验（6 项确定性检查）→ severity=高 打回对应 Agent（≤2 次）
              └─ DONE / FAILED
```

关键设计：

1. **单一真源**：枚举、风险等级量化标准、Agent 名、状态集全部集中在 `constants.py`，Schema、校验、报告都从这里取，杜绝枚举漂移。
2. **Schema 即契约**：11 个 Agent 的输出 Schema 显式定义，离线引擎与在线 LLM 走同一套校验——离线模式不会降低标准。
3. **防幻觉四道闸门**：Schema 校验 → 条款编号存在性 → 法条白名单（白名单外记"待人工复核"而非判错）→ 跨 Agent 一致性。
4. **降噪的重试策略**：只有 `severity=高` 的问题触发打回；超时重试 1 次；关键状态（解析/报告）失败即 `FAILED`，其他状态降级继续并留痕。
5. **并行不丢信息**：并行启动时风险识别不知道合同类型，合并阶段对类型敏感场景做一次补偿调用并按 `(条款编号, 风险类型)` 去重。
6. **可审计**：`trace.json` 记录每次调用的起止时间与并行批次，可验证"并行"不是写在文档里的口号。

---

## 目录结构

```
contract_review/
  constants.py      枚举与量化标准（单一真源）
  schemas.py        各 Agent 输出 Schema + 统一 envelope
  validation.py     零依赖 JSON Schema 校验器
  legal_basis.py    法条白名单查询与相关度
  json_utils.py     宽松 JSON 解析（LLM 输出容错）
  llm.py            OpenAI 兼容客户端 + 离线引擎客户端
  config.py         超时/重试/并行/开关/版本
  prompts/          版本化提示词库（v1.0 / v1.1）
  agents/           11 个子 Agent
  offline_engine.py 离线确定性规则引擎（提示词判据的可执行投影）
  quality.py        6 项确定性质量检查
  orchestrator.py   总控状态机
  loaders.py        文档加载（.docx 零依赖 / .pdf / 图片 OCR / 文本）
  store.py          SQLite 持久化（审核记录 / 反馈标注 / 模板）
  evaluation.py     指标评测（准确率 / F1 / 召回精准）
  cross_clause.py   跨条款关联风险分析（知识图谱）
  cli.py            命令行入口
webapp/
  api.py            框架无关的请求处理（可直接 unittest 调用）
  server.py         默认标准库 http.server；检测到 fastapi 时可启用适配层
  static/           自包含 SPA（无 CDN、无构建步骤）
tools/
  evaluate.py       命令行指标评测
dataprep/
  数据集预处理与 RAG 构建脚本（见 dataprep/README.md）
data/
  legal_basis.json      法条白名单（人工校对，防幻觉用）
  standard_clauses.json 标准条款模板（10 条）
  templates/            企业标准条款模板（通用 / 劳动 / NDA，可在界面切换）
  samples/              6 份样例合同（含 docx / 扫描件图片 / OCR 脏文本 / 误报对照样例）
  fixtures/             测试夹具（自带 722 字节最小 PDF，保证换机器也能覆盖 PDF 解析路径）
  expected/             金标（人读原文得出，独立于引擎）
  feedback/             用户反馈标注样例
docs/
  验收标准与自查清单.md    从规范逐条提取的 AC-1…AC-52 与证据
  接口契约.md             并行开发的冻结接口 + 裁决记录 D-1…D-10
  系统设计说明书.md        架构 / 状态机 / 时序 / 防幻觉 / 局限
  提示词工程完整记录.md    每个 Agent 的版本、修改原因、量化效果
  A24命题符合性对照.md     命题要求逐条对照与整改
  数据集使用方案.md        公开数据集核实结果、预处理流水线、RAG 与评估方案
  submission/             赛题提交材料（概要介绍 / PPT / 详细方案 / 演示脚本 / 使用说明 / 模型与数据说明 / 分工记录）
tests/                  unittest 测试套件（247 项）
```

---

## 交付物索引

| 交付物 | 位置 |
|---|---|
| 可运行参考实现 | `contract_review/`、`webapp/`、`tools/`、`dataprep/`、`data/`、`tests/` |
| 赛题提交材料（7 件） | [`docs/submission/`](docs/submission/) |
| 提示词工程完整记录 | [`docs/提示词工程完整记录.md`](docs/提示词工程完整记录.md) |
| 系统设计说明书 | [`docs/系统设计说明书.md`](docs/系统设计说明书.md) |
| 验收标准与自查清单（AC-1…AC-52） | [`docs/验收标准与自查清单.md`](docs/验收标准与自查清单.md) |
| A24 命题符合性对照 | [`docs/A24命题符合性对照.md`](docs/A24命题符合性对照.md) |
| 方案不足对照与整改 | [`docs/方案不足对照与整改.md`](docs/方案不足对照与整改.md) |
| 数据集使用方案（含已核实台账） | [`docs/数据集使用方案.md`](docs/数据集使用方案.md) |
| 接口契约（协作规范 + 裁决 D-1…D-10） | [`docs/接口契约.md`](docs/接口契约.md) |
| JSON Schema（11 个 Agent，可外部消费） | [`schemas/`](schemas/) |

---

## 已知局限

1. 本仓库不含线上 LLM 实测数据（交付环境无 API Key）；效果数据来自离线规则引擎回归集，线上效果需 `--live` 实测后补录。
2. 离线引擎是**提示词显式判据的可执行投影**，不是 LLM 的模拟：它度量的是提示词具体化程度，关键词法对同义改写覆盖有限。
3. 法条白名单为常用商事条款子集，非完整法律数据库；白名单外引用标记"待人工复核"。
4. OCR 后处理处理的是"已 OCR 出的文本"，未接真实 OCR 引擎，印章/签名/日期不做图像级定位。
5. 反馈学习的规则更新为"建议 + 人工审核"，不自动上线。
