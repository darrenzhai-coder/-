"""确定性质量校验（AC-23 / AC-33）。

设计立场：**能用规则判定的，绝不用模型判定。**
本模块是"质量校验 Agent"的确定性内核——6 个 check_id 全部由代码实现，
LLM（或离线规则引擎）只负责在 prompt 中复述同一套判据。这样：

1. 结论可复现（AC-34），不随采样温度漂移；
2. 打回路由可机读（issue["agent"] 一定是规范的 Agent 名）；
3. 严重度分级使"打回"与"记警告"分离（AC-10 / AC-12 降噪约定）。

`run_checks` 只返回**未通过**项；`checks_report` 返回 6 项全量结论。

口径说明（与 docs/接口契约.md §3.3 表逐条对应）：
- CHK-HALLUC 的 legal_basis 判定分两档：**格式非法**（不是《X》第N条）判 severity=高；
  **格式合法但不在白名单**记 severity=中、文案含"待人工复核"、并附
  `needs_human_review=True`，**不触发打回**（只有 severity=高 触发打回）。
  这是 AC-33"白名单外引用标记为待人工复核，而非直接判错"的落地方式：
  该项仍作为 CHK-HALLUC 的未通过项列出（保持"白名单外=待复核"的可审计性），
  但严重度为中，因此不会打回任何 Agent。
- CHK-REPORT 的严重度：契约表同时写了"前四与总体结论缺失=高"与
  "缺失条款提醒/合规审查结论缺失=中"，两处在"缺失条款提醒"上冲突。
  本实现取**更具体的后一条**（缺失条款提醒、合规审查结论=中），
  即：合同基本信息/关键要素表/风险条款列表/总体审核结论 缺失=高。
- CHK-JSON 除 schema 合法性外，额外把 `status != 成功` 判为高：
  一个"失败/需重做"的 envelope 不是可交付输出，必须能被路由回责任 Agent（AC-10）。
- CHK-HALLUC 的 `clause_id == "全文"` 例外按**裁决 D-2 收窄**：只有
  `risk_type ∈ {赔偿上限缺失, 不可抗力缺失, 争议解决缺失}` 时放行；
  其他风险类型使用"全文"仍判幻觉（severity=高）。
  另按**裁决 D-11**：**合规审查 Agent 的全部 issue** 都放行 `clause_id == "全文"`
  （全文级合规问题本就没有单一对应条款，强制真实条款号会逼出编造编号）。
- CHK-FIELD 的 `missing_fields` 取值按**裁决 D-3 冻结为点号路径**，只能是
  `parties.party_a`、`parties.party_b`、`sign_date`、`amount`、
  `performance_period`、`dispute_resolution`；出现其他取值本身就是缺陷（severity=高）。
- CHK-CONSIST 的比对计数按**裁决 D-12**：`missing_count` 只统计
  `standard_clauses` 中 `required=true` 的"缺失"项（`required=false` 的缺失不计入），
  `deviated_count` 统计全部"偏离"项。required 从 payload 的 `standard_clauses` 读取。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import constants as C
from . import legal_basis as LB
from .schemas import validate_envelope

CHECK_IDS: List[str] = [
    "CHK-JSON",
    "CHK-FIELD",
    "CHK-LEVEL",
    "CHK-HALLUC",
    "CHK-REPORT",
    "CHK-CONSIST",
]

CHECK_NAMES: Dict[str, str] = {
    "CHK-JSON": "JSON 与 envelope 合法性",
    "CHK-FIELD": "必填字段完整性",
    "CHK-LEVEL": "风险等级合规",
    "CHK-HALLUC": "幻觉检测",
    "CHK-REPORT": "报告完整性",
    "CHK-CONSIST": "跨 Agent 一致性",
}

SEV_HIGH = "高"
SEV_MEDIUM = "中"
SEV_LOW = "低"

_LEVEL_RANK = {"高": 3, "中": 2, "低": 1}

# ---------------------------------------------------------------------------
# CHK-LEVEL：12 类风险的等级判据（与 prompts/v1_1.py 的触发条件表逐条一致）
# ---------------------------------------------------------------------------
_BASE_LEVEL: Dict[str, str] = {
    "无限责任": "高",
    "赔偿上限缺失": "高",
    "管辖不利": "高",
    "单方解约权": "高",
    "知识产权归属不清": "高",
    "违约金过高": "中",
    "付款条件不合理": "中",
    "保密义务过宽": "中",
    "验收标准模糊": "中",
    "自动续约": "中",
    "不可抗力缺失": "低",
    "争议解决缺失": "低",
}

# 文本判据（RISK_LEVEL_STANDARD 的可执行化）：命中即视为该等级的证据。
# 注意：只放"升高等级"的证据。"不超过/上限"类表述说明赔偿已被封顶，是**降险**信号，
# 不能作为"高"的证据（否则会把合规的封顶条款误判为等级错误）。
_TEXT_TRIGGERS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"无限责任|承担无限|无限赔偿|赔偿全部损失|全部损失"), "高"),
    (re.compile(r"乙方所在地|对方所在地|供方所在地|卖方所在地|相对方所在地|乙方所在地仲裁"), "高"),
    (re.compile(r"随时解除|单方解除|无需理由.{0,6}终止|无需通知即可终止"), "高"),
    (re.compile(r"知识产权.{0,6}全部归|全部归甲方|永久无偿转让"), "高"),
    (re.compile(r"永久保密|无限期保密|不因合同终止而终止|一切信息"), "中"),
    (re.compile(r"自动续约|期满自动顺延|未提出异议视为续约"), "中"),
    (re.compile(r"验收标准另行协商|以甲方满意为准|由甲方单方确定"), "中"),
    (re.compile(r"超过合同金额\s*30%|违约金.{0,10}30%"), "中"),
    (re.compile(r"不可抗力"), "低"),
    (re.compile(r"仲裁委员会|人民法院|诉讼解决|管辖"), "低"),
)

# ---------------------------------------------------------------------------
# CHK-REPORT：六章节（AC-22）与别名
# ---------------------------------------------------------------------------
REPORT_SECTIONS: Tuple[str, ...] = (
    "合同基本信息",
    "关键要素表",
    "风险条款列表",
    "缺失条款提醒",
    "合规审查结论",
    "总体审核结论",
)

_SECTION_ALIASES: Dict[str, Tuple[str, ...]] = {
    "合同基本信息": ("合同基本信息", "基本信息"),
    "关键要素表": ("关键要素表", "关键要素"),
    "风险条款列表": ("风险条款列表", "风险条款清单", "风险条款", "风险列表"),
    "缺失条款提醒": ("缺失条款提醒", "缺失条款提示", "缺失条款"),
    "合规审查结论": ("合规审查结论", "合规审查", "合规结论"),
    "总体审核结论": ("总体审核结论", "总体结论", "审核结论"),
}

# 前四与总体结论中，真正按"高"处理的三项（见模块 docstring 的冲突裁决）
_REPORT_SECTION_SEVERITY: Dict[str, str] = {
    "合同基本信息": SEV_HIGH,
    "关键要素表": SEV_HIGH,
    "风险条款列表": SEV_HIGH,
    "缺失条款提醒": SEV_MEDIUM,
    "合规审查结论": SEV_MEDIUM,
    "总体审核结论": SEV_HIGH,
}

# ---------------------------------------------------------------------------
# CHK-HALLUC：条款编号 / 法条引用
# ---------------------------------------------------------------------------
# 缺席类风险的哨兵 clause_id（裁决 D-2：仅这三类放行，其他风险类型用"全文"仍判幻觉）
ABSENCE_RISK_TYPES: Tuple[str, ...] = ("赔偿上限缺失", "不可抗力缺失", "争议解决缺失")
ABSENCE_CLAUSE_ID = "全文"
# legal_basis 中的显式"待人工复核"标记：Agent 按提示词要求声明，属正确行为，不算幻觉
_HUMAN_REVIEW_MARKERS = ("人工复核", "待复核", "需复核", "无法确认")

# CHK-FIELD（裁决 D-3）：missing_fields 取值冻结为点号路径，且只能是这 6 个
MISSING_FIELD_PATHS: Tuple[str, ...] = (
    "parties.party_a",
    "parties.party_b",
    "sign_date",
    "amount",
    "performance_period",
    "dispute_resolution",
)

# 要素字段 → 中文可读名（仅用于生成建议文案；判定一律以点号路径为准）
_ELEMENT_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("parties.party_a", "甲方名称"),
    ("parties.party_b", "乙方名称"),
    ("sign_date", "签署日期"),
    ("amount", "合同金额"),
    ("performance_period", "履行期限"),
    ("dispute_resolution", "争议解决方式"),
)


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------
def _issue(
    check_id: str,
    agent: str,
    severity: str,
    issue: str,
    suggestion: str,
    detail: str,
    **extra: Any,
) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "check_id": check_id,
        "check_name": CHECK_NAMES[check_id],
        "passed": False,
        "agent": agent,
        "severity": severity,
        "issue": issue,
        "suggestion": suggestion,
        "detail": detail,
    }
    item.update(extra)
    return item


def _upstream_outputs(payload: Dict[str, Any]) -> Dict[str, Any]:
    """取上游 envelope；**忽略质量校验 Agent 自身**（校验器不校验自己）。"""
    raw = payload.get("agent_outputs") or {}
    if not isinstance(raw, dict):
        return {}
    return {
        name: env
        for name, env in raw.items()
        if name != C.AGENT_VALIDATOR
    }


def _out(envelope: Any) -> Dict[str, Any]:
    if isinstance(envelope, dict):
        out = envelope.get("output")
        if isinstance(out, dict):
            return out
    return {}


def _status(envelope: Any) -> Optional[str]:
    if isinstance(envelope, dict):
        status = envelope.get("status")
        return status if isinstance(status, str) else None
    return None


def _ok(envelope: Any) -> bool:
    """envelope 存在且状态为"成功"时才做业务校验。

    失败/需重做的 envelope 已由 CHK-JSON 记录为高严重度问题并路由打回，
    此处不再重复产生业务问题，避免"一次故障 = 多条打回"的噪声。
    """
    return isinstance(envelope, dict) and _status(envelope) == C.STATUS_OK


def _as_list(value: Any) -> List[Any]:
    return list(value) if isinstance(value, list) else []


def _clause_ids(clauses: Any) -> set:
    ids = set()
    for clause in _as_list(clauses):
        if isinstance(clause, dict):
            cid = clause.get("clause_id")
            if isinstance(cid, str) and cid.strip():
                ids.add(cid.strip())
    return ids


def _standard_ids(standard_clauses: Any) -> set:
    ids = set()
    for clause in _as_list(standard_clauses):
        if isinstance(clause, dict):
            cid = clause.get("standard_clause_id")
            if isinstance(cid, str) and cid.strip():
                ids.add(cid.strip())
    return ids


def _lookup_path(data: Any, path: str) -> Tuple[Any, bool]:
    current = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None, False
        current = current[part]
    return current, True


def _element_is_null(entry: Any) -> bool:
    if entry is None:
        return True
    if isinstance(entry, dict):
        return entry.get("value") is None
    return False


def _norm_field(name: Any) -> str:
    """归一化 missing_fields 取值：去空格、统一小写、斜杠/中划线视作点号。"""
    if not isinstance(name, str):
        return ""
    text = name.strip().lower().replace(" ", "").replace("／", "/").replace("-", "_")
    text = text.replace("/", ".")
    return text


def _missing_contains(missing_fields: Sequence[Any], path: str) -> bool:
    """missing_fields 中是否登记了冻结点号路径（裁决 D-3：按点号路径精确匹配）。"""
    target = _norm_field(path)
    return any(_norm_field(raw) == target for raw in missing_fields)


def _max_level(levels: Sequence[str]) -> Optional[str]:
    best: Optional[str] = None
    for level in levels:
        if level not in _LEVEL_RANK:
            continue
        if best is None or _LEVEL_RANK[level] > _LEVEL_RANK[best]:
            best = level
    return best


def _required_map(standard_clauses: Any) -> Dict[str, bool]:
    """标准条款 → 是否必填（裁决 D-12）。

    只在显式写 `required: false` 时视为非必填；缺该键按必填处理（保守口径）。
    """
    result: Dict[str, bool] = {}
    for item in _as_list(standard_clauses):
        if not isinstance(item, dict):
            continue
        cid = item.get("standard_clause_id")
        if isinstance(cid, str) and cid.strip():
            result[cid.strip()] = item.get("required") is not False
    return result


def _check_basis(citation: Any, where: str, agent: str) -> List[Dict[str, Any]]:
    """法条引用判定：格式非法=高；格式合法但白名单外=中"待人工复核"。"""
    if citation is None:
        return []
    text = str(citation).strip()
    if not text:
        return [
            _issue(
                "CHK-HALLUC",
                agent,
                SEV_HIGH,
                f"{where} 的 legal_basis 为空",
                "补充具体法条引用（格式：《民法典》第584条）",
                f"{where}: legal_basis=''",
            )
        ]
    if any(marker in text for marker in _HUMAN_REVIEW_MARKERS):
        # Agent 按提示词要求显式声明"需人工复核"，属正确行为，不算幻觉
        return []
    if not LB.format_ok(text):
        return [
            _issue(
                "CHK-HALLUC",
                agent,
                SEV_HIGH,
                f"{where} 的法条引用格式非法：{text}",
                "改为《法律名》第N条 的标准格式；无法确定时填“需人工复核”",
                f"{where}: format_ok=False, citation={text!r}",
            )
        ]
    if LB.lookup(text) is None:
        return [
            _issue(
                "CHK-HALLUC",
                agent,
                SEV_MEDIUM,
                f"{where} 引用的法条不在白名单内，待人工复核：{text}",
                "人工确认该条号真实且适用；确认后加入 data/legal_basis.json 白名单",
                f"{where}: 白名单外引用 {text!r}",
                needs_human_review=True,
            )
        ]
    return []


# ---------------------------------------------------------------------------
# 六项检查
# ---------------------------------------------------------------------------
def _check_json(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    for agent, envelope in _upstream_outputs(payload).items():
        if not isinstance(envelope, dict):
            issues.append(
                _issue(
                    "CHK-JSON",
                    agent,
                    SEV_HIGH,
                    f"{agent} 的输出不是 JSON 对象（实际 {type(envelope).__name__}）",
                    "重新调用该 Agent，并强制 JSON 输出",
                    f"agent={agent}, type={type(envelope).__name__}",
                )
            )
            continue
        try:
            errors = validate_envelope(agent, envelope)
        except KeyError as exc:  # 未注册 output Schema 的 Agent 名
            errors = [f"未注册输出 Schema：{exc}"]
        if errors:
            issues.append(
                _issue(
                    "CHK-JSON",
                    agent,
                    SEV_HIGH,
                    f"{agent} 的输出未通过 envelope Schema 校验（{len(errors)} 项）",
                    "按统一 envelope 六字段与 output Schema 重新输出",
                    "；".join(errors[:5]),
                )
            )
            continue
        status = _status(envelope)
        if status != C.STATUS_OK:
            issues.append(
                _issue(
                    "CHK-JSON",
                    agent,
                    SEV_HIGH,
                    f"{agent} 的输出状态为“{status}”，不是可交付的成功输出",
                    "重新调用该 Agent；持续失败时按降级策略记录 warnings",
                    f"agent={agent}, status={status}, errors={_as_list(envelope.get('errors'))[:2]}",
                )
            )
    return issues


def _check_field(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    outputs = _upstream_outputs(payload)
    extractor = outputs.get(C.AGENT_EXTRACTOR)
    if not _ok(extractor):
        return []
    out = _out(extractor)
    missing_fields = _as_list(out.get("missing_fields"))
    issues: List[Dict[str, Any]] = []

    # 裁决 D-3：missing_fields 取值只能是 6 个冻结点号路径，出现其他取值本身就是缺陷
    for raw in missing_fields:
        norm = _norm_field(raw)
        if norm not in MISSING_FIELD_PATHS:
            issues.append(
                _issue(
                    "CHK-FIELD",
                    C.AGENT_EXTRACTOR,
                    SEV_HIGH,
                    f"missing_fields 出现非法取值：{raw!r}",
                    "取值必须为冻结点号路径之一：" + "、".join(MISSING_FIELD_PATHS),
                    f"missing_fields={missing_fields}",
                )
            )

    for path, label in _ELEMENT_FIELDS:
        entry, present = _lookup_path(out, path)
        if not present:
            continue  # 键缺失已由 CHK-JSON 的 required 校验覆盖
        is_null = _element_is_null(entry)
        registered = _missing_contains(missing_fields, path)
        if is_null and not registered:
            issues.append(
                _issue(
                    "CHK-FIELD",
                    C.AGENT_EXTRACTOR,
                    SEV_HIGH,
                    f"要素 {path}（{label}）的值为 null，但未登记到 missing_fields",
                    f"将 \"{path}\" 写入 missing_fields，并在 note 标注“未识别”",
                    f"path={path}, missing_fields={missing_fields}",
                )
            )
        elif (not is_null) and registered:
            issues.append(
                _issue(
                    "CHK-FIELD",
                    C.AGENT_EXTRACTOR,
                    SEV_HIGH,
                    f"要素 {path}（{label}）已有取值，却仍被登记在 missing_fields",
                    f"从 missing_fields 中移除 \"{path}\"",
                    f"path={path}, missing_fields={missing_fields}",
                )
            )
    return issues


def _check_level(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    outputs = _upstream_outputs(payload)
    risk_env = outputs.get(C.AGENT_RISK)
    if not _ok(risk_env):
        return []
    risks = _as_list(_out(risk_env).get("risks"))
    issues: List[Dict[str, Any]] = []

    for index, risk in enumerate(risks):
        if not isinstance(risk, dict):
            continue
        risk_type = risk.get("risk_type")
        reported = risk.get("level")
        base = _BASE_LEVEL.get(risk_type)
        text = " ".join(
            str(risk.get(key) or "") for key in ("original_text", "reason", "suggestion")
        )
        hits = [level for pattern, level in _TEXT_TRIGGERS if pattern.search(text)]
        expected = _max_level([lv for lv in [base, *hits] if lv])
        if expected is None or reported not in _LEVEL_RANK:
            continue
        if reported != expected:
            issues.append(
                _issue(
                    "CHK-LEVEL",
                    C.AGENT_RISK,
                    SEV_HIGH,
                    f"第{index + 1}条风险（{risk_type}，条款 {risk.get('clause_id')}）等级为“{reported}”，"
                    f"按判据应为“{expected}”",
                    f"将 level 改为“{expected}”，或在 reason 中给出支持“{reported}”的判据",
                    f"risk_type={risk_type}, reported={reported}, expected={expected}, base={base}, text_hits={hits}",
                )
            )
    return issues


def _check_halluc(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    outputs = _upstream_outputs(payload)
    clauses = payload.get("clauses")
    clause_ids = _clause_ids(clauses)
    standard_ids = _standard_ids(payload.get("standard_clauses"))
    issues: List[Dict[str, Any]] = []

    def clause_ok(cid: Any, risk_type: Any = None) -> bool:
        if cid is None:
            return False
        text = str(cid).strip()
        if text in clause_ids:
            return True
        # 裁决 D-2：仅缺席类风险可用哨兵值"全文"
        return text == ABSENCE_CLAUSE_ID and risk_type in ABSENCE_RISK_TYPES

    risk_env = outputs.get(C.AGENT_RISK)
    if _ok(risk_env):
        for index, risk in enumerate(_as_list(_out(risk_env).get("risks"))):
            if not isinstance(risk, dict):
                continue
            cid = risk.get("clause_id")
            if not clause_ok(cid, risk.get("risk_type")):
                hint = (
                    "缺席类风险（" + "、".join(ABSENCE_RISK_TYPES) + "）可用“全文”；"
                    "其他风险必须给出真实条款编号"
                )
                issues.append(
                    _issue(
                        "CHK-HALLUC",
                        C.AGENT_RISK,
                        SEV_HIGH,
                        f"风险[{index + 1}]（{risk.get('risk_type')}）引用了不存在的条款编号：{cid!r}",
                        hint,
                        f"clause_id={cid!r}, risk_type={risk.get('risk_type')!r}, "
                        f"合法编号={sorted(clause_ids)}",
                    )
                )
            issues.extend(
                _check_basis(risk.get("legal_basis"), f"风险[{index + 1}]", C.AGENT_RISK)
            )

    cmp_env = outputs.get(C.AGENT_COMPARATOR)
    if _ok(cmp_env):
        for index, item in enumerate(_as_list(_out(cmp_env).get("comparisons"))):
            if not isinstance(item, dict):
                continue
            sid = item.get("standard_clause_id")
            # 未提供标准条款模板时无可比对的真值，不判错
            if standard_ids and sid is not None and str(sid).strip() not in standard_ids:
                issues.append(
                    _issue(
                        "CHK-HALLUC",
                        C.AGENT_COMPARATOR,
                        SEV_HIGH,
                        f"比对[{index + 1}]引用了不存在的标准条款编号：{sid!r}",
                        "改为 data/standard_clauses.json 中真实存在的 standard_clause_id",
                        f"standard_clause_id={sid!r}, 合法编号={sorted(standard_ids)}",
                    )
                )
            issues.extend(
                _check_basis(item.get("legal_basis"), f"比对[{index + 1}]", C.AGENT_COMPARATOR)
            )

    cmp_env_c = outputs.get(C.AGENT_COMPLIANCE)
    if _ok(cmp_env_c):
        for index, item in enumerate(_as_list(_out(cmp_env_c).get("compliance_issues"))):
            if not isinstance(item, dict):
                continue
            cid = item.get("clause_id")
            # 裁决 D-11：合规审查的全文级 issue（个人信息处理约定缺失、竞业限制、
            # 排他性采购、回扣、缺章缺签等）本就没有单一对应条款，强制真实条款号
            # 反而会逼出编造编号，因此合规问题一律放行"全文"。
            if not clause_ok(cid) and str(cid).strip() != ABSENCE_CLAUSE_ID:
                issues.append(
                    _issue(
                        "CHK-HALLUC",
                        C.AGENT_COMPLIANCE,
                        SEV_HIGH,
                        f"合规问题[{index + 1}]引用了不存在的条款编号：{cid!r}",
                        "改为条款列表中真实存在的 clause_id；全文级问题可填“全文”",
                        f"clause_id={cid!r}, 合法编号={sorted(clause_ids)}",
                    )
                )
            issues.extend(
                _check_basis(item.get("legal_basis"), f"合规问题[{index + 1}]", C.AGENT_COMPLIANCE)
            )
    return issues


def _check_report(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    outputs = _upstream_outputs(payload)
    reporter = outputs.get(C.AGENT_REPORTER)
    if not _ok(reporter):
        return []
    out = _out(reporter)
    markdown = out.get("report_markdown")
    markdown = markdown if isinstance(markdown, str) else ""
    sections = [s for s in _as_list(out.get("sections")) if isinstance(s, str)]
    sections_text = " ".join(sections)
    issues: List[Dict[str, Any]] = []

    for section in REPORT_SECTIONS:
        aliases = _SECTION_ALIASES[section]
        in_markdown = any(alias in markdown for alias in aliases)
        in_sections = any(alias in sections_text for alias in aliases)
        severity = _REPORT_SECTION_SEVERITY[section]
        if not in_markdown and not in_sections:
            issues.append(
                _issue(
                    "CHK-REPORT",
                    C.AGENT_REPORTER,
                    severity,
                    f"报告缺少章节：{section}",
                    f"补齐“{section}”章节后重新生成报告",
                    f"section={section}, sections={sections}, markdown_chars={len(markdown)}",
                )
            )
        elif in_markdown and not in_sections:
            issues.append(
                _issue(
                    "CHK-REPORT",
                    C.AGENT_REPORTER,
                    SEV_MEDIUM,
                    f"报告正文含“{section}”，但 sections 未列出该章节",
                    "把实际生成的章节标题补进 sections，保证元数据与正文一致",
                    f"section={section}, sections={sections}",
                )
            )
        elif in_sections and not in_markdown:
            issues.append(
                _issue(
                    "CHK-REPORT",
                    C.AGENT_REPORTER,
                    SEV_MEDIUM,
                    f"sections 声明了“{section}”，但报告正文中没有该章节内容",
                    "补齐正文内容，或从 sections 中移除未生成的章节",
                    f"section={section}, sections={sections}, markdown_chars={len(markdown)}",
                )
            )
    return issues


def _check_consist(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    outputs = _upstream_outputs(payload)
    issues: List[Dict[str, Any]] = []
    risks: List[Dict[str, Any]] = []
    comparisons: List[Dict[str, Any]] = []

    risk_env = outputs.get(C.AGENT_RISK)
    if _ok(risk_env):
        out = _out(risk_env)
        risks = [r for r in _as_list(out.get("risks")) if isinstance(r, dict)]
        summary = out.get("risk_summary")
        if isinstance(summary, dict):
            actual = {"high": 0, "medium": 0, "low": 0}
            for risk in risks:
                level = risk.get("level")
                if level == "高":
                    actual["high"] += 1
                elif level == "中":
                    actual["medium"] += 1
                elif level == "低":
                    actual["low"] += 1
            for key, level_name in (("high", "高"), ("medium", "中"), ("low", "低")):
                declared = summary.get(key)
                if declared != actual[key]:
                    issues.append(
                        _issue(
                            "CHK-CONSIST",
                            C.AGENT_RISK,
                            SEV_HIGH,
                            f"risk_summary.{key}={declared!r}，但 risks 中“{level_name}”风险实际为 {actual[key]} 条",
                            "按 risks 数组实际条数重算 risk_summary",
                            f"declared={declared}, actual={actual[key]}, risks={len(risks)}",
                        )
                    )

    cmp_env = outputs.get(C.AGENT_COMPARATOR)
    if _ok(cmp_env):
        out = _out(cmp_env)
        comparisons = [c for c in _as_list(out.get("comparisons")) if isinstance(c, dict)]
        # 裁决 D-12：missing_count 只统计 required=true 的缺失项；deviated_count 统计全部偏离项。
        # required 从 payload 的 standard_clauses 读取（该键已在 §3.3 的 payload 契约里）；
        # 未提供该标准条款或未写 required 时按"必填"处理（保守口径，与提示词一致）。
        required_map = _required_map(payload.get("standard_clauses"))
        actual_missing = sum(
            1
            for c in comparisons
            if c.get("status") == "缺失"
            and required_map.get(str(c.get("standard_clause_id") or "").strip(), True)
        )
        actual_deviated = sum(1 for c in comparisons if c.get("status") == "偏离")
        declared_missing = out.get("missing_count")
        declared_deviated = out.get("deviated_count")
        if declared_missing != actual_missing:
            issues.append(
                _issue(
                    "CHK-CONSIST",
                    C.AGENT_COMPARATOR,
                    SEV_HIGH,
                    f"missing_count={declared_missing!r}，但 comparisons 中 required=true 的“缺失”项实际为 {actual_missing} 条",
                    "按 required=true 的“缺失”项重算 missing_count（required=false 的缺失不计入）",
                    f"declared={declared_missing}, actual={actual_missing}, "
                    f"required_map={required_map}",
                )
            )
        if declared_deviated != actual_deviated:
            issues.append(
                _issue(
                    "CHK-CONSIST",
                    C.AGENT_COMPARATOR,
                    SEV_HIGH,
                    f"deviated_count={declared_deviated!r}，但 comparisons 中“偏离”项实际为 {actual_deviated} 条",
                    "按 comparisons 实际计数重算 deviated_count",
                    f"declared={declared_deviated}, actual={actual_deviated}",
                )
            )

    reporter = outputs.get(C.AGENT_REPORTER)
    if _ok(reporter) and risks:
        markdown = _out(reporter).get("report_markdown")
        markdown = markdown if isinstance(markdown, str) else ""
        if not markdown.strip():
            issues.append(
                _issue(
                    "CHK-CONSIST",
                    C.AGENT_REPORTER,
                    SEV_HIGH,
                    "报告正文为空，无法确认覆盖高风险条款",
                    "重新生成报告正文",
                    "report_markdown 为空",
                )
            )
        else:
            for risk in risks:
                if risk.get("level") != "高":
                    continue
                cid = str(risk.get("clause_id") or "")
                rtype = str(risk.get("risk_type") or "")
                if cid and cid in markdown:
                    continue
                if rtype and rtype in markdown:
                    continue
                issues.append(
                    _issue(
                        "CHK-CONSIST",
                        C.AGENT_REPORTER,
                        SEV_HIGH,
                        f"报告未覆盖高风险条款：{cid or '（未标注条款）'} / {rtype or '（未标注类型）'}",
                        "在总体审核结论中逐条列出全部高风险条款（含条款编号与风险类型）",
                        f"clause_id={cid!r}, risk_type={rtype!r}",
                    )
                )
    return issues


_CHECKS = (
    ("CHK-JSON", _check_json),
    ("CHK-FIELD", _check_field),
    ("CHK-LEVEL", _check_level),
    ("CHK-HALLUC", _check_halluc),
    ("CHK-REPORT", _check_report),
    ("CHK-CONSIST", _check_consist),
)


def _run(payload: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    payload = payload if isinstance(payload, dict) else {}
    return {check_id: list(fn(payload)) for check_id, fn in _CHECKS}


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------
def run_checks(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """只返回**未通过**项。

    每项键：check_id, check_name, passed(False), agent, severity(高/中/低),
    issue, suggestion, detail（白名单外法条额外带 needs_human_review=True）。

    调用方（ValidatorAgent / Orchestrator）应只按 `severity == "高"` 触发打回。
    """
    results = _run(payload)
    failed: List[Dict[str, Any]] = []
    for check_id in CHECK_IDS:
        failed.extend(results.get(check_id, []))
    return failed


def checks_report(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """返回全部 6 项的结果：check_id, name, passed(bool), detail。"""
    results = _run(payload)
    report: List[Dict[str, Any]] = []
    for check_id in CHECK_IDS:
        issues = results.get(check_id, [])
        high = sum(1 for item in issues if item.get("severity") == SEV_HIGH)
        medium = sum(1 for item in issues if item.get("severity") == SEV_MEDIUM)
        low = sum(1 for item in issues if item.get("severity") == SEV_LOW)
        if issues:
            detail = (
                f"未通过：共 {len(issues)} 项（高{high}/中{medium}/低{low}）；"
                + "；".join(str(item.get("issue", ""))[:80] for item in issues[:3])
            )
        else:
            detail = "通过"
        report.append(
            {
                "check_id": check_id,
                "name": CHECK_NAMES[check_id],
                "passed": not issues,
                "detail": detail,
            }
        )
    return report


def high_severity_issues(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """便捷函数：只取 severity=高 的未通过项（打回判据）。"""
    return [item for item in run_checks(payload) if item.get("severity") == SEV_HIGH]
