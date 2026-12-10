"""契约 §10.4 指标评测：分类准确率、要素字段级 F1、风险召回/精准、报告完整性。

本模块是**命题量化指标的唯一定义处**：CLI `evaluate`、Web `/api/metrics`、文档引用
的 `metrics` 结构（契约 §10.4 冻结）都由 `evaluate()` 产出。任何"顺手修正"口径的行为
都会让历史指标不可复现，因此下面把每一条口径的理由写死在这里。

## 口径与理由（逐字实现契约 §10.4 的表格）

1. **要素 F1 只统计金标已覆盖的字段**。命中判定 = 金标值非空、预测值非空，且
   「归一化后互相包含」或（金额字段）「金额数值相等」；归一化 = 去空白与标点、全角转半角。
   金标为 `null` 的字段**既不计 TP 也不计 FP/FN**（不计入分母）。
   理由：金标由人工读合同得出，未确认的字段填 `null` 表示"人工未覆盖"，不表示"此处应为空"。
   把 `null` 计入分母，等于用金标的空白去惩罚引擎的正常抽取，F1 会随**金标覆盖率**波动，
   而不是随**引擎质量**波动。
   ⇒ 直接推论：`elements.micro.fp` 恒为 0，`precision` 在 `tp>0` 时为 1.0。
     这不是"抽取没有错误"，而是本口径下 precision 无法度量"多抽"（要度量必须提高金标覆盖率）。
     因此 `elements` 的阈值只应看 F1（契约 §10.4 也只给了 `elements_f1`）。

2. **风险匹配粒度是 `(risk_type, clause_id)`**，同一 `clause_id` 的同类型重复预测按 1 计。
   理由：风险是"条款级"结论。同一条款重复报同一种风险，既不构成新的检出，也不构成新的误报；
   按条数累计会让"多报几次"人为抬高 TP、压低 precision。

3. **预测项既不在 `must_detect`、其 `risk_type` 也不在 `must_not_detect` → 记 `unlabeled`，不计 FP。**
   理由：金标是"必检清单 + 明确误报清单"，**不是穷尽清单**（12 类风险闭集里，金标只标注
   该样例真实存在/明确不存在的项）。把"金标没提到的风险"一律记 FP，会让 precision 随
   **金标完备度**虚低，而不是随**引擎误报**下降 —— 那样 precision 就不再是引擎指标。
   ⇒ `precision = TP/(TP+FP)` 中的 FP **只包含明确误报**（`must_not_detect`）。

3b. **`clause_mismatch`（§10.4 追加字段，为可解释性而加，不改变上面任何口径）**：
   类型命中了金标某条 `must_detect`、但 `clause_id` 没落到金标位置的预测条数。
   这些项仍记 `unlabeled`、不计 FP —— 口径保持不变以保证历史指标可比。
   为什么必须单独可见：按口径 3，"类型对、位置错"的预测不扣 precision，于是
   `precision = 100%` 实际只约束"不得出现 `must_not_detect` 里的类型"，
   **完全不约束条款位置**；金标恰好没列 must_not_detect 时，误报会被完全掩盖。
   `clause_mismatch` 把位置准确性单独量出来，report 里也要明写这句限制。
   计数规则：金标为该类型**指定了**条款号才算（金标写"全文"的类型不参与）；
   已被通配金标项消费掉的预测不计（它已经是某条金标的 TP，重复计会双重惩罚）。

4. **金标 `clause_id` 为空/缺失/`全文` 时按通配处理**（只按 `risk_type` 匹配）。
   理由：缺席类风险（不可抗力缺失/争议解决缺失/赔偿上限缺失）在契约 §6 与
   `quality.ABSENCE_CLAUSE_ID`（"全文"）中被约定为全文级结论，人工金标可能不写 `clause_id`；
   若按字面 `(risk_type, "全文")` 硬匹配，会把**已识别**记成漏报。
   ⇒ 这是对 §10.4 粒度的**唯一收窄**，仅作用于金标侧的空/全文值，预测侧仍按原文 `clause_id` 归一化。

5. **分母为 0 时 precision/recall 记 0.0**（契约 §10.4 明确要求）。本实现不加 `null` 额外键，
   因为 `metrics` 结构是冻结的；"无法计算"与"算出来是 0"在 JSON 里不可区分，这是一个已知歧义
   （见模块末尾"已知歧义"）。

6. **报告完整性只统计"6 章节齐全的样例数"**，不参与 `pass` 判定（契约 §10.4 的 `pass` 只有三项）。

7. **不做四舍五入**：`metrics` 存原始浮点，保证逐位可复现；展示层由 `metrics_markdown` 格式化。

8. 样例不在金标中时：分类计为**不正确**（口径是"预测==金标的样例数/总样例数"，缺失即不等），
   要素与风险按"金标为空"处理（无 TP/FN），并在 `classification.per_sample[].gold_missing` 标记。

## 已知歧义（需 Lead 决策，本模块按上述取字面实现，未擅自扩展）
- §10.4 写"分母为 0 时记 0.0 **并置 null 标记**"，但冻结结构里没有放该标记的键位。
- §10.4 只写了"归一化后互相包含"，未给日期等价规则：金标 `2026-01-01` 与预测
  `2026年1月1日` 归一化后互不包含 ⇒ 记 FN。这是口径本身的结果，本模块**不擅自加**日期等价。
- 同一 `risk_type` 同时出现在 `must_detect` 与 `must_not_detect` 时：先做精确命中（TP），
  剩余预测项才计 FP。金标自相矛盾时以"必检优先"为准。
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 章节名单一来源：quality.REPORT_SECTIONS（契约 §10.4 "六章节"）。
# 缺席类风险的 clause_id 约定值同样取自 quality（契约 §6），避免两处硬编码漂移。
from .quality import ABSENCE_CLAUSE_ID, REPORT_SECTIONS

__all__ = [
    "ELEMENT_FIELDS",
    "THRESHOLDS",
    "evaluate",
    "metrics_markdown",
    "check_thresholds",
    "normalize_text",
    "amount_equal",
]

# 契约 §10.4 / §10.4-2：要素字段名固定
ELEMENT_FIELDS: Tuple[str, ...] = (
    "party_a",
    "party_b",
    "sign_date",
    "amount",
    "performance_period",
    "dispute_resolution",
)

# 契约 §10.4 冻结阈值
THRESHOLDS: Dict[str, float] = {
    "classification_accuracy": 0.85,
    "elements_f1": 0.80,
    "risks_recall": 0.75,
    "risks_precision": 0.75,
}

# 章节别名表：与 quality._SECTION_ALIASES 保持一致（tools/selfcheck_eval.py 会断言一致）。
# 报告正文是 Markdown，章节标题可能是"合同基本信息"也可能简写成"基本信息"。
_SECTION_ALIASES: Dict[str, Tuple[str, ...]] = {
    "合同基本信息": ("合同基本信息", "基本信息"),
    "关键要素表": ("关键要素表", "关键要素"),
    "风险条款列表": ("风险条款列表", "风险条款清单", "风险条款", "风险列表"),
    "缺失条款提醒": ("缺失条款提醒", "缺失条款提示", "缺失条款"),
    "合规审查结论": ("合规审查结论", "合规审查", "合规结论"),
    "总体审核结论": ("总体审核结论", "总体结论", "审核结论"),
}

# 金标 clause_id 中表示"全文级结论"的写法（契约 §6 / quality.ABSENCE_CLAUSE_ID）
_WILDCARD_CLAUSE_VALUES = {
    "",
    "全文",
    "全篇",
    "合同全文",
    "全文级",
    "n/a",
    "na",
    "null",
    "none",
    "-",
}

_AMOUNT_RE = re.compile(
    # 千分位分支必须放在前面：否则 "1,800,000.00" 会在 pos0 先被 `\d+` 吃成 "1"。
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(亿元|百万元|万元|亿|万|千元|千|元)?"
)
_CN_NUMBER_RE = re.compile(r"([零〇一壹二贰两三叁四肆五伍六陆七柒八捌九玖十拾百佰千仟万亿]+)")

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "壹": 1, "二": 2, "贰": 2, "两": 2,
    "三": 3, "叁": 3, "四": 4, "肆": 4, "五": 5, "伍": 5, "六": 6, "陆": 6,
    "七": 7, "柒": 7, "八": 8, "捌": 8, "九": 9, "玖": 9,
}
_CN_SMALL_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}
_CN_BIG_UNITS = {"万": 10000, "亿": 100000000}
_UNIT_MULTIPLIER = {
    "亿元": 100000000, "亿": 100000000, "百万元": 1000000, "万元": 10000,
    "万": 10000, "千元": 1000, "千": 1000, "元": 1,
}


# ---------------------------------------------------------------------------
# 归一化与命中判定（契约 §10.4：归一化 = 去除空白与标点、全角转半角）
# ---------------------------------------------------------------------------
def normalize_text(value: Any) -> str:
    """按契约 §10.4 归一化：NFKC 全角转半角 → 去除空白 → 去除标点。

    标点判定用 Unicode 类别（P* 标点、Z* 分隔符）而不是字符白名单，
    这样中文标点（，。、《》""—…）与半角标点一并去除，不留死角。
    注意：货币符号（￥¥，类别 S*）**不在**"标点"范围内，故保留；
    金额的跨写法相等由 `amount_equal()` 的数值比较负责。
    """
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    return "".join(
        ch for ch in text
        if not ch.isspace() and unicodedata.category(ch)[0] != "P"
    )


def _cn_number_to_int(text: str) -> Optional[int]:
    """中文数字（含大写壹贰叁）转整数；无法解析返回 None。"""
    total = 0
    section = 0
    number = 0
    seen = False
    for ch in text:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
            seen = True
        elif ch in _CN_SMALL_UNITS:
            unit = _CN_SMALL_UNITS[ch]
            section += (number or 1) * unit
            number = 0
            seen = True
        elif ch in _CN_BIG_UNITS:
            section = (section + number) * _CN_BIG_UNITS[ch]
            total += section
            section = 0
            number = 0
            seen = True
        else:
            return None
    if not seen:
        return None
    return total + section + number


def parse_amount(value: Any) -> Optional[float]:
    """从任意金额写法中解析数值（元）。解析不出返回 None。

    支持：`人民币100万元`、`1000000元`、`1,800,000.00元`、`￥1,800,000.00`、
    `壹佰捌拾万元整`、`一万元`。

    **必须在"去标点"之前抽数字**：`normalize_text` 按契约 §10.4 要"去除标点"，
    而小数点 `.` 与千分位逗号 `,` 都是标点 —— 先归一化再抽数字会把
    `1,800,000.00` 压成 `180000000`（整数位与小数位直接拼接，放大 100 倍），
    `0.05万元` 压成 `005万元`（放大 100 倍）。因此这里对 NFKC 后的**原始串**做
    数字抽取（保留千分位与小数点结构），只有中文数字分支才用归一化文本。
    归一化口径本身不改（`element_hit` 的"互相包含"仍按 §10.4 逐字实现）。
    """
    raw = unicodedata.normalize("NFKC", str(value)) if value is not None else ""
    if not raw.strip():
        return None
    match = _AMOUNT_RE.search(raw)
    if match:
        try:
            number = float(match.group(1).replace(",", ""))
        except ValueError:  # pragma: no cover - 正则已保证可转换
            return None
        unit = match.group(2)
        return number * _UNIT_MULTIPLIER.get(unit, 1) if unit else number
    text = normalize_text(value)
    match = _CN_NUMBER_RE.search(text)
    if match:
        number = _cn_number_to_int(match.group(1))
        if number is None:
            return None
        tail = text[match.end():match.end() + 1]
        return float(number) * _UNIT_MULTIPLIER.get(tail, 1)
    return None


def amount_equal(gold_value: Any, pred_value: Any) -> bool:
    """金额数值相等（契约 §10.4 的第二个命中条件）。"""
    left = parse_amount(gold_value)
    right = parse_amount(pred_value)
    if left is None or right is None:
        return False
    return abs(left - right) < 1e-6


def element_hit(field: str, gold_value: Any, pred_value: Any) -> bool:
    """要素字段级命中判定（契约 §10.4，仅两个条件）。"""
    if gold_value is None or pred_value is None:
        return False
    gold_norm = normalize_text(gold_value)
    pred_norm = normalize_text(pred_value)
    if not gold_norm or not pred_norm:
        return False
    if gold_norm in pred_norm or pred_norm in gold_norm:
        return True
    if field == "amount" and amount_equal(gold_value, pred_value):
        return True
    return False


def _rate(numerator: float, denominator: float) -> float:
    """契约 §10.4：分母为 0 时记 0.0。"""
    if not denominator:
        return 0.0
    return numerator / denominator


def _f1(precision: float, recall: float) -> float:
    if precision + recall <= 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


# ---------------------------------------------------------------------------
# 输入适配：把"样例结果"与"金标"拍平成统一形状
# ---------------------------------------------------------------------------
def _element_value(node: Any) -> Optional[str]:
    """取要素值：兼容 `{"value": ...}` 包装与直接标量两种写法。"""
    if node is None:
        return None
    if isinstance(node, dict):
        raw = node.get("value")
        if raw is None:
            return None
        text = str(raw).strip()
        return text or None
    text = str(node).strip()
    return text or None


def flatten_elements(elements: Any) -> Dict[str, Optional[str]]:
    """把抽取 Agent 的 output 拍平成 `{字段名: 值}`。

    抽取 Agent 的真实形状是 `parties.party_a / parties.party_b / sign_date / ...`，
    金标（契约 §10.4）是扁平字段名，这里做桥接；同时兼容 `parties.party_a` 点号路径键。
    """
    flat: Dict[str, Optional[str]] = {field: None for field in ELEMENT_FIELDS}
    if not isinstance(elements, dict):
        return flat
    for field in ELEMENT_FIELDS:
        if field in elements:
            flat[field] = _element_value(elements[field])
    parties = elements.get("parties")
    if isinstance(parties, dict):
        for field in ("party_a", "party_b"):
            if field in parties:
                flat[field] = _element_value(parties[field])
    for key, value in elements.items():
        if isinstance(key, str) and "." in key:
            tail = key.rsplit(".", 1)[-1]
            if tail in flat:
                flat[tail] = _element_value(value)
    return flat


def _section_texts(sample: Dict[str, Any]) -> List[str]:
    """收集可用于章节判定的文本/标题列表。"""
    texts: List[str] = []
    for key in ("sections", "report_sections"):
        value = sample.get(key)
        if isinstance(value, (list, tuple)):
            texts.extend(str(item) for item in value if item is not None)
    report = sample.get("report")
    if isinstance(report, dict):
        value = report.get("sections")
        if isinstance(value, (list, tuple)):
            texts.extend(str(item) for item in value if item is not None)
        for key in ("report_markdown", "markdown"):
            if isinstance(report.get(key), str):
                texts.append(report[key])
    elif isinstance(report, str):
        texts.append(report)
    for key in ("report_markdown", "markdown"):
        if isinstance(sample.get(key), str):
            texts.append(sample[key])
    return texts


def _sections_complete(sample: Dict[str, Any]) -> bool:
    """契约 §10.4：6 章节齐全。"""
    texts = _section_texts(sample)
    if not texts:
        return False
    for aliases in _SECTION_ALIASES.values():
        if not any(alias in text for text in texts for alias in aliases):
            return False
    return True


def _normalize_clause_id(value: Any) -> Optional[str]:
    """归一化 clause_id；空/全文类写法返回 None（通配，见模块 docstring 口径 4）。"""
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value)).strip()
    text = re.sub(r"\s+", "", text)
    if not text or text.lower() in _WILDCARD_CLAUSE_VALUES:
        return None
    return text


def _gold_maps(gold: Any) -> Tuple[Dict[str, Any], Dict[str, Any], Optional[Dict[str, Any]]]:
    """兼容两种金标入参：

    1. 拆分式：`{"risks": risk_expectations, "elements": element_expectations}`
       （也接受 `risk_expectations` / `element_expectations` 键名）；
    2. 合并式：`{"<文件名>": {"contract_type","must_detect","must_not_detect","fields"}}`。
    """
    data = gold if isinstance(gold, dict) else {}
    risk_map = data.get("risks") or data.get("risk_expectations")
    element_map = data.get("elements") or data.get("element_expectations")
    if isinstance(risk_map, dict) or isinstance(element_map, dict):
        return (risk_map or {}), (element_map or {}), None
    return {}, {}, data


def _gold_entry(
    risk_map: Dict[str, Any],
    element_map: Dict[str, Any],
    merged: Optional[Dict[str, Any]],
    name: str,
) -> Dict[str, Any]:
    if merged is not None:
        entry = merged.get(name)
        entry = entry if isinstance(entry, dict) else {}
        risk_part: Dict[str, Any] = entry
        element_part: Dict[str, Any] = entry
        present = isinstance(merged.get(name), dict)
    else:
        raw_risk = risk_map.get(name)
        raw_element = element_map.get(name)
        risk_part = raw_risk if isinstance(raw_risk, dict) else {}
        element_part = raw_element if isinstance(raw_element, dict) else {}
        present = isinstance(raw_risk, dict) or isinstance(raw_element, dict)
    return {
        "present": present,
        "contract_type": element_part.get("contract_type") or risk_part.get("contract_type"),
        "must_detect": risk_part.get("must_detect") or [],
        "must_not_detect": risk_part.get("must_not_detect") or [],
        "fields": element_part.get("fields") or {},
    }


def _gold_pairs(must_detect: Any) -> List[Tuple[str, Optional[str]]]:
    """金标必检项去重为 `(risk_type, clause_id_or_None)` 有序列表。"""
    pairs: List[Tuple[str, Optional[str]]] = []
    seen = set()
    for item in must_detect if isinstance(must_detect, (list, tuple)) else []:
        if isinstance(item, dict):
            risk_type = item.get("risk_type")
            clause_id = item.get("clause_id")
        elif isinstance(item, str):
            risk_type, clause_id = item, None
        else:
            continue
        if not isinstance(risk_type, str) or not risk_type.strip():
            continue
        key = (risk_type.strip(), _normalize_clause_id(clause_id))
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)
    return pairs


def _pred_pairs(risks: Any) -> List[Tuple[str, Optional[str]]]:
    """预测风险去重为 `(risk_type, clause_id_or_None)` 有序列表（同一对按 1 计）。"""
    pairs: List[Tuple[str, Optional[str]]] = []
    seen = set()
    for item in risks if isinstance(risks, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        risk_type = item.get("risk_type")
        if not isinstance(risk_type, str) or not risk_type.strip():
            continue
        key = (risk_type.strip(), _normalize_clause_id(item.get("clause_id")))
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)
    return pairs


def _must_not_types(must_not_detect: Any) -> set:
    """`must_not_detect` 的**类型集合**（口径 3：FP 按 risk_type 判定）。"""
    types = set()
    for item in must_not_detect if isinstance(must_not_detect, (list, tuple)) else []:
        if isinstance(item, str) and item.strip():
            types.add(item.strip())
        elif isinstance(item, dict):
            risk_type = item.get("risk_type")
            if isinstance(risk_type, str) and risk_type.strip():
                types.add(risk_type.strip())
    return types


def _score_risks(
    pred_pairs: Sequence[Tuple[str, Optional[str]]],
    gold_pairs: Sequence[Tuple[str, Optional[str]]],
    must_not: set,
) -> Dict[str, Any]:
    """按契约 §10.4 口径给单个样例打 TP/FP/FN/unlabeled。

    两轮一对一匹配（先精确、后通配），保证 TP ≤ min(金标数, 预测数)，不重复计数。

    额外输出 `clause_mismatch`（契约 §10.4 追加字段）：**类型命中金标某条 must_detect、
    但 clause_id 没落到金标位置**的预测条数。这些项仍按原口径记 `unlabeled`、不计 FP
    （口径不变，保证历史数据可比），单独暴露是为了让"位置错"可见 —— 否则
    "precision = 100%"只约束"不得出现 must_not_detect 里的类型"，完全不约束条款位置。
    """
    used = [False] * len(pred_pairs)
    matched_gold = set()
    tp = 0

    # 第一轮：精确 (risk_type, clause_id)
    for index, (risk_type, clause_id) in enumerate(gold_pairs):
        if clause_id is None:
            continue
        for pos, (pred_type, pred_clause) in enumerate(pred_pairs):
            if not used[pos] and pred_type == risk_type and pred_clause == clause_id:
                used[pos] = True
                matched_gold.add(index)
                tp += 1
                break

    # 第二轮：金标 clause_id 为空/全文 → 通配（口径 4）
    for index, (risk_type, clause_id) in enumerate(gold_pairs):
        if index in matched_gold or clause_id is not None:
            continue
        for pos, (pred_type, _pred_clause) in enumerate(pred_pairs):
            if not used[pos] and pred_type == risk_type:
                used[pos] = True
                matched_gold.add(index)
                tp += 1
                break

    fn = len(gold_pairs) - tp
    fp_items = [pair for pos, pair in enumerate(pred_pairs) if not used[pos] and pair[0] in must_not]
    unlabeled_items = [pair for pos, pair in enumerate(pred_pairs) if not used[pos] and pair[0] not in must_not]

    # 位置错：金标为该类型**指定了**条款号，但这条预测没落在上面（含预测 clause_id 为空）。
    # 金标只写"全文"（未指定位置）的类型不参与，避免把"缺席类风险的重复定位"误判成位置错。
    gold_types_with_position = {risk_type for risk_type, clause_id in gold_pairs if clause_id is not None}
    clause_mismatch_items = [
        pair for pos, pair in enumerate(pred_pairs)
        if not used[pos] and pair[0] in gold_types_with_position and pair not in set(gold_pairs)
    ]

    recall = _rate(tp, tp + fn)
    precision = _rate(tp, tp + len(fp_items))
    return {
        "tp": tp,
        "fp": len(fp_items),
        "fn": fn,
        "unlabeled": len(unlabeled_items),
        "clause_mismatch": len(clause_mismatch_items),
        "recall": recall,
        "precision": precision,
        "f1": _f1(precision, recall),
        "_fp_items": fp_items,
        "_unlabeled_items": unlabeled_items,
        "_clause_mismatch_items": clause_mismatch_items,
        "_matched_gold": matched_gold,
    }


def _per_type(pred_pairs, gold_pairs, must_not, matched_gold, fp_items, unlabeled_items, clause_mismatch_items):
    types = sorted(
        {risk_type for risk_type, _ in gold_pairs}
        | {risk_type for risk_type, _ in pred_pairs}
        | set(must_not)
    )
    table: Dict[str, Dict[str, Any]] = {}
    for risk_type in types:
        tp = sum(1 for index, pair in enumerate(gold_pairs) if pair[0] == risk_type and index in matched_gold)
        fn = sum(1 for index, pair in enumerate(gold_pairs) if pair[0] == risk_type and index not in matched_gold)
        fp = sum(1 for pair in fp_items if pair[0] == risk_type)
        unlabeled = sum(1 for pair in unlabeled_items if pair[0] == risk_type)
        clause_mismatch = sum(1 for pair in clause_mismatch_items if pair[0] == risk_type)
        recall = _rate(tp, tp + fn)
        precision = _rate(tp, tp + fp)
        table[risk_type] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "unlabeled": unlabeled,
            "clause_mismatch": clause_mismatch,
            "recall": recall,
            "precision": precision,
            "f1": _f1(precision, recall),
        }
    return table


# ---------------------------------------------------------------------------
# 契约 §10.4 冻结接口
# ---------------------------------------------------------------------------
def evaluate(samples: list[dict], gold: dict, prompt_versions: dict, mode: str) -> dict:
    """对一批样例结果按金标计算指标，返回契约 §10.4 的冻结 `metrics` 结构。

    参数：
        samples: 每项形如
            `{"filename": "sample_x.txt", "contract_type": "采购合同",
              "elements": <抽取 output>, "risks": [...],
              "report": {"sections": [...]} 或 "report_markdown": "..."}`
        gold: 拆分式或合并式金标（见 `_gold_maps`）。
        prompt_versions: `{agent_name: version}`，原样回填（供版本对比）。
        mode: 审核模式（`offline` / `online`），原样回填。

    返回结构**逐字**符合契约 §10.4：键名、层级、阈值常量都不得改动。
    """
    sample_list = [item for item in (samples or []) if isinstance(item, dict)]
    total_samples = len(sample_list)
    risk_map, element_map, merged = _gold_maps(gold)

    # --- 分类准确率 -------------------------------------------------------
    correct = 0
    classification_per_sample: List[Dict[str, Any]] = []
    for sample in sample_list:
        name = _sample_name(sample)
        entry = _gold_entry(risk_map, element_map, merged, name)
        expected = entry["contract_type"]
        predicted = sample.get("contract_type")
        is_correct = bool(expected) and predicted == expected
        if is_correct:
            correct += 1
        classification_per_sample.append(
            {
                "sample": name,
                "expected": expected,
                "predicted": predicted,
                "correct": is_correct,
                "gold_missing": not entry["present"],
            }
        )

    # --- 要素字段级 F1 ----------------------------------------------------
    field_counts: Dict[str, Dict[str, int]] = {
        field: {"tp": 0, "fp": 0, "fn": 0} for field in ELEMENT_FIELDS
    }
    for sample in sample_list:
        name = _sample_name(sample)
        entry = _gold_entry(risk_map, element_map, merged, name)
        gold_fields = entry["fields"] if isinstance(entry["fields"], dict) else {}
        pred_fields = flatten_elements(sample.get("elements"))
        for field in ELEMENT_FIELDS:
            gold_value = _element_value(gold_fields.get(field))
            if gold_value is None:
                # 口径 1：金标 null 的字段不计入分母（不计 TP / FP / FN）
                continue
            if element_hit(field, gold_value, pred_fields.get(field)):
                field_counts[field]["tp"] += 1
            else:
                field_counts[field]["fn"] += 1

    per_field: Dict[str, Dict[str, Any]] = {}
    for field in ELEMENT_FIELDS:
        counts = field_counts[field]
        precision = _rate(counts["tp"], counts["tp"] + counts["fp"])
        recall = _rate(counts["tp"], counts["tp"] + counts["fn"])
        per_field[field] = {
            "tp": counts["tp"],
            "fp": counts["fp"],
            "fn": counts["fn"],
            "precision": precision,
            "recall": recall,
            "f1": _f1(precision, recall),
        }

    micro_tp = sum(item["tp"] for item in per_field.values())
    micro_fp = sum(item["fp"] for item in per_field.values())
    micro_fn = sum(item["fn"] for item in per_field.values())
    micro_precision = _rate(micro_tp, micro_tp + micro_fp)
    micro_recall = _rate(micro_tp, micro_tp + micro_fn)

    # macro：只在"金标覆盖到"的字段上平均（未覆盖字段没有可平均的分母）
    covered = [item for item in per_field.values() if item["tp"] + item["fn"] > 0]
    macro = {
        "precision": sum(item["precision"] for item in covered) / len(covered) if covered else 0.0,
        "recall": sum(item["recall"] for item in covered) / len(covered) if covered else 0.0,
        "f1": sum(item["f1"] for item in covered) / len(covered) if covered else 0.0,
    }

    # --- 风险识别 ---------------------------------------------------------
    risks_tp = risks_fp = risks_fn = risks_unlabeled = risks_clause_mismatch = 0
    per_type_total: Dict[str, Dict[str, Any]] = {}
    risks_per_sample: List[Dict[str, Any]] = []
    for sample in sample_list:
        name = _sample_name(sample)
        entry = _gold_entry(risk_map, element_map, merged, name)
        gold_pairs = _gold_pairs(entry["must_detect"])
        pred_pairs = _pred_pairs(sample.get("risks"))
        must_not = _must_not_types(entry["must_not_detect"])
        score = _score_risks(pred_pairs, gold_pairs, must_not)
        risks_tp += score["tp"]
        risks_fp += score["fp"]
        risks_fn += score["fn"]
        risks_unlabeled += score["unlabeled"]
        risks_clause_mismatch += score["clause_mismatch"]
        risks_per_sample.append(
            {
                "sample": name,
                "must_detect": len(gold_pairs),
                "tp": score["tp"],
                "fp": score["fp"],
                "fn": score["fn"],
                "unlabeled": score["unlabeled"],
                "clause_mismatch": score["clause_mismatch"],
                "recall": score["recall"],
                "precision": score["precision"],
                "f1": score["f1"],
                "fp_items": [list(item) for item in score["_fp_items"]],
                "unlabeled_items": [list(item) for item in score["_unlabeled_items"]],
                "clause_mismatch_items": [list(item) for item in score["_clause_mismatch_items"]],
            }
        )
        for risk_type, item in _per_type(
            pred_pairs, gold_pairs, must_not, score["_matched_gold"],
            score["_fp_items"], score["_unlabeled_items"], score["_clause_mismatch_items"],
        ).items():
            bucket = per_type_total.setdefault(
                risk_type,
                {"tp": 0, "fp": 0, "fn": 0, "unlabeled": 0, "clause_mismatch": 0},
            )
            for key in ("tp", "fp", "fn", "unlabeled", "clause_mismatch"):
                bucket[key] += item[key]
    per_type: Dict[str, Dict[str, Any]] = {}
    for risk_type, counts in per_type_total.items():
        recall = _rate(counts["tp"], counts["tp"] + counts["fn"])
        precision = _rate(counts["tp"], counts["tp"] + counts["fp"])
        per_type[risk_type] = {
            "tp": counts["tp"],
            "fp": counts["fp"],
            "fn": counts["fn"],
            "unlabeled": counts["unlabeled"],
            "clause_mismatch": counts["clause_mismatch"],
            "recall": recall,
            "precision": precision,
            "f1": _f1(precision, recall),
        }

    risks_recall = _rate(risks_tp, risks_tp + risks_fn)
    risks_precision = _rate(risks_tp, risks_tp + risks_fp)

    # --- 报告完整性 -------------------------------------------------------
    all_sections = sum(1 for sample in sample_list if _sections_complete(sample))

    metrics: Dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": mode,
        "prompt_versions": dict(prompt_versions) if isinstance(prompt_versions, dict) else {},
        "classification": {
            "correct": correct,
            "total": total_samples,
            "accuracy": _rate(correct, total_samples),
            "per_sample": classification_per_sample,
        },
        "elements": {
            "micro": {
                "tp": micro_tp,
                "fp": micro_fp,
                "fn": micro_fn,
                "precision": micro_precision,
                "recall": micro_recall,
                "f1": _f1(micro_precision, micro_recall),
            },
            "macro": macro,
            "per_field": per_field,
        },
        "risks": {
            "tp": risks_tp,
            "fp": risks_fp,
            "fn": risks_fn,
            "unlabeled": risks_unlabeled,
            "clause_mismatch": risks_clause_mismatch,
            "recall": risks_recall,
            "precision": risks_precision,
            "f1": _f1(risks_precision, risks_recall),
            "per_type": per_type,
            "per_sample": risks_per_sample,
        },
        "report": {"samples_all_sections": all_sections, "samples": total_samples},
        "thresholds": dict(THRESHOLDS),
    }
    # 键顺序与契约 §10.4 冻结示例一致；pass 必须最后由 metrics 自身算出，避免两处口径漂移
    metrics["pass"] = check_thresholds(metrics)
    return metrics


def check_thresholds(metrics: dict) -> dict:
    """契约 §10.4 阈值判定，返回 `{"classification": bool, "elements": bool, "risks": bool}`。

    取数位置：
    - classification ← `classification.accuracy`
    - elements       ← `elements.micro.f1`（字段级汇总；`macro` 只作展示，见 docstring 口径 1）
    - risks          ← `risks.recall` 与 `risks.precision` 同时达标
    无样例时 accuracy/f1/recall 均为 0.0 ⇒ 三项均不通过（"跑不出指标"不等于"达标"）。
    """
    data = metrics if isinstance(metrics, dict) else {}
    thresholds = data.get("thresholds") if isinstance(data.get("thresholds"), dict) else THRESHOLDS

    classification = data.get("classification") if isinstance(data.get("classification"), dict) else {}
    elements = data.get("elements") if isinstance(data.get("elements"), dict) else {}
    micro = elements.get("micro") if isinstance(elements.get("micro"), dict) else {}
    risks = data.get("risks") if isinstance(data.get("risks"), dict) else {}

    accuracy = classification.get("accuracy") or 0.0
    elements_f1 = micro.get("f1") or 0.0
    risks_recall = risks.get("recall") or 0.0
    risks_precision = risks.get("precision") or 0.0

    return {
        "classification": bool(accuracy >= thresholds.get("classification_accuracy", 0.85)),
        "elements": bool(elements_f1 >= thresholds.get("elements_f1", 0.80)),
        "risks": bool(
            risks_recall >= thresholds.get("risks_recall", 0.75)
            and risks_precision >= thresholds.get("risks_precision", 0.75)
        ),
    }


def _sample_name(sample: Dict[str, Any]) -> str:
    for key in ("filename", "sample", "name", "file"):
        value = sample.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _fmt(value: Any, digits: int = 4) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return f"{value:.{digits}f}"
    return "-" if value is None else str(value)


def metrics_markdown(metrics: dict) -> str:
    """把 `metrics` 渲染成 Markdown（人读用；不改动 `metrics` 本身）。"""
    data = metrics if isinstance(metrics, dict) else {}
    classification = data.get("classification") or {}
    elements = data.get("elements") or {}
    micro = elements.get("micro") or {}
    macro = elements.get("macro") or {}
    risks = data.get("risks") or {}
    report = data.get("report") or {}
    thresholds = data.get("thresholds") or THRESHOLDS
    passed = data.get("pass") or {}

    lines: List[str] = []
    lines.append("# 指标评测报告")
    lines.append("")
    lines.append(f"- 生成时间：{data.get('generated_at') or '-'}")
    lines.append(f"- 审核模式：{data.get('mode') or '-'}")
    prompt_versions = data.get("prompt_versions") or {}
    lines.append(
        "- 提示词版本："
        + ("、".join(f"{key}={value}" for key, value in prompt_versions.items()) if prompt_versions else "-")
    )
    lines.append(f"- 样例数：{classification.get('total', 0)}")
    lines.append("")

    lines.append("## 1. 分类准确率")
    lines.append("")
    lines.append("| 指标 | 值 | 阈值 | 判定 |")
    lines.append("|---|---|---|---|")
    lines.append(
        f"| 分类准确率 | {_fmt(classification.get('accuracy'))} "
        f"({classification.get('correct', 0)}/{classification.get('total', 0)}) "
        f"| ≥ {_fmt(thresholds.get('classification_accuracy'))} | {_fmt(passed.get('classification'))} |"
    )
    lines.append("")
    lines.append("| 样例 | 金标类型 | 预测类型 | 正确 |")
    lines.append("|---|---|---|---|")
    for item in classification.get("per_sample") or []:
        lines.append(
            f"| {item.get('sample') or '-'} | {item.get('expected') or '-'} "
            f"| {item.get('predicted') or '-'} | {_fmt(bool(item.get('correct')))} |"
        )
    lines.append("")

    lines.append("## 2. 要素抽取（字段级）")
    lines.append("")
    lines.append("| 口径 | TP | FP | FN | precision | recall | F1 |")
    lines.append("|---|---|---|---|---|---|---|")
    for label, item in (("micro", micro), ("macro", macro)):
        lines.append(
            f"| {label} | {item.get('tp', '-')} | {item.get('fp', '-')} | {item.get('fn', '-')} "
            f"| {_fmt(item.get('precision'))} | {_fmt(item.get('recall'))} | {_fmt(item.get('f1'))} |"
        )
    lines.append("")
    lines.append("| 字段 | TP | FP | FN | precision | recall | F1 |")
    lines.append("|---|---|---|---|---|---|---|")
    for field, item in (elements.get("per_field") or {}).items():
        lines.append(
            f"| {field} | {item.get('tp', 0)} | {item.get('fp', 0)} | {item.get('fn', 0)} "
            f"| {_fmt(item.get('precision'))} | {_fmt(item.get('recall'))} | {_fmt(item.get('f1'))} |"
        )
    lines.append("")
    lines.append(
        f"> 阈值：要素 F1 ≥ {_fmt(thresholds.get('elements_f1'))} ⇒ **{_fmt(passed.get('elements'))}**"
        "（取 `micro.f1`）。金标为 null 的字段不计入分母，故 `fp` 恒为 0，"
        "`precision` 在 tp>0 时为 1.0 —— 这是口径的推论，不代表抽取没有多抽。"
    )
    lines.append("")

    lines.append("## 3. 风险识别")
    lines.append("")
    lines.append("| TP | FP（明确误报） | FN（漏报） | unlabeled（不计 FP） | clause_mismatch（位置错） | recall | precision | F1 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    lines.append(
        f"| {risks.get('tp', 0)} | {risks.get('fp', 0)} | {risks.get('fn', 0)} "
        f"| {risks.get('unlabeled', 0)} | {risks.get('clause_mismatch', 0)} "
        f"| {_fmt(risks.get('recall'))} | {_fmt(risks.get('precision'))} "
        f"| {_fmt(risks.get('f1'))} |"
    )
    lines.append("")
    lines.append(
        f"> 阈值：recall ≥ {_fmt(thresholds.get('risks_recall'))} 且 "
        f"precision ≥ {_fmt(thresholds.get('risks_precision'))} ⇒ **{_fmt(passed.get('risks'))}**。"
        "匹配粒度 `(risk_type, clause_id)`；`unlabeled` 表示金标既未要求、也未明确排除的预测项，"
        "按口径**不计 FP**。"
    )
    lines.append("")
    lines.append(
        "> ⚠️ **precision 不约束条款位置；位置准确性见 clause_mismatch。** "
        f"本批 `clause_mismatch = {risks.get('clause_mismatch', 0)}`，"
        "指「类型命中金标 must_detect、但 clause_id 未落到金标位置」的预测条数；"
        "按契约 §10.4 它们仍记 `unlabeled`、不计 FP，因此**不会**体现在 precision 里，"
        "必须与本表并读。"
    )
    lines.append("")
    if risks.get("per_type"):
        lines.append("| 风险类型 | TP | FP | FN | unlabeled | clause_mismatch | recall | precision | F1 |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for risk_type, item in risks["per_type"].items():
            lines.append(
                f"| {risk_type} | {item.get('tp', 0)} | {item.get('fp', 0)} | {item.get('fn', 0)} "
                f"| {item.get('unlabeled', 0)} | {item.get('clause_mismatch', 0)} "
                f"| {_fmt(item.get('recall'))} | {_fmt(item.get('precision'))} "
                f"| {_fmt(item.get('f1'))} |"
            )
        lines.append("")
    if risks.get("per_sample"):
        lines.append("| 样例 | 金标必检 | TP | FP | FN | unlabeled | clause_mismatch | recall | precision |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for item in risks["per_sample"]:
            lines.append(
                f"| {item.get('sample') or '-'} | {item.get('must_detect', 0)} | {item.get('tp', 0)} "
                f"| {item.get('fp', 0)} | {item.get('fn', 0)} | {item.get('unlabeled', 0)} "
                f"| {_fmt(item.get('recall'))} | {_fmt(item.get('precision'))} |"
            )
        lines.append("")

    lines.append("## 4. 报告完整性")
    lines.append("")
    lines.append("| 6 章节齐全样例数 | 样例总数 | 完整性 |")
    lines.append("|---|---|---|")
    lines.append(
        f"| {report.get('samples_all_sections', 0)} | {report.get('samples', 0)} "
        f"| {_fmt(_rate(report.get('samples_all_sections', 0), report.get('samples', 0)))} |"
    )
    lines.append("")
    lines.append("> 契约 §10.4 的 `pass` 只含分类/要素/风险三项，报告完整性不参与阈值判定。")
    lines.append("")

    lines.append("## 5. 阈值判定")
    lines.append("")
    lines.append("| 项 | 阈值 | 实际 | 判定 |")
    lines.append("|---|---|---|---|")
    lines.append(
        f"| 分类准确率 | {_fmt(thresholds.get('classification_accuracy'))} "
        f"| {_fmt(classification.get('accuracy'))} | {_fmt(passed.get('classification'))} |"
    )
    lines.append(
        f"| 要素 F1 (micro) | {_fmt(thresholds.get('elements_f1'))} "
        f"| {_fmt(micro.get('f1'))} | {_fmt(passed.get('elements'))} |"
    )
    lines.append(
        f"| 风险 recall | {_fmt(thresholds.get('risks_recall'))} "
        f"| {_fmt(risks.get('recall'))} | {_fmt(passed.get('risks'))} |"
    )
    lines.append(
        f"| 风险 precision | {_fmt(thresholds.get('risks_precision'))} "
        f"| {_fmt(risks.get('precision'))} | {_fmt(passed.get('risks'))} |"
    )
    lines.append("")
    lines.append("## 6. 口径说明（契约 §10.4 冻结）")
    lines.append("")
    lines.append("- 风险匹配粒度 `(risk_type, clause_id)`，同一 `clause_id` 的同类型风险按 1 计。")
    lines.append("- `FP` 只含**明确误报**（`must_not_detect`）；金标未提及的预测项记 `unlabeled`，不计 FP，")
    lines.append("  以免金标未穷尽导致 precision 虚低。")
    lines.append("- ⚠️ **`precision` 不约束条款位置**：类型对、位置错的预测按上面的口径记 `unlabeled`，")
    lines.append("  不扣 precision，因此 `precision` 只反映「是否报了金标明确排除的类型」，")
    lines.append("  **位置准确性必须另看 `clause_mismatch`**（追加字段，见 §10.4）。")
    lines.append("- 要素命中判定：归一化（去空白与标点、全角转半角）后互相包含，或金额数值相等。")
    lines.append("- 金标为 `null` 的要素字段不计入分母（不惩罚金标未覆盖项）。")
    lines.append("- 分母为 0 时 precision/recall 记 0.0。")
    lines.append("")
    return "\n".join(lines)
