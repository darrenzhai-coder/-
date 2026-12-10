#!/usr/bin/env python
"""数据集台账（单一真源）：只收录**已核实**事实，不推测、不补全。

本模块是《docs/数据集使用方案.md》表格的机器可读副本，两处必须一致
（`python dataprep/registry.py --check-doc` 会做一致性核对）。

字段含义：
    status        可用 / 可用（受限） / 需核实 / 不可用
    access        direct（可直接下载）/ account_required（需账号）/ gated（需申请）
                  / unavailable（不可获取）
    license_status  verified（已核实）/ not_declared（许可未声明）/ unknown（未声明且需核实）
                    / per_paper（仅"见论文"）/ nc（禁商用）
    commercial_ok  True / False / None（未知，禁止假定可用）

纪律（本任务硬性要求）：
- 不写没有核实过的规模数字；未核实写 None，并在 `scale` 里写"规模未核实"。
- 不写没有核实过的下载链接；未核实不填 url。
- 没有许可信息一律 `not_declared`，**不得**写成可用许可。
- `status="不可用"` 的条目必须带 `notes` 说明不可用原因。

运行：
    python dataprep/registry.py --table            # 打印台账
    python dataprep/registry.py --counts           # 打印状态计数（JSON）
    python dataprep/registry.py --check-doc        # 核对文档中的台账计数
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

DATAPREP_DIR = Path(__file__).resolve().parent
REPO_ROOT = DATAPREP_DIR.parent
DOC_PATH = REPO_ROOT / "docs" / "数据集使用方案.md"

# --- 状态与访问枚举（文档与脚本共用，避免各写一套） ---------------------------
STATUS_OK = "可用"
STATUS_LIMITED = "可用（受限）"
STATUS_VERIFY = "需核实"
STATUS_UNAVAILABLE = "不可用"

ACCESS_DIRECT = "direct"
ACCESS_ACCOUNT = "account_required"
ACCESS_GATED = "gated"
ACCESS_UNAVAILABLE = "unavailable"

LICENSE_VERIFIED = "verified"
LICENSE_NOT_DECLARED = "not_declared"
LICENSE_UNKNOWN = "unknown"
LICENSE_PER_PAPER = "per_paper"
LICENSE_NC = "nc"

# 模块代号（与《数据集使用方案》第 4 章一致）
M_CLS = "分类"
M_EXT = "抽取"
M_RISK = "风险"
M_CMP = "比对"
M_REP = "报告"
M_RAG = "RAG"

_OWN = "项目自有（人工建立，仓库内）"

# =============================================================================
# 台账正文
# =============================================================================
DATASETS: List[Dict[str, Any]] = [
    # ---------------- 已核实可用 ----------------
    {
        "id": "cuad-zenodo",
        "name": "CUAD 官方（Zenodo 记录 4595826）",
        "url": "https://zenodo.org/records/4595826",
        "language": "en",
        "license": "cc-by-4.0",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_EXT, M_CMP, M_RAG],
        "scale": "CUAD_v1.zip 105.9MB；510 合同 / 13,000+ 标签 / 41 类条款",
        "format": "ZIP（内含 JSON 标注 + PDF 合同）",
        "needs_preprocess": True,
        "notes": "英文条款抽取金标准。记录号已核实正确。",
    },
    {
        "id": "cuad-hf-official",
        "name": "theatticusproject/cuad（官方 HF）",
        "url": "https://huggingface.co/datasets/theatticusproject/cuad",
        "language": "en",
        "license": "cc-by-4.0",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_EXT, M_CMP],
        "scale": "同官方（HF 镜像，规模未单独核实）",
        "format": "HF datasets（需 loading script）",
        "needs_preprocess": True,
        "notes": "官方 HF 发布；与 Zenodo 同一数据，二者择一即可。",
    },
    {
        "id": "cuad-parquet",
        "name": "whpthomas/cuad-parquet",
        "url": "https://huggingface.co/datasets/whpthomas/cuad-parquet",
        "language": "en",
        "license": "mit",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_EXT],
        "scale": "20,910 QA 对 / 510 合同 / 42 分片",
        "format": "Parquet（免 loading script）",
        "needs_preprocess": True,
        "notes": "字段名以实际分片为准（本任务未逐字段核实），脚本须用 --field-map 显式声明。",
    },
    {
        "id": "cuad-pdf",
        "name": "dvgodoy/CUAD_v1_Contract_Understanding_PDF",
        "url": "https://huggingface.co/datasets/dvgodoy/CUAD_v1_Contract_Understanding_PDF",
        "language": "en",
        "license": "cc-by-4.0",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_EXT, M_REP],
        "scale": "509 份 PDF + 文本",
        "format": "PDF + 文本",
        "needs_preprocess": True,
        "notes": "需要合同 PDF 原件时使用（版式/解析回归）。",
    },
    {
        "id": "lexeval",
        "name": "CSHaitao/LexEval",
        "url": "https://huggingface.co/datasets/CSHaitao/LexEval",
        "language": "zh",
        "license": "mit",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_EXT, M_CLS, M_RAG],
        "scale": "23 个 config；含法律要素识别 / 命名实体识别 / 法条预测 / 类案辨别",
        "format": "HF datasets（多 config）",
        "needs_preprocess": True,
        "notes": "**中文**要素识别与 NER 的首选来源；逐 config 字段名需核实。",
    },
    {
        "id": "disc-law-sft",
        "name": "ShengbinYue/DISC-Law-SFT",
        "url": "https://huggingface.co/datasets/ShengbinYue/DISC-Law-SFT",
        "language": "zh",
        "license": "apache-2.0",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_EXT, M_REP],
        "scale": "规模未核实（论文 arXiv 2309.11325）",
        "format": "HF datasets（SFT）",
        "needs_preprocess": True,
        "notes": "中文法律信息抽取 SFT。**勿用 `hhbo/DISC-Law-SFT`**：0 赞重复上传。",
    },
    {
        "id": "lawyer-llama-data",
        "name": "Skepsun/lawyer_llama_data",
        "url": "https://huggingface.co/datasets/Skepsun/lawyer_llama_data",
        "language": "zh",
        "license": "apache-2.0",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_REP, M_EXT],
        "scale": "规模未核实",
        "format": "HF datasets（指令数据）",
        "needs_preprocess": True,
        "notes": "中文法律指令数据，可作报告生成/问答微调语料。",
    },
    {
        "id": "legal-reasoning-dpo",
        "name": "stindardlogic/legal-reasoning-dpo-100k",
        "url": "https://huggingface.co/datasets/stindardlogic/legal-reasoning-dpo-100k",
        "language": "en（美国法）",
        "license": "apache-2.0",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_RISK, M_REP],
        "scale": "100,000 条合成 DPO，13 类美国法",
        "format": "HF datasets（DPO 偏好对）",
        "needs_preprocess": True,
        "notes": "合成数据；法域为美国法，**不得**当作中国法结论依据。",
    },
    {
        "id": "syncora-synthetic",
        "name": "Syncora 合成法律合同",
        "url": "https://github.com/syncora-ai/synthetic-legal-contracts-dataset",
        "language": "en",
        "license": "mit",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_EXT, M_CMP, M_REP, M_RISK],
        "scale": "条数未核实；100% synthetic，仿 SEC 8-K",
        "format": "仓库文件（合同文本）",
        "needs_preprocess": True,
        "notes": "隐私安全的合成样例，可用于流水线连通性与格式回归；**不是真实合同**。",
    },
    {
        "id": "contractnli-official",
        "name": "ContractNLI 官方",
        "url": "https://github.com/stanfordnlp/contract-nli",
        "language": "en",
        "license": "见论文（ACL 2021 Findings）",
        "license_status": LICENSE_PER_PAPER,
        "commercial_ok": None,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_CMP, M_RISK],
        "scale": "607 份标注合同（旁证：https://aclanthology.org/2021.findings-emnlp.164/）",
        "format": "仓库 JSON",
        "needs_preprocess": True,
        "notes": "仓库未给出独立 LICENSE 文件，许可「见论文」；商用前必须逐条核实论文/仓库条款。",
    },
    # ---------------- 可用但受限 ----------------
    {
        "id": "contract-nli-kiddothe2b",
        "name": "kiddothe2b/contract-nli",
        "url": "https://huggingface.co/datasets/kiddothe2b/contract-nli",
        "language": "en",
        "license": "cc-by-nc-sa-4.0",
        "license_status": LICENSE_NC,
        "commercial_ok": False,
        "status": STATUS_LIMITED,
        "access": ACCESS_DIRECT,
        "modules": [M_CMP, M_RISK],
        "scale": "规模未核实（文档级合同 NLI）",
        "format": "HF datasets（NLI）",
        "needs_preprocess": True,
        "notes": "**禁商用**（NC）；且 SA 传染性。仅限内部研究/评测，禁止进入商用交付物。",
    },
    {
        "id": "clauseguard-sft",
        "name": "ClauseGuard_Legal_Audit_SFT_v1.0（Kaggle）",
        "url": "https://www.kaggle.com/datasets/asadullahdogar/clauseguard-legal-audit-sft-v1-0",
        "language": "en",
        "license": "apache-2.0",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_LIMITED,
        "access": ACCESS_ACCOUNT,
        "modules": [M_EXT, M_RISK],
        "scale": "17,962 条",
        "format": "Kaggle 数据集（SFT）",
        "needs_preprocess": True,
        "notes": "**需 Kaggle 账号**登录后才能下载；CI/无人值守环境不可用。风险等级刻度与项目 3 级（高/中/低）**不同**，映射须人工确认。",
    },
    # ---------------- 需核实 ----------------
    {
        "id": "chinese-laws-folk",
        "name": "taburise/Chinese-Laws-folk",
        "url": "https://github.com/taburise/Chinese-Laws-folk",
        "language": "zh",
        "license": "许可未声明",
        "license_status": LICENSE_NOT_DECLARED,
        "commercial_ok": None,
        "status": STATUS_VERIFY,
        "access": ACCESS_DIRECT,
        "modules": [M_RAG],
        "scale": "中国法律法规结构化文本，截止 2025-01-01",
        "format": "仓库结构化文本",
        "needs_preprocess": True,
        "notes": "**LICENSE 404，许可未声明**；仅可用于内部评估，不得对外分发或商用。",
    },
    {
        "id": "cail2018",
        "name": "china-ai-law-challenge/cail2018",
        "url": "https://huggingface.co/datasets/china-ai-law-challenge/cail2018",
        "language": "zh",
        "license": "许可未声明（unknown）",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": None,
        "status": STATUS_VERIFY,
        "access": ACCESS_DIRECT,
        "modules": [M_CLS],
        "scale": "22.9GB",
        "format": "HF datasets",
        "needs_preprocess": True,
        "notes": "许可 unknown，**商用需核实**；任务为判决预测，与合同类型分类不同，不可直接充数。",
    },
    {
        "id": "provbench",
        "name": "PROVDATA/PROVBENCH",
        "url": None,
        "language": "en",
        "license": "许可未声明",
        "license_status": LICENSE_NOT_DECLARED,
        "commercial_ok": None,
        "status": STATUS_VERIFY,
        "access": ACCESS_UNAVAILABLE,
        "modules": [M_RISK, M_CMP],
        "scale": "8 类合同类型（论文：ACL 2025 长文 2025.acl-long.312）",
        "format": "未知",
        "needs_preprocess": True,
        "notes": "论文真实，但**未找到公开下载**；勿与同名无关的 EU AI Act「ProvBench」混淆。",
    },
    {
        "id": "contractnli-site",
        "name": "stanfordnlp.github.io/contract-nli/（项目页）",
        "url": "https://stanfordnlp.github.io/contract-nli/",
        "language": "en",
        "license": "见论文",
        "license_status": LICENSE_PER_PAPER,
        "commercial_ok": None,
        "status": STATUS_VERIFY,
        "access": ACCESS_UNAVAILABLE,
        "modules": [M_CMP],
        "scale": "不适用（页面，非数据本体）",
        "format": "网页",
        "needs_preprocess": False,
        "notes": "核实环境**无法直连**（非 404，不可判定为失效）；数据获取以 GitHub 仓库 + ACL 论文旁证。",
    },
    {
        "id": "tw-contract-review-chat",
        "name": "lianghsun/tw-contract-review-chat",
        "url": None,
        "language": "zh（繁体/台湾）",
        "license": "禁商用",
        "license_status": LICENSE_NC,
        "commercial_ok": False,
        "status": STATUS_VERIFY,
        "access": ACCESS_GATED,
        "modules": [M_REP, M_RISK],
        "scale": "规模未核实",
        "format": "HF datasets",
        "needs_preprocess": True,
        "notes": "**gated: manual（需申请）+ 禁商用**；法域为台湾地区，与本项目大陆法域不一致。",
    },
    {
        "id": "presencesw-contractnli",
        "name": "presencesw/contractnli",
        "url": None,
        "language": "en",
        "license": "许可未声明",
        "license_status": LICENSE_NOT_DECLARED,
        "commercial_ok": None,
        "status": STATUS_VERIFY,
        "access": ACCESS_DIRECT,
        "modules": [M_CMP],
        "scale": "句对级（sentence1/sentence2/label），规模未核实",
        "format": "HF datasets（句对）",
        "needs_preprocess": True,
        "notes": "**不是官方 ContractNLI**（官方是文档级）；无许可声明，不可当作官方数据引用。",
    },
    {
        "id": "legal-contract-redlines",
        "name": "brimbim/legal-contract-redlines-expert-v2",
        "url": None,
        "language": "en",
        "license": "许可未声明",
        "license_status": LICENSE_NOT_DECLARED,
        "commercial_ok": None,
        "status": STATUS_VERIFY,
        "access": ACCESS_DIRECT,
        "modules": [M_RISK, M_REP],
        "scale": "条数无法核验（新建合成）",
        "format": "HF datasets",
        "needs_preprocess": True,
        "notes": "存在但**无许可**、新建合成、条数无法核验；不可作为规模或质量论据。",
    },
    # ---------------- 不可用 ----------------
    {
        "id": "lanqiao-contract-risk-labeling",
        "name": "Lanqiao-Data/contract-risk-labeling-dataset",
        "url": None,
        "language": "zh",
        "license": "不存在",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": False,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_UNAVAILABLE,
        "modules": [],
        "scale": "不存在",
        "format": "不存在",
        "needs_preprocess": False,
        "notes": "**HTTP 404，组织也不存在 → 疑似虚构**。任何文档、脚本、引用中都不得出现为可用数据集。",
    },
    {
        "id": "lanqiao-chinese-contract-law",
        "name": "Lanqiao-Data/chinese-contract-law-dataset",
        "url": None,
        "language": "zh",
        "license": "不存在",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": False,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_UNAVAILABLE,
        "modules": [],
        "scale": "不存在",
        "format": "不存在",
        "needs_preprocess": False,
        "notes": "**HTTP 404，组织也不存在 → 疑似虚构**。同上，不得作为可用来源。",
    },
    {
        "id": "steedos-app-contract",
        "name": "david0718/steedos-app-contract",
        "url": None,
        "language": "zh",
        "license": "不适用",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": None,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_UNAVAILABLE,
        "modules": [],
        "scale": "不适用",
        "format": "合同管理系统应用（非数据集）",
        "needs_preprocess": False,
        "notes": "真实存在但是**应用/软件仓库，不是数据集**。",
    },
    {
        "id": "mcp-clauses",
        "name": "mcp-clauses 合同条款库",
        "url": None,
        "language": "en",
        "license": "商业授权（$19 Pro）",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": False,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_UNAVAILABLE,
        "modules": [],
        "scale": "仅 25 条英文模板 + $19 Pro",
        "format": "MCP 工具（非数据集）",
        "needs_preprocess": False,
        "notes": "真实但是 **MCP 工具**，不是数据集；25 条英文模板无法支撑任何评测结论。",
    },
    {
        "id": "correct-law",
        "name": "lzy510016411/correct_law",
        "url": None,
        "language": "zh",
        "license": "已声明（OK）",
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_DIRECT,
        "modules": [],
        "scale": "规模未核实",
        "format": "HF datasets",
        "needs_preprocess": False,
        "notes": "许可 OK 但内容是**中文错别字校对**数据，与合同风险/条款抽取**无关**，不可用于本项目模块。",
    },
    # ---------------- 站点性质（不能直接下载） ----------------
    {
        "id": "site-selectdataset",
        "name": "selectdataset.com",
        "url": None,
        "language": "zh",
        "license": "不适用",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": False,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_UNAVAILABLE,
        "modules": [],
        "scale": "不适用",
        "format": "数据产品代理销售门户",
        "needs_preprocess": False,
        "notes": "销售门户，**不能直接下载**；引用其宣传数字会构成编造。",
    },
    {
        "id": "site-haidatas",
        "name": "haidatas.com",
        "url": None,
        "language": "zh",
        "license": "不适用",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": False,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_ACCOUNT,
        "modules": [],
        "scale": "不适用",
        "format": "需注册；资产化数据需咨询",
        "needs_preprocess": False,
        "notes": "**需注册**，资产化数据需咨询，**不能直接下载**。",
    },
    {
        "id": "site-juhe-dataset",
        "name": "juhe.cn/dataset",
        "url": None,
        "language": "zh",
        "license": "不适用",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": False,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_ACCOUNT,
        "modules": [],
        "scale": "《法律合同审查SFT/DPO数据集2026》**仅 100 条**、美/英法域",
        "format": "网页；下载按钮为 javascript:void(0) 需注册",
        "needs_preprocess": False,
        "notes": "仅 100 条且为美/英法域，规模与法域都不支撑本项目；**不能直接下载**。",
    },
    {
        "id": "site-langhuiai",
        "name": "langhuiai.com",
        "url": None,
        "language": "zh",
        "license": "不适用",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": False,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_GATED,
        "modules": [],
        "scale": "不适用",
        "format": "企业采购 / 受控流程",
        "needs_preprocess": False,
        "notes": "企业采购受控流程，**不能直接下载**。",
    },
    {
        "id": "site-cnki-lawpro",
        "name": "lawpro.cnki.net",
        "url": None,
        "language": "zh",
        "license": "商业订阅",
        "license_status": LICENSE_UNKNOWN,
        "commercial_ok": False,
        "status": STATUS_UNAVAILABLE,
        "access": ACCESS_ACCOUNT,
        "modules": [],
        "scale": "不适用",
        "format": "CNKI 商业订阅库",
        "needs_preprocess": False,
        "notes": "CNKI 商业订阅库，**不能直接下载**；需机构订阅授权。",
    },
    # ---------------- 项目自有数据（非公开数据集，但必须同表登记） ----------------
    {
        "id": "own-samples",
        "name": "data/samples/（自建脱敏中文合同）",
        "url": None,
        "language": "zh",
        "license": _OWN,
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_CLS, M_EXT, M_RISK, M_CMP, M_REP],
        "scale": "6 份合同（sample_purchase_server 同时有 .docx/.txt）+ 1 张扫描图 sample_scan.png 及其 OCR 脏文本",
        "format": ".txt / .docx / .png",
        "needs_preprocess": True,
        "notes": "项目内已脱敏；**这是当前评测集的实际来源**，公开数据集不得覆盖它。",
    },
    {
        "id": "own-expected",
        "name": "data/expected/（人工金标）",
        "url": None,
        "language": "zh",
        "license": _OWN,
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_CLS, M_EXT, M_RISK],
        "scale": "6 个样例：must_detect / must_not_detect / fields（人读原文得出）",
        "format": "JSON",
        "needs_preprocess": False,
        "notes": "金标独立于引擎，是 `tools/evaluate.py` 的输入；不得由引擎输出反向生成。",
    },
    {
        "id": "own-legal-basis",
        "name": "data/legal_basis.json（法条白名单）",
        "url": None,
        "language": "zh",
        "license": _OWN,
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_RAG, M_RISK],
        "scale": "68 条法条（人工校对，非完整法律数据库）",
        "format": "JSON（_meta + articles）",
        "needs_preprocess": False,
        "notes": "防幻觉白名单（AC-23）：白名单外引用记「待人工复核」。**与 RAG 检索是两件事**，见方案 §6.5。",
    },
    {
        "id": "own-standard-clauses",
        "name": "data/standard_clauses.json（标准条款模板）",
        "url": None,
        "language": "zh",
        "license": _OWN,
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_CMP, M_RAG],
        "scale": "10 条标准条款（STD-01…STD-10）",
        "format": "JSON（数组）",
        "needs_preprocess": False,
        "notes": "标准比对 Agent 的比对基准；RAG 的「标准条款库」即以此为基础扩充。",
    },
    {
        "id": "own-templates",
        "name": "data/templates/（企业模板）",
        "url": None,
        "language": "zh",
        "license": _OWN,
        "license_status": LICENSE_VERIFIED,
        "commercial_ok": True,
        "status": STATUS_OK,
        "access": ACCESS_DIRECT,
        "modules": [M_CMP, M_REP, M_RAG],
        "scale": "3 份（template_commercial_general / template_labor / template_nda）",
        "format": "JSON",
        "needs_preprocess": True,
        "notes": "企业模板，可切分为「模板条款库」补充标准条款库。",
    },
]

BY_ID: Dict[str, Dict[str, Any]] = {item["id"]: item for item in DATASETS}


# =============================================================================
# 查询与展示
# =============================================================================
def get(dataset_id: str) -> Dict[str, Any]:
    """按 id 取台账条目；不存在则抛 KeyError（调用方负责给出可读错误）。"""
    if dataset_id not in BY_ID:
        raise KeyError(
            f"未知数据集 id：{dataset_id!r}；已登记：{', '.join(sorted(BY_ID))}"
        )
    return BY_ID[dataset_id]


def by_status(status: str) -> List[Dict[str, Any]]:
    return [item for item in DATASETS if item["status"] == status]


def counts() -> Dict[str, int]:
    """各状态计数（文档与自测共用；文档里的数字必须与本函数输出一致）。"""
    result = {status: 0 for status in (STATUS_OK, STATUS_LIMITED, STATUS_VERIFY, STATUS_UNAVAILABLE)}
    for item in DATASETS:
        result[item["status"]] += 1
    result["总计"] = len(DATASETS)
    # "需核实/不可用"是本任务要求如实标注的两类，单独给一个合计口径，避免各处口径不一
    result["需核实或不可用合计"] = result[STATUS_VERIFY] + result[STATUS_UNAVAILABLE]
    result["非无条件可用合计"] = (
        result[STATUS_LIMITED] + result[STATUS_VERIFY] + result[STATUS_UNAVAILABLE]
    )
    return result


def license_gate(dataset_id: str) -> Dict[str, Any]:
    """许可闸门判定：返回 `{"allow": bool, "reason": str}`。

    `allow=False` 表示该来源**不得**进入可对外交付/商用链路。判定规则只依赖台账已核实字段，
    不做任何推测：
    - `commercial_ok is False` → 禁商用（NC 或明确禁商用）；
    - `license_status in (not_declared, unknown)` → 许可未声明/未核实 → 不放行；
    - `status == 不可用` → 不放行；
    - `access == gated` → 需人工申请，脚本不自动放行。
    """
    item = get(dataset_id)
    if item["status"] == STATUS_UNAVAILABLE:
        return {"allow": False, "reason": "台账状态=不可用"}
    if item["commercial_ok"] is False:
        return {"allow": False, "reason": f"禁商用（license={item['license']}）"}
    if item["license_status"] in (LICENSE_NOT_DECLARED, LICENSE_UNKNOWN):
        return {"allow": False, "reason": f"许可未声明/未核实（license={item['license']}）"}
    if item["access"] == ACCESS_GATED:
        return {"allow": False, "reason": "gated：需人工申请，脚本不自动放行"}
    if item["license_status"] == LICENSE_PER_PAPER:
        return {"allow": False, "reason": "许可仅见于论文，商用前需人工核实"}
    return {"allow": True, "reason": f"license={item['license']}"}


# =============================================================================
# CLI
# =============================================================================
_TABLE_HEADER = ("id", "状态", "访问", "许可", "商用", "模块", "名称")


def _fmt_row(item: Dict[str, Any]) -> List[str]:
    commercial = {True: "可", False: "否", None: "未核实"}[item["commercial_ok"]]
    return [
        item["id"],
        item["status"],
        item["access"],
        item["license"],
        commercial,
        "/".join(item["modules"]) or "-",
        item["name"],
    ]


def table_markdown() -> str:
    """Markdown 台账（文档附录可直接引用；`--check-doc` 用它核对）。"""
    rows = [_TABLE_HEADER] + [tuple(_fmt_row(item)) for item in DATASETS]
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(_TABLE_HEADER))]
    lines = []
    for index, row in enumerate(rows):
        lines.append(
            "| " + " | ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)) + " |"
        )
        if index == 0:
            lines.append("|" + "|".join("-" * (widths[i] + 2) for i in range(len(widths))) + "|")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="registry", description="数据集台账（已核实事实单一真源）")
    parser.add_argument("--table", action="store_true", help="打印 Markdown 台账")
    parser.add_argument("--counts", action="store_true", help="打印状态计数（JSON）")
    parser.add_argument("--check-doc", action="store_true", help="核对文档中的台账计数")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # pragma: no cover - 老旧/特殊 stdout
            pass

    if args.counts:
        print(json.dumps(counts(), ensure_ascii=False, indent=2))
        return 0

    if args.check_doc:
        return _check_doc()

    print(table_markdown())
    return 0


def _check_doc() -> int:
    """核对文档中是否写入了与台账一致的计数与条目 id。

    只做**存在性**核对（文档是否覆盖全部 id、计数行是否一致），不做文风检查。
    """
    if not DOC_PATH.is_file():
        print(f"[registry][错误] 文档不存在：{DOC_PATH}", file=sys.stderr)
        return 3
    text = DOC_PATH.read_text(encoding="utf-8")
    data = counts()
    problems: List[str] = []
    for dataset_id in sorted(BY_ID):
        if dataset_id not in text:
            problems.append(f"文档未出现台账 id：{dataset_id}")
    marker = "<!-- registry-counts"
    if marker in text:
        block = text.split(marker, 1)[1].split("-->", 1)[0].strip()
        try:
            documented = json.loads(block)
        except json.JSONDecodeError as exc:
            problems.append(f"文档计数块不是合法 JSON：{exc}")
            documented = None
        if isinstance(documented, dict):
            for key, value in data.items():
                if documented.get(key) != value:
                    problems.append(
                        f"计数不一致 {key}：文档={documented.get(key)!r} 台账={value!r}"
                    )
    else:
        problems.append("文档缺少 <!-- registry-counts ... --> 计数块")

    if problems:
        for item in problems:
            print(f"[registry][不一致] {item}", file=sys.stderr)
        return 1
    print(f"[registry] 文档与台账一致（{data['总计']} 条，计数块已核对）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
