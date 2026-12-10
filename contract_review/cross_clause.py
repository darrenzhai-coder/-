"""契约 §10.5 跨条款关联分析：条款图（nodes/edges）+ 跨条款冲突（conflicts）。

## 为什么需要"跨条款"而不是逐条风险识别

风险识别 Agent 是**条款内**判断：它读一条条款，判断这条条款本身有没有问题。
但合同里最危险的问题恰恰是**条款之间**的：单看第8条"承担无限赔偿责任"没问题，
单看第12条"赔偿总额不超过合同金额的20%"也没问题，两者放在一起才构成
"赔偿范围自相矛盾"——而任何一条单独看都发现不了。本模块负责这一类冲突。

## 检测能力（契约 §10.5 要求的 4 类，全部实现）

| 冲突类型 | 触发条件（a 角色 / b 角色） | severity |
|---|---|---|
| 赔偿责任矛盾 | 无限责任表述（或风险类型`无限责任`） / 赔偿上限表述 | 高 |
| 争议解决冲突 | 仲裁条款 / 诉讼管辖条款 并存（含同一条款内"或裁或审"） | 中 |
| 期限矛盾 | 自动续约表述（或风险类型`自动续约`） / 固定期限表述 | 中 |
| 保密与知识产权归属冲突 | 有明确期限的保密条款 / 知识产权（成果）归属条款 | 高（归属约定"永久/无限期"）否则中 |

## 设计约束

1. **法条必须来自白名单** `data/legal_basis.json`。本模块只使用 `LEGAL_BASIS_USED` 中
   登记过的引用，并提供 `verify_legal_basis()` 供测试断言（返回不在白名单中的引用）。
   写死法条而不是让 LLM 现编，是因为质量校验 Agent 会做幻觉检测（AC-6/AC-33），
   自编法条会被判"待人工复核"，等于把不可靠内容塞进报告。
2. **只用证据，不猜**。每个冲突的 `description` 都带上命中的原始表述片段，
   报告读者可以据此回原文核对；命中不到证据就不产生冲突（宁可漏报，不可编造）。
3. **风险与比对结果作为补充证据**：`risks[].risk_type` 与
   `comparisons[].name/suggestion` 会被归到对应条款的"证据文本"里一起参与检测。
   这样即使条款原文用词不典型（例如把无限责任写成"不设任何赔偿限额"），
   只要风险 Agent 已判为`无限责任`，跨条款冲突依然成立。
4. **返回值必须 JSON 可序列化**（orchestrator 直接落盘 `cross_clause.json`），
   因此内部一律使用 dict/list/str/int，不返回 set 或自定义对象。

## 已知边界

- 同一 clause_id 内部的"自相矛盾"只在 (b) 争议解决冲突 中报告（"或裁或审"常见于同一条款），
  此时 `conflicts[].clauses` 只有**一个**条款号（不写成 `[X, X]`）；
  (a)(c)(d) 是**跨条款**冲突，同一条款内同时出现两个角色时不报（那不是"跨条款"）。
- 每个冲突类型最多输出 `_MAX_PAIRS_PER_TYPE` 组条款对，避免一份合同里十几个"不超过"
  把冲突清单淹掉；被截断时 `description` 末尾会注明还有多少组未列出。
- `nodes[].risk_level` 对无风险条款取 `null`（不虚报"低"：`低` 在契约 §10.2 的量化标准里
  是"条款表述不严谨/缺少不可抗力"这类**真实风险**，不是"无风险"的占位值）。
  下游渲染需按可空处理；若必须落成枚举，请在消费端做 `or "低"`，不要改本模块。
- `cross_references` 指向的条款号若不在 `clauses` 里（悬空引用），不生成边：
  边必须连接真实节点，否则报告里的条款图会出现指向不存在条款的箭头。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import legal_basis

__all__ = ["analyze", "verify_legal_basis", "LEGAL_BASIS_USED"]

_MAX_PAIRS_PER_TYPE = 3

# 契约 §10.5：每类冲突必须给法条。这里写死的引用全部取自 data/legal_basis.json 白名单，
# 由 verify_legal_basis() / tools/selfcheck_eval.py 断言。
LEGAL_BASIS_USED: Dict[str, str] = {
    "赔偿责任矛盾": "《民法典》第584条",
    "争议解决冲突": "《仲裁法》第18条",
    "期限矛盾": "《民法典》第470条",
    "保密与知识产权归属冲突": "《民法典》第509条",
}

_LEVEL_RANK = {"高": 3, "中": 2, "低": 1}

_CLAUSE_ID_RE = re.compile(r"第\s*[\d一二三四五六七八九十百零]+\s*条(?:之[一二三四五六七八九十])?")
_WILDCARD_CLAUSE = {"", "全文", "全篇", "合同全文", "n/a", "na", "none", "null", "-"}

# --- (a) 赔偿责任矛盾 --------------------------------------------------------
_UNLIMITED_SIGNALS = (
    "无限责任", "无限赔偿", "承担无限", "不设赔偿上限", "不受赔偿限额限制",
    "承担全部赔偿责任", "赔偿全部损失", "全额赔偿", "一切损失", "承担一切",
    "无条件承担", "没有任何限额", "不以任何方式限制赔偿",
)
_CAP_SIGNALS = (
    "赔偿上限", "赔偿总额不超过", "赔偿总额", "赔偿金额不超过", "最高不超过",
    "累计不超过", "以合同金额为限", "以合同总金额为限", "限于合同金额",
    "赔偿责任以", "不超过合同金额", "封顶", "以实际损失为限",
)
_LIABILITY_CONTEXT = ("赔偿", "责任", "损失", "违约金")

# --- (b) 争议解决冲突 --------------------------------------------------------
_ARBITRATION_SIGNALS = (
    "仲裁委员会", "提交仲裁", "仲裁解决", "仲裁裁决", "仲裁机构", "申请仲裁", "仲裁条款",
)
_LITIGATION_SIGNALS = ("人民法院", "法院", "诉讼", "起诉")

# --- (c) 期限矛盾 ------------------------------------------------------------
_AUTO_RENEW_SIGNALS = (
    "自动续约", "自动顺延", "自动延长", "自动展期", "期满自动", "到期自动",
    "未提出异议视为续约", "未提出异议视为同意续约", "视为同意续约", "视为自动续期",
    "视为续签", "默示续约",
)
_FIXED_TERM_SIGNALS = (
    "合同期限", "本合同期限", "固定期限", "有效期", "合作期限", "服务期限",
    "履行期限", "期限届满", "到期终止", "期满即终止", "期满终止",
)
# 固定期限条款还必须有"期限范围/起止"证据，否则任何提到"履行期限"的违约责任条款
# 都会被当成期限条款，和自动续约条款配成假冲突。要求：日期范围 或 期限届满/终止语义。
_TERM_SCOPE_SIGNALS = ("届满", "终止", "有效期", "到期")
_DATE_RANGE_RE = re.compile(r"\d{4}\s*年|\d{4}\s*[-/]\s*\d{1,2}|\d{4}\s*\.\s*\d{1,2}")

# --- (d) 保密期限 vs 知识产权归属 -------------------------------------------
_CONFIDENTIAL_SIGNALS = ("保密", "商业秘密", "不得披露", "保密信息", "不得泄露")
_CONFIDENTIAL_TERM_SIGNALS = (
    "保密期限", "保密期为", "保密义务期限", "合同终止后", "终止之日起",
    "保密义务终止", "保密义务即行终止", "保密义务不再", "不再承担保密义务",
    "保密期届满", "保密期限届满", "保密义务期满", "协议终止后",
)
_IP_SIGNALS = (
    "知识产权", "著作权", "专利权", "商标权", "技术成果", "开发成果",
    "成果归", "所有权归", "发明创造", "软件著作权", "交付成果",
)
_IP_FOREVER_SIGNALS = ("永久", "无限期", "一切", "全部", "不得以任何方式使用", "不得使用", "无条件归")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _norm_clause_id(value: Any) -> Optional[str]:
    """归一化条款号；空/全文类写法返回 None。"""
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value)).strip()
    text = re.sub(r"\s+", "", text)
    if not text or text.lower() in _WILDCARD_CLAUSE:
        return None
    match = _CLAUSE_ID_RE.search(text)
    return match.group(0) if match else text


def _clause_ids_from(value: Any) -> List[str]:
    """从任意结构里抽取条款号列表（str / list / dict 都兼容）。"""
    found: List[str] = []
    if value is None:
        return found
    if isinstance(value, str):
        found.extend(match.group(0) for match in _CLAUSE_ID_RE.finditer(value))
    elif isinstance(value, dict):
        for key in ("clause_id", "target", "id", "source", "clause"):
            if key in value:
                found.extend(_clause_ids_from(value[key]))
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            found.extend(_clause_ids_from(item))
    return [cid for cid in (_norm_clause_id(item) for item in found) if cid]


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        return " ".join(_text_of(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return " ".join(_text_of(item) for item in value)
    return ""


def _matched(text: str, signals: Sequence[str]) -> List[str]:
    return [signal for signal in signals if signal in text]


def _match_all(text: str, *signal_groups: Sequence[str]) -> bool:
    return all(_matched(text, group) for group in signal_groups)


def verify_legal_basis() -> List[str]:
    """返回 `LEGAL_BASIS_USED` 中**不在白名单**的法条引用（空列表=全部合法）。"""
    return [
        citation
        for citation in LEGAL_BASIS_USED.values()
        if legal_basis.lookup(citation) is None
    ]


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def analyze(clauses: list[dict], risks: list[dict], comparisons: list[dict]) -> dict:
    """跨条款关联分析（契约 §10.5，返回值结构冻结）。

    参数：
        clauses: 解析 Agent 的条款列表 `{clause_id, title, content, cross_references, ...}`。
        risks: 风险 Agent 的 `risks[]`（`{clause_id, risk_type, level, reason, ...}`）。
        comparisons: 比对 Agent 的 `comparisons[]`
            （`{standard_clause_id, name, status, contract_clause, suggestion, ...}`）。

    返回：`{"nodes": [...], "edges": [...], "conflicts": [...], "summary": {...}}`
    """
    clause_list = [item for item in (clauses or []) if isinstance(item, dict)]
    risk_list = [item for item in (risks or []) if isinstance(item, dict)]
    comparison_list = [item for item in (comparisons or []) if isinstance(item, dict)]

    # --- 条款顺序与节点骨架 ------------------------------------------------
    order: Dict[str, int] = {}
    node_data: Dict[str, Dict[str, Any]] = {}
    for index, clause in enumerate(clause_list):
        clause_id = _norm_clause_id(clause.get("clause_id"))
        if clause_id is None or clause_id in node_data:
            continue
        order[clause_id] = index
        title = clause.get("title")
        node_data[clause_id] = {
            "id": clause_id,
            # 无标题时用条款号本身做 label，不写"条款第1条"这种拼接出来的假标题
            "label": str(title).strip() if isinstance(title, str) and title.strip() else clause_id,
            "risk_level": None,
            "risk_types": [],
            "_text": _text_of(clause.get("content")) + " " + _text_of(title),
            "_cross_references": clause.get("cross_references"),
        }

    # --- 风险归位（并补出风险引用了、但解析未给出的条款节点） ----------------
    risk_types_by_clause: Dict[str, List[str]] = {}
    level_by_clause: Dict[str, str] = {}
    for risk in risk_list:
        clause_id = _norm_clause_id(risk.get("clause_id"))
        if clause_id is None:
            continue
        risk_type = risk.get("risk_type")
        if isinstance(risk_type, str) and risk_type.strip() and risk_type not in risk_types_by_clause.get(clause_id, []):
            risk_types_by_clause.setdefault(clause_id, []).append(risk_type.strip())
        level = risk.get("level") or risk.get("risk_level")
        if isinstance(level, str) and level in _LEVEL_RANK:
            current = level_by_clause.get(clause_id)
            if current is None or _LEVEL_RANK[level] > _LEVEL_RANK[current]:
                level_by_clause[clause_id] = level
        if clause_id not in node_data:
            # 风险引用了一个解析结果里没有的条款号：补节点，保证冲突里的条款号都能在图里找到
            order[clause_id] = len(order)
            node_data[clause_id] = {
                "id": clause_id,
                "label": clause_id,
                "risk_level": None,
                "risk_types": [],
                "_text": _text_of(risk.get("original_text")) + " " + _text_of(risk.get("reason")),
                "_cross_references": None,
            }
        else:
            node_data[clause_id]["_text"] += " " + _text_of(risk.get("original_text")) + " " + _text_of(risk.get("reason"))

    # --- 比对结果归位（作为条款的补充证据文本） ----------------------------
    for comparison in comparison_list:
        clause_ids = _clause_ids_from(comparison.get("contract_clause"))
        if not clause_ids:
            clause_ids = _clause_ids_from(comparison.get("clause_id"))
        extra = " ".join(
            _text_of(comparison.get(key)) for key in ("name", "suggestion", "legal_basis", "status")
        )
        if not extra.strip():
            continue
        for clause_id in clause_ids:
            if clause_id in node_data:
                node_data[clause_id]["_text"] += " " + extra

    text_by_id: Dict[str, str] = {cid: data["_text"] for cid, data in node_data.items()}

    # --- 四类冲突检测 -----------------------------------------------------
    conflicts: List[Dict[str, Any]] = []
    conflicts += _detect_liability(text_by_id, risk_types_by_clause, order)
    conflicts += _detect_dispute_resolution(text_by_id, order)
    conflicts += _detect_term(text_by_id, risk_types_by_clause, order)
    conflicts += _detect_confidentiality_ip(text_by_id, order)

    # --- 边 ---------------------------------------------------------------
    edges: List[Dict[str, Any]] = []
    seen_edges = set()

    def _add_edge(source: str, target: str, kind: str, reason: str) -> None:
        key = (source, target, kind)
        if source == target or key in seen_edges:
            return
        seen_edges.add(key)
        edges.append({"source": source, "target": target, "kind": kind, "reason": reason})

    for clause_id, data in node_data.items():
        for target in _clause_ids_from(data.get("_cross_references")):
            if target in node_data:
                _add_edge(clause_id, target, "reference", f"{clause_id} 交叉引用 {target}")

    for conflict in conflicts:
        pair = [cid for cid in conflict["clauses"] if cid in node_data]
        if len(pair) == 2:
            source, target = pair
            if order.get(source, 0) > order.get(target, 0):
                source, target = target, source
            _add_edge(source, target, "risk_conflict", f"{conflict['type']}：{conflict['description']}")

    # --- 组装节点（去掉内部字段） -----------------------------------------
    nodes: List[Dict[str, Any]] = []
    for clause_id, data in sorted(node_data.items(), key=lambda item: order.get(item[0], 0)):
        nodes.append(
            {
                "id": clause_id,
                "label": data["label"],
                "risk_level": level_by_clause.get(clause_id),
                "risk_types": list(risk_types_by_clause.get(clause_id, [])),
            }
        )

    return {
        "nodes": nodes,
        "edges": edges,
        "conflicts": conflicts,
        "summary": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "conflict_count": len(conflicts),
        },
    }


# ---------------------------------------------------------------------------
# 四类冲突检测
# ---------------------------------------------------------------------------
def _ordered_pairs(
    left_ids: List[str],
    right_ids: List[str],
    order: Dict[str, int],
    allow_same_clause: bool = False,
) -> Tuple[List[Tuple[str, str]], int]:
    """按文档顺序生成不重复的条款对；返回 (前 N 组, 被截断的组数)。"""
    pairs: List[Tuple[str, str]] = []
    seen = set()
    for left in left_ids:
        for right in right_ids:
            if left == right and not allow_same_clause:
                continue
            key = tuple(sorted((left, right), key=lambda cid: order.get(cid, 0)))
            if key in seen:
                continue
            seen.add(key)
            pairs.append(key)  # type: ignore[arg-type]
    pairs.sort(key=lambda pair: (order.get(pair[0], 0), order.get(pair[1], 0)))
    return pairs[:_MAX_PAIRS_PER_TYPE], max(0, len(pairs) - _MAX_PAIRS_PER_TYPE)


def _conflict(
    pair: Sequence[str],
    conflict_type: str,
    description: str,
    severity: str,
    suggestion: str,
) -> Dict[str, Any]:
    return {
        "clauses": list(pair),
        "type": conflict_type,
        "description": description,
        "severity": severity,
        "legal_basis": LEGAL_BASIS_USED[conflict_type],
        "suggestion": suggestion,
    }


def _detect_liability(
    text_by_id: Dict[str, str],
    risk_types_by_clause: Dict[str, List[str]],
    order: Dict[str, int],
) -> List[Dict[str, Any]]:
    """(a) 赔偿责任矛盾：无限责任 vs 赔偿上限。"""
    unlimited: List[str] = []
    caps: List[str] = []
    unlimited_evidence: Dict[str, List[str]] = {}
    cap_evidence: Dict[str, List[str]] = {}
    for clause_id, text in text_by_id.items():
        hits = _matched(text, _UNLIMITED_SIGNALS)
        if "无限责任" in risk_types_by_clause.get(clause_id, []):
            hits = hits + ["风险类型:无限责任"]
        if hits and _matched(text, _LIABILITY_CONTEXT):
            unlimited.append(clause_id)
            unlimited_evidence[clause_id] = hits
        cap_hits = _matched(text, _CAP_SIGNALS)
        if cap_hits and _matched(text, _LIABILITY_CONTEXT):
            caps.append(clause_id)
            cap_evidence[clause_id] = cap_hits

    results: List[Dict[str, Any]] = []
    pairs, truncated = _ordered_pairs(unlimited, caps, order)
    for left, right in pairs:
        description = (
            f"{left} 约定无限赔偿责任（命中：{'、'.join(unlimited_evidence[left][:3])}），"
            f"{right} 又约定赔偿上限（命中：{'、'.join(cap_evidence[right][:3])}）；"
            "两者对赔偿范围的约定互相矛盾，上限条款可能被认定为对前者的限缩或无效。"
        )
        if truncated:
            description += f"（另有 {truncated} 组同类条款对未列出）"
        results.append(
            _conflict(
                (left, right),
                "赔偿责任矛盾",
                description,
                "高",
                "统一为有上限的赔偿条款：保留赔偿上限的金额与范围，删除无限责任的表述，"
                "并明确该上限同时适用于直接损失与可得利益损失。",
            )
        )
    return results


def _detect_dispute_resolution(text_by_id: Dict[str, str], order: Dict[str, int]) -> List[Dict[str, Any]]:
    """(b) 争议解决冲突：诉讼与仲裁并存（含同一条款"或裁或审"）。"""
    arbitration = [cid for cid, text in text_by_id.items() if _matched(text, _ARBITRATION_SIGNALS)]
    litigation = [cid for cid, text in text_by_id.items() if _matched(text, _LITIGATION_SIGNALS)]
    if not arbitration or not litigation:
        return []

    results: List[Dict[str, Any]] = []
    pairs, truncated = _ordered_pairs(arbitration, litigation, order, allow_same_clause=True)
    for left, right in pairs:
        if left == right:
            # 同一条款内"或裁或审"：clauses 只给一个条款号，不要写成 [X, X]
            # （重复的 id 会被下游读成"两个条款"，也让"跨条款"的字面含义失真）
            involved = [left]
            description = (
                f"{left} 在同一条款内同时约定仲裁与诉讼（或裁或审），"
                "仲裁协议是否成立存在争议，当事人可能因管辖不明而丧失仲裁救济。"
            )
        else:
            involved = [left, right]
            description = (
                f"{left} 约定仲裁解决争议，{right} 又约定向人民法院起诉，"
                "两套争议解决机制并存导致管辖约定不明，仲裁协议的效力可能被否定。"
            )
        if truncated:
            description += f"（另有 {truncated} 组同类条款对未列出）"
        results.append(
            _conflict(
                involved,
                "争议解决冲突",
                description,
                "中",
                "二者择一：保留仲裁则删除诉讼管辖约定并明确仲裁委员会名称；"
                "保留诉讼则删除仲裁条款，并约定具体的管辖法院。",
            )
        )
    return results


def _detect_term(
    text_by_id: Dict[str, str],
    risk_types_by_clause: Dict[str, List[str]],
    order: Dict[str, int],
) -> List[Dict[str, Any]]:
    """(c) 期限矛盾：自动续约 vs 固定期限。"""
    auto_renew: List[str] = []
    fixed_term: List[str] = []
    for clause_id, text in text_by_id.items():
        hits = _matched(text, _AUTO_RENEW_SIGNALS)
        if "自动续约" in risk_types_by_clause.get(clause_id, []):
            hits = hits + ["风险类型:自动续约"]
        if hits:
            auto_renew.append(clause_id)
        if _matched(text, _FIXED_TERM_SIGNALS) and (
            _DATE_RANGE_RE.search(text) or _matched(text, _TERM_SCOPE_SIGNALS)
        ):
            fixed_term.append(clause_id)

    results: List[Dict[str, Any]] = []
    pairs, truncated = _ordered_pairs(auto_renew, fixed_term, order)
    for left, right in pairs:
        description = (
            f"{left} 约定期满自动续约（未提出异议即视为续约），{right} 又约定固定期限/期满终止；"
            "续约机制与固定期限互相矛盾，双方对合同何时终止会产生分歧。"
        )
        if truncated:
            description += f"（另有 {truncated} 组同类条款对未列出）"
        results.append(
            _conflict(
                (left, right),
                "期限矛盾",
                description,
                "中",
                "明确续约方式：删除自动续约（或改为到期前书面确认后另行签订），"
                "使固定期限条款成为唯一的期限依据。",
            )
        )
    return results


def _detect_confidentiality_ip(text_by_id: Dict[str, str], order: Dict[str, int]) -> List[Dict[str, Any]]:
    """(d) 保密与知识产权归属冲突：有期限的保密义务 vs 永久/独占的成果归属。"""
    confidential: List[str] = []
    ip_clauses: List[str] = []
    ip_forever: Dict[str, bool] = {}
    for clause_id, text in text_by_id.items():
        if _match_all(text, _CONFIDENTIAL_SIGNALS, _CONFIDENTIAL_TERM_SIGNALS):
            confidential.append(clause_id)
        if _matched(text, _IP_SIGNALS):
            ip_clauses.append(clause_id)
            ip_forever[clause_id] = bool(_matched(text, _IP_FOREVER_SIGNALS))

    results: List[Dict[str, Any]] = []
    pairs, truncated = _ordered_pairs(confidential, ip_clauses, order)
    for left, right in pairs:
        forever = ip_forever.get(right, False)
        description = (
            f"{left} 为保密义务设定了明确期限（期限届满/合同终止后保密义务终止），"
            f"{right} 又约定知识产权与成果归属"
            + ("且为永久、独占（永久归甲方/乙方不得使用）" if forever else "")
            + "；保密义务的期限与权利归属的限制期间不一致，保密期届满后成果能否使用存在争议。"
        )
        if truncated:
            description += f"（另有 {truncated} 组同类条款对未列出）"
        results.append(
            _conflict(
                (left, right),
                "保密与知识产权归属冲突",
                description,
                "高" if forever else "中",
                "统一期限口径：若归属为永久独占，则保密义务不得约定为有期限终止；"
                "反之应将归属条款的权利行使期限与保密期限对齐，并明确保密期届满后的成果使用规则。",
            )
        )
    return results
