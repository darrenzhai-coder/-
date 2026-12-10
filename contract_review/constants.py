"""全局约定：枚举、量化标准、状态机状态。

对应验收标准 AC-1 / AC-2 / AC-8。所有枚举均与《企业合同智能审核系统》规范逐字一致，
任何下游模块（Schema 校验、质量校验、报告）都必须从这里取枚举，不得自行硬编码。
"""

from __future__ import annotations

# --- AC-1 合同类型枚举 -------------------------------------------------------
CONTRACT_TYPES = ["采购合同", "销售合同", "保密协议", "服务外包合同", "劳动合同"]
CONTRACT_TYPE_UNKNOWN = "未识别"

# --- 风险等级枚举（AC-2） ---------------------------------------------------
RISK_LEVELS = ["高", "中", "低"]

# 风险等级量化标准（规范原文，逐字保留；质量校验 Agent 以此判级）
RISK_LEVEL_STANDARD = {
    "高": "涉及无限责任、无赔偿上限、管辖在对方所在地、单方任意解约、知识产权完全归对方",
    "中": "违约金超过合同金额30%、付款条件明显不合理、保密义务过宽、验收标准模糊、自动续约",
    "低": "条款表述不严谨、定义缺失、交叉引用错误、缺少不可抗力条款",
}

# 12 类风险（风险识别 Agent 必须覆盖的闭集）
RISK_TYPES = [
    "无限责任",
    "违约金过高",
    "管辖不利",
    "付款条件不合理",
    "单方解约权",
    "保密义务过宽",
    "知识产权归属不清",
    "验收标准模糊",
    "自动续约",
    "赔偿上限缺失",
    "不可抗力缺失",
    "争议解决缺失",
]

# --- Agent 名称（统一命名，供 envelope.agent_name 使用） ---------------------
AGENT_ORCHESTRATOR = "总控调度Agent"
AGENT_PARSER = "文档解析与条款切分Agent"
AGENT_OCR = "OCR后处理Agent"
AGENT_CLASSIFIER = "合同类型分类Agent"
AGENT_EXTRACTOR = "关键要素抽取Agent"
AGENT_RISK = "风险识别与分级Agent"
AGENT_COMPARATOR = "标准条款比对Agent"
AGENT_COMPLIANCE = "合规审查Agent"
AGENT_REPORTER = "报告生成Agent"
AGENT_VALIDATOR = "质量校验Agent"
AGENT_REVISER = "多轮修改建议Agent"
AGENT_FEEDBACK = "反馈学习Agent"

ALL_AGENTS = [
    AGENT_PARSER,
    AGENT_OCR,
    AGENT_CLASSIFIER,
    AGENT_EXTRACTOR,
    AGENT_RISK,
    AGENT_COMPARATOR,
    AGENT_COMPLIANCE,
    AGENT_REPORTER,
    AGENT_VALIDATOR,
    AGENT_REVISER,
    AGENT_FEEDBACK,
]

# --- AC-8 状态机状态集 -------------------------------------------------------
STATE_INIT = "INIT"
STATE_PARSING = "PARSING"
STATE_OCR = "OCR"
STATE_CLASSIFYING = "CLASSIFYING"
STATE_EXTRACTING = "EXTRACTING"
STATE_RISK = "RISK"
STATE_COMPARING = "COMPARING"
STATE_COMPLIANCE = "COMPLIANCE"
STATE_REPORTING = "REPORTING"
STATE_VALIDATING = "VALIDATING"
STATE_DONE = "DONE"
STATE_FAILED = "FAILED"

STATES = [
    STATE_INIT,
    STATE_PARSING,
    STATE_OCR,
    STATE_CLASSIFYING,
    STATE_EXTRACTING,
    STATE_RISK,
    STATE_COMPARING,
    STATE_COMPLIANCE,
    STATE_REPORTING,
    STATE_VALIDATING,
    STATE_DONE,
    STATE_FAILED,
]

# 标准流程顺序（AC-9）；并行组内的四个状态视为同一批次
STANDARD_FLOW = [
    STATE_PARSING,
    STATE_OCR,
    STATE_CLASSIFYING,
    STATE_EXTRACTING,
    STATE_RISK,
    STATE_COMPARING,
    STATE_COMPLIANCE,
    STATE_REPORTING,
    STATE_VALIDATING,
]

# 并行组（AC-11）：合同分类、要素抽取、风险识别、标准比对
PARALLEL_GROUP = [STATE_CLASSIFYING, STATE_EXTRACTING, STATE_RISK, STATE_COMPARING]

# 状态 -> 负责 Agent
STATE_TO_AGENT = {
    STATE_PARSING: AGENT_PARSER,
    STATE_OCR: AGENT_OCR,
    STATE_CLASSIFYING: AGENT_CLASSIFIER,
    STATE_EXTRACTING: AGENT_EXTRACTOR,
    STATE_RISK: AGENT_RISK,
    STATE_COMPARING: AGENT_COMPARATOR,
    STATE_COMPLIANCE: AGENT_COMPLIANCE,
    STATE_REPORTING: AGENT_REPORTER,
    STATE_VALIDATING: AGENT_VALIDATOR,
}

# 关键状态：失败即终止（不可降级继续）
CRITICAL_STATES = [STATE_PARSING, STATE_REPORTING]

# --- 统一 envelope 状态枚举（AC-5） ------------------------------------------
STATUS_OK = "成功"
STATUS_FAILED = "失败"
STATUS_REDO = "需重做"
STATUS_ENUM = [STATUS_OK, STATUS_FAILED, STATUS_REDO]

# --- 调度器对外状态（AC-14） -------------------------------------------------
DISPATCH_RUNNING = "进行中"
DISPATCH_DONE = "已完成"
DISPATCH_REDO = "需重做"
DISPATCH_FAILED = "失败"

UNRECOGNIZED = "未识别"
