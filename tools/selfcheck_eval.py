#!/usr/bin/env python
"""eval-dev 口径自测（契约 §10.4 / §10.5）。产出原始输出，作为验收证据。

    python tools/selfcheck_eval.py

覆盖：
  A. TP/FP/FN/unlabeled 口径（含"unlabeled 不计 FP"与"金标 null 字段不计入分母"两个关键用例）
  B. metrics 结构与契约 §10.4 冻结 JSON 逐键核对
  C. 金额归一化（含中文大写、千分位、￥）与"归一化后互相包含"
  D. cross_clause 在自造合同文本上检出 4 类冲突 + 法条白名单校验
  E. tools/evaluate.py 用临时构造数据端到端跑通

失败项以非零退出码结束。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for path in (str(ROOT), str(ROOT / "tools")):
    if path not in sys.path:
        sys.path.insert(0, path)

from contract_review import cross_clause as cc  # noqa: E402
from contract_review import evaluation as ev  # noqa: E402
from contract_review import legal_basis, quality  # noqa: E402
from contract_review.constants import RISK_LEVELS  # noqa: E402

SCRATCH = ROOT / "out" / "_scratch" / "eval-dev"
FAILURES = []


def check(condition: bool, label: str) -> None:
    print(f"  [{'PASS' if condition else 'FAIL'}] {label}")
    if not condition:
        FAILURES.append(label)


def banner(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


# ---------------------------------------------------------------------------
# A. 最小样本：TP/FP/FN/unlabeled 口径
# ---------------------------------------------------------------------------
banner("A. 最小样本口径验证（evaluate）")

GOLD = {
    "risks": {
        "s1.txt": {
            "contract_type": "采购合同",
            "must_detect": [
                {"risk_type": "无限责任", "clause_id": "第8条"},
                {"risk_type": "管辖不利", "clause_id": "第9条"},
                {"risk_type": "不可抗力缺失"},  # 无 clause_id → 全文级结论，按通配匹配
            ],
            "must_not_detect": ["保密义务过宽"],
            "notes": "第8条原文含'承担无限赔偿责任'",
        }
    },
    "elements": {
        "s1.txt": {
            "contract_type": "采购合同",
            "fields": {
                "party_a": "甲公司",
                "party_b": None,          # 金标未覆盖 → 不计入分母
                "sign_date": None,        # 金标未覆盖 → 不计入分母
                "amount": "人民币100万元",
                "performance_period": "2026-01-01至2026-12-31",
                "dispute_resolution": None,  # 金标未覆盖 → 不计入分母
            },
        }
    },
}

SAMPLES = [
    {
        "filename": "s1.txt",
        "contract_type": "采购合同",
        "elements": {
            "parties": {"party_a": {"value": "乙公司"}, "party_b": {"value": "乙公司"}},
            "sign_date": {"value": "2026年3月1日"},
            "amount": {"value": "1000000元"},
            "performance_period": {"value": "2026-01-01 至 2026-12-31"},
            "dispute_resolution": {"value": "甲方所在地人民法院"},
            "missing_fields": [],
        },
        "risks": [
            {"risk_type": "无限责任", "clause_id": "第8条", "level": "高"},
            {"risk_type": "无限责任", "clause_id": "第8条", "level": "高"},  # 重复 → 按 1 计
            {"risk_type": "管辖不利", "clause_id": "第10条", "level": "高"},  # 条款号不符 → FN + unlabeled
            {"risk_type": "不可抗力缺失", "clause_id": "全文", "level": "低"},  # 命中通配金标 → TP
            {"risk_type": "保密义务过宽", "clause_id": "第3条", "level": "中"},  # must_not_detect → FP
            {"risk_type": "验收标准模糊", "clause_id": "第5条", "level": "中"},  # 金标未提及 → unlabeled
            {"risk_type": "付款条件不合理", "clause_id": "第6条", "level": "中"},  # 金标未提及 → unlabeled
        ],
        "report": {
            "sections": [
                "合同基本信息", "关键要素表", "风险条款列表",
                "缺失条款提醒", "合规审查结论", "总体审核结论",
            ]
        },
    }
]

metrics = ev.evaluate(SAMPLES, GOLD, {"风险识别与分级Agent": "v1.1"}, "offline")
risks = metrics["risks"]
print("\n-- metrics.risks（原始） --")
print(json.dumps(risks, ensure_ascii=False, indent=2))
print("\n-- metrics.elements（原始） --")
print(json.dumps(metrics["elements"], ensure_ascii=False, indent=2))
print("\n-- metrics.classification / report / thresholds / pass（原始） --")
print(json.dumps(
    {key: metrics[key] for key in ("classification", "report", "thresholds", "pass")},
    ensure_ascii=False, indent=2,
))

print("\n-- 口径断言 --")
check(risks["tp"] == 2, f"TP=2（第8条精确命中 + 不可抗力缺失通配命中），实际 {risks['tp']}")
check(risks["fn"] == 1, f"FN=1（金标 管辖不利/第9条 未被命中），实际 {risks['fn']}")
check(risks["fp"] == 1, f"FP=1（仅 保密义务过宽 属 must_not_detect），实际 {risks['fp']}")
check(risks["unlabeled"] == 3, f"unlabeled=3（管辖不利/第10条 + 验收标准模糊 + 付款条件不合理），实际 {risks['unlabeled']}")
check(
    abs(risks["precision"] - 2 / 3) < 1e-9,
    f"precision=TP/(TP+FP)=2/3≈{2/3:.4f}（若 unlabeled 误计 FP 则为 2/6=0.3333），实际 {risks['precision']:.6f}",
)
check(abs(risks["recall"] - 2 / 3) < 1e-9, f"recall=TP/(TP+FN)=2/3≈{2/3:.4f}，实际 {risks['recall']:.6f}")
print("  → 关键用例：unlabeled 未计入 FP；precision 分母只含明确误报。")

# F3 回归：clause_mismatch 必须真的算出来（不是恒 0 的实现错误）
# 本样例里预测「管辖不利/第10条」的类型命中金标 must_detect 的「管辖不利/第9条」，但条款号不对。
check(
    risks["clause_mismatch"] == 1,
    f"clause_mismatch=1（管辖不利/第10条 类型对、位置错；故意写错 clause_id 的样例），实际 {risks['clause_mismatch']}",
)
check(
    risks["per_sample"][0]["clause_mismatch_items"] == [["管辖不利", "第10条"]],
    f"clause_mismatch_items 定位到具体预测项，实际 {risks['per_sample'][0]['clause_mismatch_items']}",
)
check(
    risks["per_type"]["管辖不利"]["clause_mismatch"] == 1,
    "per_type 也带 clause_mismatch（管辖不利=1）",
)
check(
    risks["per_type"]["验收标准模糊"]["clause_mismatch"] == 0,
    "金标完全没提的类型（验收标准模糊）不算位置错（类型本身不在 must_detect 里）",
)
check(
    risks["clause_mismatch"] != 0 and risks["fp"] == 1 and risks["precision"] == 2 / 3,
    "clause_mismatch 不改变原口径：位置错项仍记 unlabeled、不计 FP（precision 仍 2/3）",
)
# 金标只写「全文」（未指定位置）的类型，不应被算成位置错
wildcard_only = ev.evaluate(
    [{"filename": "w.txt", "contract_type": "采购合同",
      "risks": [{"risk_type": "不可抗力缺失", "clause_id": "全文"},
                {"risk_type": "不可抗力缺失", "clause_id": "第3条"}]}],
    {"risks": {"w.txt": {"contract_type": "采购合同",
                         "must_detect": [{"risk_type": "不可抗力缺失"}], "must_not_detect": []}},
     "elements": {}},
    {}, "offline",
)["risks"]
check(
    wildcard_only["tp"] == 1 and wildcard_only["clause_mismatch"] == 0,
    f"金标写「全文」（未指定位置）时不计位置错，实际 tp={wildcard_only['tp']} clause_mismatch={wildcard_only['clause_mismatch']}",
)
check(
    ev.metrics_markdown(metrics).count("precision 不约束条款位置") >= 1,
    "metrics_markdown 明写「precision 不约束条款位置；位置准确性见 clause_mismatch」",
)

elements = metrics["elements"]
check(
    elements["micro"] == {"tp": 2, "fp": 0, "fn": 1, "precision": 1.0, "recall": 2 / 3, "f1": 0.8},
    f"elements.micro = tp2/fp0/fn1（金标 null 的 party_b/sign_date/dispute_resolution 全部不计入分母），"
    f"实际 {elements['micro']}",
)
check(
    elements["per_field"]["party_b"] == {"tp": 0, "fp": 0, "fn": 0, "precision": 0.0, "recall": 0.0, "f1": 0.0},
    "per_field.party_b 分母为 0（金标 null），三项均为 0",
)
check(
    elements["per_field"]["amount"]["tp"] == 1,
    "amount 命中走'金额数值相等'分支（人民币100万元 vs 1000000元）",
)
check(metrics["classification"]["accuracy"] == 1.0, f"分类准确率=1.0，实际 {metrics['classification']['accuracy']}")
check(metrics["report"] == {"samples_all_sections": 1, "samples": 1}, f"报告完整性={metrics['report']}")
check(
    metrics["pass"] == {"classification": True, "elements": True, "risks": False},
    f"阈值判定：要素 F1=0.8 恰好达标、风险 2/3 不达标，实际 {metrics['pass']}",
)

# ---------------------------------------------------------------------------
# B. 冻结结构逐键核对
# ---------------------------------------------------------------------------
banner("B. metrics 结构与契约 §10.4 冻结 JSON 逐键核对")

EXPECTED_KEYS = {
    "": {"generated_at", "mode", "prompt_versions", "classification", "elements", "risks", "report", "thresholds", "pass"},
    "classification": {"correct", "total", "accuracy", "per_sample"},
    "elements": {"micro", "macro", "per_field"},
    "elements.micro": {"tp", "fp", "fn", "precision", "recall", "f1"},
    "elements.macro": {"precision", "recall", "f1"},
    "risks": {"tp", "fp", "fn", "unlabeled", "clause_mismatch", "recall", "precision", "f1", "per_type", "per_sample"},
    "report": {"samples_all_sections", "samples"},
    "thresholds": {"classification_accuracy", "elements_f1", "risks_recall", "risks_precision"},
    "pass": {"classification", "elements", "risks"},
}


def dig(data, dotted: str):
    node = data
    for part in dotted.split("."):
        node = node[part] if part else node
    return node


for dotted, keys in EXPECTED_KEYS.items():
    actual = set(dig(metrics, dotted))
    check(actual == keys, f"{dotted or '<root>'} 键集合一致：多={sorted(actual - keys)} 少={sorted(keys - actual)}")

check(
    metrics["thresholds"] == {"classification_accuracy": 0.85, "elements_f1": 0.80, "risks_recall": 0.75, "risks_precision": 0.75},
    "阈值常量与契约逐字一致（0.85 / 0.80 / 0.75 / 0.75）",
)
check(
    list(metrics.keys()) == ["generated_at", "mode", "prompt_versions", "classification", "elements", "risks", "report", "thresholds", "pass"],
    "顶层键顺序与契约冻结示例一致",
)
check(isinstance(json.dumps(metrics, ensure_ascii=False), str), "metrics 可 JSON 序列化")
check(
    ev.check_thresholds({"classification": {"accuracy": 0.85}, "elements": {"micro": {"f1": 0.8}}, "risks": {"recall": 0.75, "precision": 0.75}})
    == {"classification": True, "elements": True, "risks": True},
    "check_thresholds 边界值（恰好等于阈值）判为通过",
)
check(
    ev.check_thresholds({}) == {"classification": False, "elements": False, "risks": False},
    "check_thresholds 空 metrics（无样例）判为不通过",
)
markdown = ev.metrics_markdown(metrics)
check("指标评测报告" in markdown and "unlabeled" in markdown, "metrics_markdown 可渲染且含口径说明")
(SCRATCH / "sample_metrics.md").parent.mkdir(parents=True, exist_ok=True)
(SCRATCH / "sample_metrics.md").write_text(markdown, encoding="utf-8")

# ---------------------------------------------------------------------------
# C. 归一化 / 金额
# ---------------------------------------------------------------------------
banner("C. 归一化与金额数值相等")

print(f"  normalize_text(' 甲 方 ： 甲公司 ＡＢＣ ') = {ev.normalize_text(' 甲 方 ： 甲公司 ＡＢＣ ')!r}")
check(ev.normalize_text(" 甲 方 ： 甲公司 ") == "甲方甲公司", "去除空白与标点")
check(ev.normalize_text("ＡＢＣ１２３") == "ABC123", "全角转半角（NFKC）")
check(ev.parse_amount("人民币100万元") == 1_000_000, "parse_amount('人民币100万元')=1000000")
check(ev.parse_amount("1000000元") == 1_000_000, "parse_amount('1000000元')=1000000")
check(ev.parse_amount("￥1,000,000") == 1_000_000, "parse_amount('￥1,000,000')=1000000（千分位）")
check(ev.parse_amount("壹佰万元整") == 1_000_000, "parse_amount('壹佰万元整')=1000000（中文大写）")
check(ev.parse_amount("一万元") == 10_000, "parse_amount('一万元')=10000")
# F6 回归：小数位/千分位不能被「去标点」吃掉
check(ev.parse_amount("1,800,000.00") == 1_800_000, "parse_amount('1,800,000.00')=1800000（曾被放大 100 倍）")
check(ev.parse_amount("1800000.00") == 1_800_000, "parse_amount('1800000.00')=1800000（小数点曾丢失）")
check(ev.parse_amount("￥1,800,000.00") == 1_800_000, "parse_amount('￥1,800,000.00')=1800000")
check(ev.parse_amount("人民币1,800,000.00元") == 1_800_000, "parse_amount('人民币1,800,000.00元')=1800000")
check(ev.parse_amount("1,800,000.00元") == 1_800_000, "parse_amount('1,800,000.00元')=1800000")
check(ev.parse_amount("0.05万元") == 500, "parse_amount('0.05万元')=500（曾因丢小数点算成 50000）")
check(ev.parse_amount("1,800,000") == 1_800_000, "parse_amount('1,800,000')=1800000（无小数）")
check(ev.element_hit("amount", "人民币180万元", "1,800,000.00元"), "金额：带 .00 的写法也判命中（F6 回归）")
check(ev.element_hit("amount", "人民币180万元", "人民币180万元（￥1,800,000.00）"), "金额：括号内大写+小写并存的写法命中")
check(
    ev.normalize_text("1,800,000.00") == "180000000",
    "normalize_text 仍按 §10.4「去除标点」逐字实现（小数点也去），修复只发生在 parse_amount",
)
check(ev.element_hit("amount", "人民币100万元", "￥100万元"), "金额：互相包含即命中")
check(ev.element_hit("amount", "人民币100万元", "1000000元"), "金额：数值相等即命中")
check(ev.element_hit("party_a", "甲公司", "甲方甲公司（乙方）"), "文本：归一化后互相包含")
check(not ev.element_hit("party_a", "甲公司", "乙公司"), "文本：不包含则未命中")
check(not ev.element_hit("party_a", None, "乙公司"), "金标 null → 未命中（且不计入分母）")
check(not ev.element_hit("amount", "人民币100万元", "人民币200万元"), "金额不等则未命中")
print("  [NOTE] 已知口径边界：element_hit('sign_date','2026-01-01','2026年1月1日') ="
      f" {ev.element_hit('sign_date', '2026-01-01', '2026年1月1日')}"
      "（§10.4 只给'互相包含'与'金额数值相等'两个条件，未定义日期等价 → 记 FN，本实现不擅自扩展）")

check(set(ev._SECTION_ALIASES) == set(quality.REPORT_SECTIONS), "章节别名表与 quality.REPORT_SECTIONS 一致")
check(ev.ABSENCE_CLAUSE_ID == quality.ABSENCE_CLAUSE_ID, "缺席类 clause_id 常量与 quality 一致")

# ---------------------------------------------------------------------------
# D. cross_clause 冲突检出
# ---------------------------------------------------------------------------
banner("D. cross_clause 自造合同文本冲突检出")

CONTRACT = [
    {"clause_id": "第1条", "title": "合同主体", "content": "甲方：甲科技有限公司；乙方：乙信息技术有限公司。", "cross_references": []},
    {"clause_id": "第2条", "title": "合同期限", "content": "本合同期限为 2026-01-01 至 2026-12-31，期限届满即终止。", "cross_references": []},
    {"clause_id": "第3条", "title": "保密条款", "content": "双方对本合同内容负有保密义务，保密期限为合同终止后 2 年，保密期届满后双方不再承担保密义务。", "cross_references": []},
    {"clause_id": "第4条", "title": "知识产权", "content": "乙方在履约过程中形成的全部技术成果与知识产权永久归甲方所有，乙方不得以任何方式使用。", "cross_references": []},
    {"clause_id": "第5条", "title": "违约责任", "content": "乙方违约的，应承担无限赔偿责任，赔偿甲方因此遭受的一切损失。", "cross_references": ["第6条"]},
    {"clause_id": "第6条", "title": "赔偿限额", "content": "甲方的赔偿总额不超过合同金额的 20%。", "cross_references": []},
    {"clause_id": "第7条", "title": "争议解决", "content": "因本合同发生争议，提交杭州仲裁委员会仲裁。", "cross_references": []},
    {"clause_id": "第8条", "title": "争议解决补充", "content": "双方也可向甲方所在地人民法院提起诉讼。", "cross_references": []},
    {"clause_id": "第9条", "title": "续约", "content": "合同期满前双方未提出异议的，视为同意续约一年。", "cross_references": []},
]
RISKS = [{"clause_id": "第5条", "risk_type": "无限责任", "level": "高", "reason": "含'承担无限赔偿责任'"}]
COMPARISONS = [
    {"standard_clause_id": "STD-03", "name": "赔偿上限", "status": "偏离", "contract_clause": "第6条",
     "legal_basis": "《民法典》第584条", "suggestion": "赔偿总额不超过合同金额的20%", "confidence": 0.8},
]

graph = cc.analyze(CONTRACT, RISKS, COMPARISONS)
print("\n-- summary --")
print(json.dumps(graph["summary"], ensure_ascii=False))
print("\n-- nodes --")
for node in graph["nodes"]:
    print(f"  {node['id']} | {node['label']} | risk_level={node['risk_level']} | risk_types={node['risk_types']}")
print("\n-- edges --")
for edge in graph["edges"]:
    print(f"  {edge['source']} -> {edge['target']} [{edge['kind']}] {edge['reason'][:60]}")
print("\n-- conflicts --")
for conflict in graph["conflicts"]:
    print(f"  [{conflict['severity']}] {conflict['type']} {conflict['clauses']} | {conflict['legal_basis']}")
    print(f"      {conflict['description']}")
    print(f"      建议：{conflict['suggestion']}")

types = {conflict["type"] for conflict in graph["conflicts"]}
print(f"\n  检出冲突类型：{sorted(types)}")
check(len(types) >= 2, f"至少检出 2 类真实冲突，实际 {len(types)} 类")
check(
    types >= {"赔偿责任矛盾", "争议解决冲突", "期限矛盾", "保密与知识产权归属冲突"},
    "契约 §10.5 要求的 4 类冲突全部检出",
)
check(graph["summary"]["node_count"] == 9, f"node_count=9，实际 {graph['summary']['node_count']}")
check(graph["summary"]["edge_count"] == len(graph["edges"]), "edge_count 与 edges 长度一致")
check(graph["summary"]["conflict_count"] == len(graph["conflicts"]), "conflict_count 与 conflicts 长度一致")
check(any(edge["kind"] == "reference" for edge in graph["edges"]), "存在 reference 边（第5条→第6条 交叉引用）")
check(any(edge["kind"] == "risk_conflict" for edge in graph["edges"]), "存在 risk_conflict 边")

node_ids = {node["id"] for node in graph["nodes"]}
for conflict in graph["conflicts"]:
    check(
        set(conflict["clauses"]) <= node_ids,
        f"{conflict['type']} 的 clauses 全部在图中有节点",
    )
    check(
        legal_basis.lookup(conflict["legal_basis"]) is not None and legal_basis.format_ok(conflict["legal_basis"]),
        f"{conflict['type']} 法条在白名单内：{conflict['legal_basis']}",
    )
    check(conflict["severity"] in RISK_LEVELS, f"{conflict['type']} severity 属枚举：{conflict['severity']}")
    check(bool(conflict["suggestion"].strip()), f"{conflict['type']} 给了修改建议")

check(set(graph.keys()) == {"nodes", "edges", "conflicts", "summary"}, "返回键与契约 §10.5 冻结结构一致")
check(
    all(set(node.keys()) == {"id", "label", "risk_level", "risk_types"} for node in graph["nodes"]),
    "nodes 元素键一致（id/label/risk_level/risk_types）",
)
check(
    all(set(edge.keys()) == {"source", "target", "kind", "reason"} for edge in graph["edges"]),
    "edges 元素键一致（source/target/kind/reason）",
)
check(
    all(set(conflict.keys()) == {"clauses", "type", "description", "severity", "legal_basis", "suggestion"} for conflict in graph["conflicts"]),
    "conflicts 元素键一致（clauses/type/description/severity/legal_basis/suggestion）",
)
check(
    all(edge["kind"] in ("reference", "risk_conflict") for edge in graph["edges"]),
    "edge.kind ∈ {reference, risk_conflict}",
)
check(cc.verify_legal_basis() == [], f"LEGAL_BASIS_USED 全部在白名单内，越界={cc.verify_legal_basis()}")
check(isinstance(json.dumps(graph, ensure_ascii=False), str), "cross_clause 返回值可 JSON 序列化（orchestrator 直接落盘）")

empty_graph = cc.analyze([], [], [])
check(
    empty_graph == {"nodes": [], "edges": [], "conflicts": [], "summary": {"node_count": 0, "edge_count": 0, "conflict_count": 0}},
    "空输入不抛异常，返回空图（orchestrator 解析阶段即调用）",
)
text_only = cc.analyze(CONTRACT, [], [])
check(len({c["type"] for c in text_only["conflicts"]}) == 4, "不依赖 risks/comparisons 也能检出全部 4 类（纯条款文本）")

print("\n-- 边界回归（v2 修正项） --")
same_clause = cc.analyze(
    [{"clause_id": "第7条", "title": "争议解决",
      "content": "双方可提交杭州仲裁委员会仲裁，也可向甲方所在地人民法院起诉。",
      "cross_references": []}],
    [], [],
)
print("  同一条款或裁或审 → " + json.dumps(same_clause["conflicts"], ensure_ascii=False))
check(
    same_clause["conflicts"] and same_clause["conflicts"][0]["clauses"] == ["第7条"],
    "同一条款'或裁或审'只给一个条款号（不写成 [X, X]）",
)
check(same_clause["edges"] == [], "同一条款冲突不产生自环边")

noise_contract = [
    {"clause_id": "第2条", "title": "违约责任",
     "content": "乙方逾期履行期限的，每逾期一日按合同金额的 0.5% 支付违约金。", "cross_references": []},
    {"clause_id": "第9条", "title": "续约",
     "content": "合同期满前双方未提出异议的，视为同意续约一年。", "cross_references": []},
]
noise = cc.analyze(noise_contract, [], [])
check(
    not any(c["type"] == "期限矛盾" for c in noise["conflicts"]),
    "仅提到'履行期限'但无期限范围/届满语义的违约责任条款，不构成期限矛盾（假冲突回归）",
)

# ---------------------------------------------------------------------------
# E. tools/evaluate.py 端到端（临时构造数据）
# ---------------------------------------------------------------------------
banner("E. tools/evaluate.py 端到端（临时构造数据，data/expected 与 out/run 尚未就绪）")

SCRATCH.mkdir(parents=True, exist_ok=True)
tmp_gold = SCRATCH / "tmp_gold.json"
tmp_samples = SCRATCH / "tmp_samples.json"
tmp_out = SCRATCH / "eval_out"
tmp_gold.write_text(json.dumps(GOLD, ensure_ascii=False, indent=2), encoding="utf-8")
tmp_samples.write_text(json.dumps({"samples": SAMPLES}, ensure_ascii=False, indent=2), encoding="utf-8")

import evaluate as cli_evaluate  # noqa: E402  (tools/evaluate.py)

print("\n-- 运行 tools/evaluate.py（in-process，等价命令行） --")
return_code = cli_evaluate.main([
    "--gold", str(tmp_gold),
    "--samples-json", str(tmp_samples),
    "--out", str(tmp_out),
    "--mode", "offline",
    "--generated-at", "2026-01-01T00:00:00",
])
print(f"  exit={return_code}")
check(return_code == 0, "临时数据下 CLI 正常退出")
written = json.loads((tmp_out / "metrics.json").read_text(encoding="utf-8"))
check(written["generated_at"] == "2026-01-01T00:00:00", "--generated-at 覆盖生效（可复现）")
check(written["risks"] == metrics["risks"], "CLI 产出的 metrics.risks 与直接调用 evaluate 一致")
check((tmp_out / "metrics.md").is_file(), "已写出 metrics.md")
print(f"  产物：{tmp_out / 'metrics.json'}、{tmp_out / 'metrics.md'}")

print("\n-- 真实数据缺失时的行为（data/expected 不存在） --")
missing_code = cli_evaluate.main(["--runs", str(SCRATCH / "no_such_runs"), "--out", str(SCRATCH / "eval_out2")])
print(f"  exit={missing_code}（期望 3：优雅报错，且不写 metrics.json）")
check(missing_code == 3, "金标/运行结果缺失时退出码 3")
check(not (SCRATCH / "eval_out2" / "metrics.json").exists(), "缺失输入时不写 metrics.json（避免 Web 读到假指标）")

print("\n-- 失败样例必须进入分母（v2 修正项） --")
run_root = SCRATCH / "fake_run"
sample_a = run_root / "sample_a"
sample_b = run_root / "sample_b"
sample_a.mkdir(parents=True, exist_ok=True)
sample_b.mkdir(parents=True, exist_ok=True)


def _envelope(agent_name: str, output: dict) -> dict:
    return {"agent_name": agent_name, "status": "成功", "confidence": 0.9, "output": output, "errors": [], "warnings": []}


(sample_a / "03_classify.json").write_text(
    json.dumps(_envelope("合同类型分类Agent", {"contract_type": "采购合同"}), ensure_ascii=False), encoding="utf-8")
(sample_a / "04_extract.json").write_text(
    json.dumps(_envelope("关键要素抽取Agent", {"parties": {"party_a": {"value": "甲公司"}}, "missing_fields": []}),
               ensure_ascii=False), encoding="utf-8")
(sample_a / "05_risk.json").write_text(
    json.dumps(_envelope("风险识别与分级Agent", {"risks": [{"clause_id": "第8条", "risk_type": "无限责任", "level": "高"}]}),
               ensure_ascii=False), encoding="utf-8")
(sample_a / "run_summary.json").write_text(
    json.dumps({"filename": "sample_a.txt", "mode": "offline", "state": "DONE"}, ensure_ascii=False), encoding="utf-8")
# sample_b 只跑到解析就失败：只有 01_parse.json，没有分类/抽取/风险产物
(sample_b / "01_parse.json").write_text(
    json.dumps(_envelope("文档解析与条款切分Agent", {"clauses": [], "definitions": [], "parse_issues": []}),
               ensure_ascii=False), encoding="utf-8")
(sample_b / "run_summary.json").write_text(
    json.dumps({"filename": "sample_b.txt", "mode": "offline", "state": "FAILED"}, ensure_ascii=False), encoding="utf-8")

tmp_gold2 = SCRATCH / "tmp_gold2.json"
tmp_gold2.write_text(json.dumps({
    "risks": {
        "sample_a.txt": {"contract_type": "采购合同", "must_detect": [{"risk_type": "无限责任", "clause_id": "第8条"}], "must_not_detect": []},
        "sample_b.txt": {"contract_type": "销售合同", "must_detect": [{"risk_type": "违约金过高", "clause_id": "第5条"}], "must_not_detect": []},
    },
    "elements": {
        "sample_a.txt": {"contract_type": "采购合同", "fields": {"party_a": "甲公司"}},
        "sample_b.txt": {"contract_type": "销售合同", "fields": {"party_a": "丙公司"}},
    },
}, ensure_ascii=False), encoding="utf-8")

tmp_out3 = SCRATCH / "eval_out3"
code3 = cli_evaluate.main([
    "--runs", str(run_root), "--gold", str(tmp_gold2), "--out", str(tmp_out3), "--mode", "offline",
])
written3 = json.loads((tmp_out3 / "metrics.json").read_text(encoding="utf-8"))
print("  classification=" + json.dumps(written3["classification"], ensure_ascii=False))
print("  elements.micro=" + json.dumps(written3["elements"]["micro"], ensure_ascii=False))
print("  risks=" + json.dumps({k: written3["risks"][k] for k in ("tp", "fp", "fn", "unlabeled", "recall", "precision")}, ensure_ascii=False))
check(code3 == 0, "含失败样例时 CLI 正常退出")
check(written3["classification"]["total"] == 2, f"失败样例计入总样例数（total=2），实际 {written3['classification']['total']}")
check(written3["classification"]["accuracy"] == 0.5, f"失败样例拉低准确率（0.5），实际 {written3['classification']['accuracy']}")
check(written3["risks"]["fn"] == 1, f"失败样例的金标必检项记 FN（fn=1），实际 {written3['risks']['fn']}")
check(written3["elements"]["micro"]["fn"] == 1, f"失败样例的金标要素记 FN（fn=1），实际 {written3['elements']['micro']['fn']}")
print("  → 关键点：指标只能因失败而下降，不能因失败而消失。")

# --- batch 退出码：有样例失败也不能让评测终止（否则失败样例反而不进分母） -----
print("\n-- batch 非 0 退出时仍继续评测（--allow-failures / 兜底路径） --")
import contract_review.cli as cli_mod  # noqa: E402

fake_samples_dir = SCRATCH / "fake_samples"
fake_samples_dir.mkdir(parents=True, exist_ok=True)
(fake_samples_dir / "sample_a.txt").write_text("第1条 测试\n", encoding="utf-8")
(fake_samples_dir / "sample_b.txt").write_text("第1条 测试\n", encoding="utf-8")

print(f"  能力探测 _batch_supports_allow_failures() = {cli_evaluate._batch_supports_allow_failures()}"
      "（flow-dev 落地该 flag 后会自动变 True，无需二次改动）")

_real_cli_main = cli_mod.main
_BATCH_ARGV_SEEN: List[List[str]] = []


def _runs_dir_from_argv(argv) -> Path:
    """fake batch 必须写进 evaluate 真正会读的目录（argv 里的 --out）。"""
    return Path(argv[argv.index("--out") + 1])


def _fake_batch_nonzero_with_summary(argv):
    """模拟 flow-dev 修好后的最坏情况：batch 因样例失败返回 1，但已落盘 summary + 部分产物。"""
    _BATCH_ARGV_SEEN.append(list(argv))
    runs = _runs_dir_from_argv(argv)
    (runs / "sample_a").mkdir(parents=True, exist_ok=True)
    (runs / "sample_a" / "03_classify.json").write_text(json.dumps(
        {"agent_name": "合同类型分类Agent", "status": "成功", "confidence": 0.9,
         "output": {"contract_type": "采购合同"}, "errors": [], "warnings": []}, ensure_ascii=False), encoding="utf-8")
    (runs / "sample_a" / "04_extract.json").write_text(json.dumps(
        {"agent_name": "关键要素抽取Agent", "status": "成功", "confidence": 0.9,
         "output": {"parties": {"party_a": {"value": "甲公司"}}, "missing_fields": []}, "errors": [], "warnings": []},
        ensure_ascii=False), encoding="utf-8")
    (runs / "sample_a" / "05_risk.json").write_text(json.dumps(
        {"agent_name": "风险识别与分级Agent", "status": "成功", "confidence": 0.9,
         "output": {"risks": [{"clause_id": "第8条", "risk_type": "无限责任", "level": "高"}]},
         "errors": [], "warnings": []}, ensure_ascii=False), encoding="utf-8")
    (runs / "batch_summary.json").write_text(json.dumps({
        "count": 2,
        "entries": [
            {"file": "sample_a.txt", "state": "DONE", "out_dir": str(runs / "sample_a")},
            {"file": "sample_b.txt", "state": "FAILED", "error": "模拟：解析失败"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    return 1


def _fake_batch_nonzero_without_summary(argv):
    """模拟更坏的情况：batch 非 0 且连 summary 都没落盘 → 无法确定真实分母，必须拒绝评测。"""
    _BATCH_ARGV_SEEN.append(list(argv))
    return 1


out4 = SCRATCH / "eval_out4"
cli_mod.main = _fake_batch_nonzero_with_summary
try:
    code4 = cli_evaluate.main(["--samples", str(fake_samples_dir), "--gold", str(tmp_gold2),
                               "--out", str(out4), "--offline"])
finally:
    cli_mod.main = _real_cli_main
written4 = json.loads((out4 / "metrics.json").read_text(encoding="utf-8"))
print(f"  batch argv = {_BATCH_ARGV_SEEN[-1]}")
print("  batch exit=1 + summary 已落盘 → evaluate exit="
      f"{code4}, classification={json.dumps({k: written4['classification'][k] for k in ('correct', 'total', 'accuracy')}, ensure_ascii=False)}")
check(code4 == 0, f"batch 非 0 退出但有 summary 时，评测仍继续（exit=0），实际 {code4}")
check(
    "--allow-failures" in _BATCH_ARGV_SEEN[-1] or not cli_evaluate._batch_supports_allow_failures(),
    "支持该 flag 时已自动追加 --allow-failures（未落地时不追加，避免 argparse exit 2）",
)
check(
    written4["classification"]["total"] == 2,
    f"失败样例仍进入分母（total=2，不因 batch 非 0 而缩小），实际 {written4['classification']['total']}",
)
check(
    written4["classification"]["accuracy"] == 0.5,
    f"失败样例拉低准确率（0.5），实际 {written4['classification']['accuracy']}",
)
check(written4["risks"]["fn"] == 1, f"失败样例的金标必检项记 FN，实际 {written4['risks']['fn']}")

out5 = SCRATCH / "eval_out5"
cli_mod.main = _fake_batch_nonzero_without_summary
try:
    code5 = cli_evaluate.main(["--samples", str(fake_samples_dir), "--gold", str(tmp_gold2),
                               "--out", str(out5), "--offline"])
finally:
    cli_mod.main = _real_cli_main
print(f"  batch exit=1 且无 summary → evaluate exit={code5}（期望 3）")
check(code5 == 3, f"无 summary 时拒绝评测（分母无法确定），实际 {code5}")
check(not (out5 / "metrics.json").exists(), "无 summary 时不写 metrics.json（避免分母悄悄缩小）")

# --- 真引擎 + 真 flag 端到端：有样例失败时失败样例仍进分母 ---------------------
print("\n-- 真引擎端到端：1 份正常 + 1 份失败（bad.txt 是目录，读取必失败） --")
real_samples = SCRATCH / "real_fail_samples"
real_samples.mkdir(parents=True, exist_ok=True)
(real_samples / "ok.txt").write_text(
    (ROOT / "data" / "samples" / "sample_sales_clean.txt").read_text(encoding="utf-8"), encoding="utf-8")
bad_dir = real_samples / "bad.txt"
if not bad_dir.exists():
    bad_dir.mkdir(parents=True, exist_ok=True)

real_gold = SCRATCH / "real_fail_gold.json"
real_gold.write_text(json.dumps({
    "risks": {
        "ok.txt": {"contract_type": "销售合同", "must_detect": [], "must_not_detect": []},
        "bad.txt": {"contract_type": "销售合同", "must_detect": [{"risk_type": "违约金过高", "clause_id": "第5条"}],
                    "must_not_detect": []},
    },
    "elements": {
        "ok.txt": {"contract_type": "销售合同", "fields": {"party_a": "甲"}},
        "bad.txt": {"contract_type": "销售合同", "fields": {"party_a": "乙"}},
    },
}, ensure_ascii=False), encoding="utf-8")

code_nofail = cli_mod.main(["batch", "--samples", str(real_samples),
                            "--out", str(SCRATCH / "real_nofail"), "--offline"])
code_allow = cli_mod.main(["batch", "--samples", str(real_samples),
                           "--out", str(SCRATCH / "real_allow"), "--offline", "--allow-failures"])
print(f"  真 batch：无 flag exit={code_nofail}（期望 1）；带 --allow-failures exit={code_allow}（期望 0）")
check(code_nofail == 1, f"flow-dev 冻结约定：有失败且无 flag 时 batch 返回 1，实际 {code_nofail}")
check(code_allow == 0, f"带 --allow-failures 时 batch 返回 0，实际 {code_allow}")

out6 = SCRATCH / "eval_out6"
code6 = cli_evaluate.main(["--samples", str(real_samples), "--gold", str(real_gold),
                           "--out", str(out6), "--offline"])
written6 = json.loads((out6 / "metrics.json").read_text(encoding="utf-8"))
names = [item["sample"] for item in written6["classification"]["per_sample"]]
print(f"  evaluate exit={code6}；classification={json.dumps({k: written6['classification'][k] for k in ('correct', 'total', 'accuracy')}, ensure_ascii=False)}")
print(f"  参与评测的样例={names}")
check(code6 == 0, f"真引擎下 evaluate 退出码 0（不因样例失败终止），实际 {code6}")
check(written6["classification"]["total"] == 2, f"失败样例仍进入分母（total=2），实际 {written6['classification']['total']}")
check("bad.txt" in names, "失败样例出现在 per_sample 里（不是被静默丢掉）")
check(
    written6["risks"]["fn"] == 1,
    f"失败样例的金标必检项记 FN（fn=1），实际 {written6['risks']['fn']}",
)

# ---------------------------------------------------------------------------
banner("自测结果")
if FAILURES:
    print(f"失败 {len(FAILURES)} 项：")
    for item in FAILURES:
        print(f"  - {item}")
    raise SystemExit(1)
print("全部通过。")
raise SystemExit(0)
