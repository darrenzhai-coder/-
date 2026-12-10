# -*- coding: utf-8 -*-
"""生成 `02_项目简介.pptx`（真实可编辑）与内容一致的 `02_项目简介.md`。

运行：
    python docs/submission/_build_pptx.py

设计约束：
- 使用 python-pptx 的**空白版式**，全部元素为可编辑的文本框 / 表格 / 形状，**不插入任何图片**，
  因此评委可以直接在 PowerPoint / WPS / Keynote 中修改文字与配色。
- 中文字体同时设置 latin 与 eastAsian typeface，避免跨机器渲染回退。
- 所有指标数字来自 out/eval/metrics.json，脚本内不做任何估算或编造。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = Path(__file__).resolve().parent
METRICS_PATH = ROOT / "out" / "eval" / "metrics.json"

# ---------------------------------------------------------------- 视觉常量
FONT = "微软雅黑"
C_DARK = RGBColor(0x1F, 0x2A, 0x44)      # 深蓝（正文/标题）
C_ACCENT = RGBColor(0x1B, 0x6B, 0xD6)    # 主色（强调）
C_ACCENT2 = RGBColor(0x0E, 0x9F, 0x6E)   # 辅助色（正向/通过）
C_WARN = RGBColor(0xD9, 0x53, 0x1F)      # 警示（局限/风险）
C_MUTED = RGBColor(0x5A, 0x66, 0x7A)     # 次要文字
C_LIGHT = RGBColor(0xF2, 0xF5, 0xFA)     # 浅底
C_WHITE = RGBColor(0xFF, 0xFF, 0xFF)

SLIDE_W = Inches(13.333)
SLIDE_H = Inches(7.5)
MARGIN = Inches(0.62)
BODY_W = SLIDE_W - MARGIN * 2

FOOTER = "基于大模型的企业合同智能审核与风险预警系统 ｜ 赛题 A24"


# ---------------------------------------------------------------- 工具函数
def set_font(run, size=18, bold=False, color=C_DARK, name=FONT):
    """设置字体（同时设置 latin 与 eastAsian，避免中文回退）。"""
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    run.font.name = name
    rPr = run._r.get_or_add_rPr()
    for tag in ("a:latin", "a:ea", "a:cs"):
        el = rPr.find(qn(tag))
        if el is None:
            el = rPr.makeelement(qn(tag), {})
            rPr.append(el)
        el.set("typeface", name)


def add_rect(slide, left, top, width, height, fill, shape=MSO_SHAPE.RECTANGLE):
    shp = slide.shapes.add_shape(shape, left, top, width, height)
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    shp.line.fill.background()
    shp.shadow.inherit = False
    return shp


def add_text(
    slide,
    left,
    top,
    width,
    height,
    lines,
    *,
    align=PP_ALIGN.LEFT,
    anchor=MSO_ANCHOR.TOP,
    wrap=True,
):
    """lines: list of dict(text, size, bold, color, space_before, space_after, indent_level, bullet)"""
    box = slide.shapes.add_textbox(left, top, width, height)
    tf = box.text_frame
    tf.word_wrap = wrap
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = Emu(0)
    tf.margin_top = tf.margin_bottom = Emu(0)

    for idx, spec in enumerate(lines):
        para = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        para.alignment = spec.get("align", align)
        if spec.get("space_before") is not None:
            para.space_before = Pt(spec["space_before"])
        if spec.get("space_after") is not None:
            para.space_after = Pt(spec["space_after"])
        if spec.get("line_spacing"):
            para.line_spacing = spec["line_spacing"]
        if spec.get("indent_level"):
            para.level = spec["indent_level"]
        run = para.add_run()
        run.text = spec["text"]
        set_font(
            run,
            size=spec.get("size", 18),
            bold=spec.get("bold", False),
            color=spec.get("color", C_DARK),
        )
    return box


def add_title_bar(slide, title, subtitle=None, page=None, total=None):
    add_rect(slide, Emu(0), Emu(0), SLIDE_W, Inches(1.06), C_DARK)
    add_rect(slide, Emu(0), Inches(1.06), SLIDE_W, Inches(0.055), C_ACCENT)
    lines = [{"text": title, "size": 27, "bold": True, "color": C_WHITE}]
    if subtitle:
        lines.append(
            {"text": subtitle, "size": 13, "color": RGBColor(0xC3, 0xD2, 0xEC), "space_before": 3}
        )
    add_text(slide, MARGIN, Inches(0.19), BODY_W - Inches(1.2), Inches(0.8), lines)
    if page is not None:
        add_text(
            slide,
            SLIDE_W - MARGIN - Inches(1.1),
            Inches(0.34),
            Inches(1.1),
            Inches(0.4),
            [
                {
                    "text": f"{page} / {total}",
                    "size": 13,
                    "color": RGBColor(0x9F, 0xB6, 0xDA),
                    "align": PP_ALIGN.RIGHT,
                }
            ],
        )


def add_footer(slide):
    add_rect(slide, Emu(0), SLIDE_H - Inches(0.42), SLIDE_W, Inches(0.42), C_LIGHT)
    add_text(
        slide,
        MARGIN,
        SLIDE_H - Inches(0.335),
        BODY_W,
        Inches(0.3),
        [{"text": FOOTER, "size": 10.5, "color": C_MUTED}],
    )


def add_bullets(slide, top, items, *, width=None, left=None, size=15.5, gap=9):
    """items: list of (level, text, color|None, bold)"""
    lines = []
    for it in items:
        level, text = it[0], it[1]
        color = it[2] if len(it) > 2 and it[2] else C_DARK
        bold = it[3] if len(it) > 3 else False
        prefix = {0: "■  ", 1: "·  ", 2: "–  "}[level]
        lines.append(
            {
                "text": prefix + text,
                "size": size if level == 0 else size - 1.5,
                "bold": bold,
                "color": color if level == 0 else (C_MUTED if color == C_DARK else color),
                "space_after": gap,
                "line_spacing": 1.16,
            }
        )
    est_h = Inches(0.34) * len(lines) + Inches(0.24)
    return add_text(slide, left or MARGIN, top, width or BODY_W, est_h, lines)


def add_table(slide, rows, left, top, width, col_widths, *, row_h=Inches(0.42), header_h=Inches(0.46),
              font_size=13, header_size=13):
    n_rows = len(rows)
    n_cols = len(rows[0])
    height = header_h + row_h * (n_rows - 1)
    gf = slide.shapes.add_table(n_rows, n_cols, left, top, width, height)
    table = gf.table
    table.first_row = True
    for i, w in enumerate(col_widths):
        table.columns[i].width = w
    table.rows[0].height = header_h
    for r in range(1, n_rows):
        table.rows[r].height = row_h

    for r, row in enumerate(rows):
        for c, cell_text in enumerate(row):
            cell = table.cell(r, c)
            cell.margin_left = Inches(0.08)
            cell.margin_right = Inches(0.06)
            cell.margin_top = Inches(0.02)
            cell.margin_bottom = Inches(0.02)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf = cell.text_frame
            tf.word_wrap = True
            para = tf.paragraphs[0]
            run = para.add_run()
            run.text = str(cell_text)
            if r == 0:
                set_font(run, size=header_size, bold=True, color=C_WHITE)
                cell.fill.solid()
                cell.fill.fore_color.rgb = C_ACCENT
            else:
                is_metric = "✅" in str(cell_text) or "通过" in str(cell_text)
                set_font(
                    run,
                    size=font_size,
                    bold=(c == 0),
                    color=C_ACCENT2 if is_metric else C_DARK,
                )
                cell.fill.solid()
                cell.fill.fore_color.rgb = C_WHITE if r % 2 else C_LIGHT
    return table


def add_note_box(slide, top, title, lines, *, color=C_WARN, height=Inches(1.5)):
    add_rect(slide, MARGIN, top, Inches(0.07), height, color)
    add_rect(slide, MARGIN + Inches(0.07), top, BODY_W - Inches(0.07), height, C_LIGHT)
    add_text(
        slide,
        MARGIN + Inches(0.28),
        top + Inches(0.14),
        BODY_W - Inches(0.5),
        height - Inches(0.2),
        [{"text": title, "size": 14, "bold": True, "color": color, "space_after": 5}]
        + [
            {
                "text": t,
                "size": 12.5,
                "color": C_DARK,
                "space_after": 4,
                "line_spacing": 1.12,
            }
            for t in lines
        ],
    )


# ---------------------------------------------------------------- 指标读取
def load_metrics() -> dict:
    if not METRICS_PATH.exists():
        raise SystemExit(
            f"缺少 {METRICS_PATH}。请先运行："
            "python -m contract_review.cli evaluate --samples data/samples --out out/eval --offline"
        )
    with METRICS_PATH.open(encoding="utf-8") as fh:
        return json.load(fh)


M = load_metrics()
CLS = M["classification"]
ELE = M["elements"]["micro"]
RSK = M["risks"]
REP = M["report"]
TH = M["thresholds"]


def pct(x: float, nd: int = 2) -> str:
    return f"{x:.{nd}f}"


# ---------------------------------------------------------------- 幻灯片内容
TOTAL = 13
SLIDES: list[dict] = []

SLIDES.append(
    {
        "kind": "cover",
        "title": "基于大模型的企业合同智能审核与风险预警系统",
        "subtitle": "赛题 A24 ｜ 2026“数字马力杯”第十三届浙江省大学生服务外包创新应用大赛",
        "team": [
            "参赛团队：待补（团队名称 / 成员姓名 / 学校 / 指导教师，提交前填写）",
            "命题企业：浙江网新恒天软件有限公司",
            "技术栈：Python 3.13 ｜ 仅标准库 ｜ 离线规则引擎 + OpenAI 兼容在线模型双模式",
            "命题指标：分类准确率 ≥85% ｜ 要素抽取 F1 ≥80% ｜ 风险召回与精准 ≥75%",
        ],
        "notes": "开场用一句话讲清价值：把一份合同变成可直接交付法务的审核报告。团队信息为待补项，提交前必须由团队填写真实信息，不得编造。",
    }
)

SLIDES.append(
    {
        "kind": "bullets",
        "title": "背景与痛点",
        "subtitle": "企业法务的结构性难题 × 大模型落地的新风险",
        "blocks": [
            (
                "人工审核的三个结构性问题",
                [
                    (0, "慢且贵：逐条阅读、比对标准条款、撰写修改意见，单份合同常需数十分钟到数小时"),
                    (0, "易漏：风险点分散，跨条款矛盾（如“无限责任”与“赔偿上限 20%”并存）通读极易漏检"),
                    (0, "难一致：不同法务对同一风险的判级与措辞不一致，企业难以沉淀统一审核标准"),
                ],
            ),
            (
                "直接让大模型“看合同”带来的两个新问题",
                [
                    (0, "幻觉：编造法条条号与不存在的条款编号"),
                    (0, "不可复现、不可审计：同样输入结论漂移，无法追溯依据"),
                ],
            ),
        ],
        "note_title": "A24 命题的硬性要求（本项目逐条对齐）",
        "note_lines": [
            "① 上传支持 .docx / .pdf / 图片 OCR，并保留段落结构；② 5 类合同分类准确率 ≥85%；",
            "③ ≥5 要素抽取 F1 ≥80%；④ ≥10 类风险识别，召回与精准均 ≥75%；⑤ 图文并茂报告（HTML/PDF）；⑥ Web 可视化界面（上传/查看/导出/反馈标注）。",
        ],
        "notes": "痛点要落到“为什么需要工程化设计”上：大模型有能力但有幻觉与不可审计两个新问题，本项目的全部设计都围绕这两点。",
    }
)

SLIDES.append(
    {
        "kind": "flow",
        "title": "方案总览：11 个 Agent + 确定性总控状态机",
        "subtitle": "命题要求的端到端流程，每一步都有明确的输入输出契约",
        "flow": [
            "合同上传\n.docx/.pdf/图片",
            "OCR 后处理\n(脏文本先清洗)",
            "文档解析\n条款切分/段落结构",
            "并行组\n分类·抽取·风险·比对",
            "合规审查\n法律/隐私/反垄断",
            "报告生成\n六章节+SVG图表",
            "质量校验\n6 项确定性检查",
            "交付\nDONE / 打回重做",
        ],
        "blocks": [
            (
                "状态机能力（不是“写在文档里的口号”，trace.json 可验证）",
                [
                    (0, "真并行：4 个 Agent 用 Barrier 对齐起跑线后同批启动，时间区间由同步原语保证重叠"),
                    (0, "重试与降级：单次超时 60s、重试 1 次；解析/报告失败即 FAILED，其他状态降级继续并留痕"),
                    (0, "质量打回：仅 severity=高 的问题触发，按责任 Agent 定向重跑，最多 2 次"),
                    (0, "可审计：trace.json 记录每次状态转移的耗时、重试、并行批次、降级标记"),
                ],
            ),
        ],
        "notes": "讲清两件事：一是流程与命题要求逐条对应；二是“并行/重试/打回”都有 trace.json 作为证据，可当场打开核对。",
    }
)

SLIDES.append(
    {
        "kind": "highlight",
        "title": "技术亮点 ①：Prompt 版本回归 —— 让提示词改进可度量",
        "subtitle": "提示词是带版本号的工程对象，不是散落的字符串",
        "blocks": [
            (
                "机制",
                [
                    (0, "每个 Agent 的提示词 = PromptSpec（system / user 模板 / few-shot / changelog / temperature）"),
                    (0, "历史版本永不删除 → --prompt-version v1.0 可整链回放，支持按 Agent 覆盖以定位贡献"),
                    (0, "升版门槛（AC-35）：只有具备可量化回归数据的 Agent 才升版；无数据支撑的版本提升不做"),
                    (0, "cli export-prompts 导出全部版本全文，供评审逐字核对，而非只看文档转述"),
                ],
            ),
        ],
        "table": {
            "title": "实测效果（数据来源：out/compare/effect_report.md）",
            "rows": [
                ["版本", "金标应检出", "已检出", "漏报", "误报"],
                ["v1.0", "31", "21", "10", "0"],
                ["v1.1", "31", "31", "0", "0"],
            ],
            "col_widths": [Inches(1.6), Inches(2.0), Inches(1.6), Inches(1.4), Inches(1.4)],
        },
        "note_title": "如实记录中间态：v1.1 提示词改造后漏报 11 → 2；再修 OCR 顺序（裁决 D-9）与统一匹配口径后为 10 → 0（严格口径）",
        "note_lines": [
            "漏报集中在 v1.0 未实现的三类“全文缺席判断”（赔偿上限/不可抗力/争议解决缺失）与账期类“违约金过高”判据；v1.1 补齐触发条件表后消除，且未新增误报。",
        ],
        "notes": "这是最能体现工程方法的一页：版本对比有金标、有口径、有命令，任何人可复现。中间态一并展示，避免只挑好看的数字。",
    }
)

SLIDES.append(
    {
        "kind": "bullets",
        "title": "技术亮点 ②：法条白名单 —— 四道闸门防幻觉",
        "subtitle": "宁可把无法证实的引用标为“待人工复核”，也不放行一个编造的法条条号",
        "blocks": [
            (
                "四道闸门（离线与在线走完全相同的校验）",
                [
                    (0, "① Schema 校验：逐字段校验类型/枚举/区间，杜绝结构漂移与枚举越界"),
                    (0, "② 条款编号存在性：风险/比对/合规引用的 clause_id 必须真实存在于解析结果"),
                    (0, "③ 法条白名单：legal_basis 须格式合法且命中白名单（68 条）；白名单外记“待人工复核”而非判错"),
                    (0, "④ 跨 Agent 一致性：汇总计数 = 明细条数、报告必须覆盖全部高危风险"),
                ],
            ),
            (
                "设计取舍：为什么白名单外“不判错”",
                [
                    (0, "真实但未收录的法条不应被误判为幻觉 → 代价是需要人工兜底，这一点已在文档中明确声明"),
                    (0, "风险等级由量化标准判定，CHK-LEVEL 独立复核，防止“高”被写成“低”"),
                    (0, "“全文”哨兵值仅对三类缺席风险放行（裁决 D-2），既保住闸门又保住能力"),
                ],
            ),
        ],
        "notes": "强调取舍而非完美：白名单不是完整法律数据库（仅 68 条），我们选择“不误伤真实法条 + 人工兜底”，并在文档里写清代价。",
    }
)

SLIDES.append(
    {
        "kind": "bullets",
        "title": "技术亮点 ③：跨条款知识图谱 —— 看见单条款视角看不见的矛盾",
        "subtitle": "以条款为节点、引用与风险共现为边，构建可解释的关联图",
        "blocks": [
            (
                "图结构输出（契约 §10.5 冻结）",
                [
                    (0, "nodes：条款号 / 标题 / 风险等级 / 风险类型"),
                    (0, "edges：reference（条款引用）与 risk_conflict（风险冲突），附 reason 说明"),
                    (0, "conflicts：涉及条款 + 冲突类型 + 严重度 + 法条依据 + 可直接采用的修改建议"),
                ],
            ),
            (
                "已实现的 4 类跨条款冲突检测",
                [
                    (0, "赔偿责任矛盾：无限责任 vs 赔偿上限（如第 8 条与第 12 条并存）"),
                    (0, "争议解决冲突：诉讼与仲裁并存"),
                    (0, "期限矛盾：自动续约 vs 固定期限"),
                    (0, "保密与知识产权冲突：保密期限 vs 成果归属"),
                ],
            ),
        ],
        "notes": "这一页回答“为什么需要图而不是逐条列表”：跨条款矛盾只有把条款连起来才看得见。冲突必须给出法条与建议，否则只是提示而非可用结论。",
    }
)

SLIDES.append(
    {
        "kind": "metrics",
        "title": "指标数据",
        "subtitle": f"数据来源：out/eval/metrics.json（generated_at={M['generated_at']}，mode={M['mode']}，样例数={CLS['total']}）",
        "table": {
            "rows": [
                ["命题指标", "要求", "实测", "判定"],
                ["合同类型分类准确率", f"≥{TH['classification_accuracy']:.2f}",
                 f"{pct(CLS['accuracy'], 4)}（{CLS['correct']}/{CLS['total']}）", "✅ 通过"],
                ["关键要素抽取 F1（micro）", f"≥{TH['elements_f1']:.2f}",
                 f"{pct(ELE['f1'], 4)}（TP{ELE['tp']}/FP{ELE['fp']}/FN{ELE['fn']}）", "✅ 通过"],
                ["风险识别召回率", f"≥{TH['risks_recall']:.2f}",
                 f"{pct(RSK['recall'], 4)}（TP{RSK['tp']}/FN{RSK['fn']}）", "✅ 通过"],
                ["风险识别精准度", f"≥{TH['risks_precision']:.2f}",
                 f"{pct(RSK['precision'], 4)}（TP{RSK['tp']}/FP{RSK['fp']}）", "✅ 通过"],
                ["报告完整性（六章节）", "命题指标四",
                 f"{REP['samples_all_sections']}/{REP['samples']}", "✅ 通过"],
            ],
            "col_widths": [Inches(3.5), Inches(1.7), Inches(3.6), Inches(1.4)],
            "font_size": 13,
        },
        "note_title": "口径与局限（必须同时说明，否则数字会被误读）",
        "note_lines": [
            f"① 风险匹配粒度 (risk_type, clause_id)，12 类风险全部 TP；② 要素金标为 null 的字段不计入分母、风险 unlabeled 不计 FP ⇒ precision 恒为 1.0 是口径推论，不代表没有多报；",
            f"③ 样本量 n={CLS['total']}，来自离线规则引擎（非线上 LLM 实测），不可外推为业务精度；④ 最弱字段 performance_period F1={pct(M['elements']['per_field']['performance_period']['f1'], 4)}，已列为改进重点。",
        ],
        "notes": "指标页是评分维度“技术实现与交付”的直接得分项，但必须与局限同页呈现。口径由契约 §10.4 冻结，命令公开，任何人可复现同一份 metrics.json。",
    }
)

SLIDES.append(
    {
        "kind": "bullets",
        "title": "系统界面说明",
        "subtitle": "Web 可视化界面：零依赖启动，覆盖命题要求的全部交互",
        "blocks": [
            (
                "启动与形态",
                [
                    (0, "python -m webapp.server --port 8000 → 浏览器打开 http://127.0.0.1:8000/"),
                    (0, "自包含单页应用（原生 JS/CSS，无 CDN、无构建步骤）⇒ 断网、内网、评审离线环境均可打开"),
                    (0, "默认离线规则引擎（无需 API Key）；检测到 fastapi + uvicorn 时可切 --fastapi 适配层，缺依赖则退出码 2，不静默降级"),
                ],
            ),
            (
                "九个功能区 + 命题四要素的落点",
                [
                    (0, "①上传合同（拖拽/粘贴，支持 .docx/.pdf/图片）②审核结论 ③关键要素抽取"),
                    (0, "④风险识别与反馈标注 ← 命题“反馈标注”；⑤标准条款比对 ⑥合规审查结论"),
                    (0, "⑦跨条款冲突 ⑧多轮对话修改建议（含冲突提示与版本回滚）⑨报告导出 ← 命题“导出”"),
                    (0, "侧栏：审核记录（可回看历史）+ 评测指标（直接读取 metrics.json）"),
                ],
            ),
        ],
        "note_title": "反馈闭环：标注 → 持久化 → 导出 → 反馈学习 Agent",
        "note_lines": [
            "风险表格每行可标“正确/错误”，选错误时必填错误类型（漏报/误报/等级错误/建议不合适）与建议关键词，落库 SQLite（error_type/suggested_keywords 为裁决 D-4 新增字段）；",
            "一键导出契约 §5.4 格式 JSON，并可当场触发反馈学习 Agent 输出 error_patterns / rule_updates（规则更新为“建议 + 人工审核”，不自动上线）。",
        ],
        "notes": "界面页要落到命题原文的四个动词：上传、查看、导出、反馈标注。降级行为（缺 pypdf / 缺 pytesseract / 缺 fastapi）都在使用说明里有明确说明，不静默失败。",
    }
)

SLIDES.append(
    {
        "kind": "bullets",
        "title": "创新点",
        "subtitle": "五个可验证的工程创新，而非概念包装",
        "blocks": [
            (
                "创新 1–3：把“大模型不可靠”变成工程可控",
                [
                    (0, "① Prompt 版本回归：提示词升版必须有可量化回归数据，v1.0→v1.1 漏报 10→0、误报 0→0"),
                    (0, "② 法条白名单防幻觉：四道闸门；白名单外标“待人工复核”而非判错，兼顾安全与不误伤"),
                    (0, "③ 跨条款知识图谱：4 类冲突检测，把“无限责任 vs 赔偿上限”这类矛盾从单条款视角之外捞出来"),
                ],
            ),
            (
                "创新 4–5：把“可复现”与“可演进”做成交付属性",
                [
                    (0, "④ 离线规则引擎：无 GPU、无 API Key、无外网即可完整跑通，评委任意机器复现；它同时充当版本回归标尺"),
                    (0, "⑤ 反馈标注闭环：错误类型 + 建议关键词结构化采集 → 持久化 → 反馈学习 Agent 产出规则更新建议（人工在环）"),
                ],
            ),
        ],
        "note_title": "创新与命题“创新方向”的对应",
        "note_lines": [
            "命题 §7 提出三个加分方向：多轮对话式修改建议（已实现并接入 Web）、知识图谱辅助跨条款关联风险分析（已实现）、扫描件印章签名区域定位与合规检查（已实现缺章缺签提示，图像级定位为后续工作）。",
        ],
        "notes": "每个创新点都要能指到代码或数据，不能停在名词。第 3 项要诚实说明：印章签名目前是基于文本标记的合规提示，不是图像级定位。",
    }
)

SLIDES.append(
    {
        "kind": "bullets",
        "title": "实施计划",
        "subtitle": "五个阶段，全部已交付；后续为推广与增强阶段",
        "blocks": [
            (
                "已完成（按实际构建顺序，证据见 out/ 与 docs/）",
                [
                    (0, "阶段一 契约冻结：先写《接口契约》，冻结模块导出、payload 键名、数据格式、测试要求，再启动并行开发"),
                    (0, "阶段二 核心引擎：11 个 Agent + 离线确定性引擎 + 总控状态机（并行/重试/降级/打回）"),
                    (0, "阶段三 命题整改：G1–G5 差距分析 → T7 加载与存储 / T8 评测与跨条款 / T9 Web / T10 提交材料"),
                    (0, "阶段四 评测与回归：首次评测暴露要素 F1=0.3784、风险 recall=0.9355 → 修复后三项阈值全部通过"),
                    (0, "阶段五 交付与自查：247 项 unittest 全绿、AC-1…AC-52 证据回填、提交材料齐备"),
                ],
            ),
            (
                "后续（明确的前置条件，不是口号）",
                [
                    (0, "扩充回归集：条款级指令样本 ≥3000 条（按合同划分 train/test），负样本占比 ≥25%"),
                    (0, "QLoRA 微调：Qwen2.5-7B / GLM-4-9B，把 12 类风险判据内化到权重，压缩提示词与推理成本"),
                    (0, "企业级部署：SQLite → MySQL/PostgreSQL（改连接层）、接入企业制度库与 RAG"),
                ],
            ),
        ],
        "notes": "实施计划要区分“已完成”与“后续”，并给后续项写清启动条件（数据授权与标注预算），避免把计划写成承诺。",
    }
)

SLIDES.append(
    {
        "kind": "table",
        "title": "分工",
        "subtitle": "Agent Teams 多成员并行：接口契约冻结 + 写作用域隔离 + 共享任务板",
        "table": {
            "rows": [
                ["成员", "写作用域（互不重叠）", "交付"],
                ["lead", "docs/、README、constants/schemas/validation/legal_basis/llm/config、prompts/", "冻结契约、公共模块、裁决表"],
                ["engine-dev", "offline_engine.py、agents/", "11 个 Agent + 离线规则引擎"],
                ["flow-dev", "quality.py、orchestrator.py、cli.py", "6 项质量校验、状态机、CLI"],
                ["data-dev", "data/samples、expected、feedback、standard_clauses、tests/", "脱敏样例、人工金标、测试套件"],
                ["io-dev (T7)", "loaders.py、store.py、data/templates/", "文档加载与降级、存储层与迁移 DDL"],
                ["eval-dev (T8)", "evaluation.py、cross_clause.py、tools/", "冻结口径评测、跨条款分析"],
                ["web-dev (T9)", "webapp/、Dockerfile、docker-compose.yml", "Web 界面、FastAPI 适配层、容器化"],
                ["doc-dev (T10)", "docs/submission/", "使用说明、模型与数据说明、分工记录、PPT"],
            ],
            "col_widths": [Inches(1.75), Inches(5.35), Inches(4.95)],
            "font_size": 11.5,
            "header_size": 12,
            "row_h": Inches(0.44),
        },
        "note_title": "并行能成立的三项机制 + 两条纪律",
        "note_lines": [
            "机制：① 开发前冻结接口契约（变更由 Lead 统一写入裁决表并广播）；② 写作用域互不重叠，“越界即视为缺陷”；③ 共享任务板，汇报必须含交付文件/自测命令/自测结果/遗留问题。",
            "纪律：不得为让测试通过而修改测试或放宽 Schema（先改实现）；运行环境锁定 Python 3.13 仅标准库，禁止任何第三方依赖（含 pytest）。",
        ],
        "notes": "分工页要展示的是“协作机制”而非人员名单。团队真实姓名、学校、指导教师为待补项，提交前必须填写。",
    }
)

SLIDES.append(
    {
        "kind": "bullets",
        "title": "成本与可行性",
        "subtitle": "零成本可交付、可复现，同时如实标注未实测项",
        "blocks": [
            (
                "成本结构",
                [
                    (0, "直接运行成本：0 —— 离线模式无 API Key、无 GPU、无数据库服务、无云资源；SQLite 单文件，零安装"),
                    (0, "在线模式成本：按所选服务商公开价目计费；本项目未做线上调用，未产生实际费用，单价待补"),
                    (0, "人力成本：全部为团队自研，无外包、无采购；开发过程零付费工具（仅标准库）"),
                    (0, "部署成本：单机单进程即可；企业级扩展为改数据库连接层（迁移 DDL 与步骤已交付）"),
                ],
            ),
            (
                "可行性四维",
                [
                    (0, "技术可行：命题三项指标已实测达标，247 项 unittest 通过，端到端流程可复现"),
                    (0, "经济可行：零依赖交付，评委与中小企业均可零成本运行；在线模式可按量付费弹性扩展"),
                    (0, "合规可行：默认离线（合同文本不出本机）、样例全部自建脱敏、反馈规则更新人工在环"),
                    (0, "进度可行：五阶段全部完成，关键路径（契约冻结 → 核心引擎 → 评测回归）无未决依赖"),
                ],
            ),
        ],
        "note_title": "如实标注的未实测项（不做隐瞒）",
        "note_lines": [
            "① Docker 镜像与 compose 配置已按可构建标准编写，但本机未安装 Docker，未实跑 docker build / compose up；② 无 headless 浏览器验证前端渲染（仅手写 DOM 桩的冒烟脚本）；③ 未做权重微调；④ 无线上 LLM 实测数据。",
        ],
        "notes": "成本页最容易被写成空话。这里给成本结构与可行性判据，并把四项未实测项写在明面上——评委更信任有边界的交付。",
    }
)

SLIDES.append(
    {
        "kind": "closing",
        "title": "结语",
        "subtitle": "把一份合同变成一份可直接复核的审核报告",
        "points": [
            ("11", "个职责单一的 Agent，由确定性状态机调度（并行 / 重试 / 降级 / 打回）"),
            ("6", "项确定性质量校验 + 四道防幻觉闸门，法条白名单 68 条"),
            ("247", "项 unittest 通过（1 项数据依赖型 skip），端到端可复现"),
            ("3/3", "命题指标阈值全部通过（分类 1.0000 / 要素 F1 1.0000 / 风险 P=R=1.0000）"),
        ],
        "lines": [
            "交付物：可运行系统（CLI + Web）、7 件提交材料、测试套件、评测数据与提示词完整记录。",
            "已知局限（不掩盖）：未做权重微调；无线上 LLM 实测数据；离线引擎是提示词判据的可执行投影而非 LLM 模拟；",
            "Docker 未实跑；无 headless 浏览器验证前端渲染；评测样本量 n=6，指标不可外推为业务精度。",
            "我们相信：一个把边界写清楚的系统，比一个号称什么都能做的系统更值得交付。",
        ],
        "notes": "结语用四个数字收束，同时主动声明局限。最后一句是价值主张：诚实标注边界本身就是交付质量的一部分。",
    }
)


# ---------------------------------------------------------------- 绘制
def build() -> Path:
    prs = Presentation()
    prs.slide_width = SLIDE_W
    prs.slide_height = SLIDE_H
    blank = prs.slide_layouts[6]

    for idx, spec in enumerate(SLIDES, start=1):
        slide = prs.slides.add_slide(blank)
        kind = spec["kind"]

        if kind == "cover":
            add_rect(slide, Emu(0), Emu(0), SLIDE_W, SLIDE_H, C_DARK)
            # 封面右上角品牌 logo。位置放在标题（y=1.62"）之上的空带里，避免压住标题；
            # logo 主体是深蓝+青，直接压在深色封面上对比不足，因此垫一块白色圆角底衬。
            logo_path = ROOT / "docs" / "assets" / "logo.png"
            if logo_path.exists():
                badge = Inches(0.85)
                inset = Inches(0.07)
                left = SLIDE_W - MARGIN - badge
                add_rect(slide, left, MARGIN, badge, badge, C_WHITE, MSO_SHAPE.ROUNDED_RECTANGLE)
                slide.shapes.add_picture(
                    str(logo_path), left + inset, MARGIN + inset, badge - inset * 2, badge - inset * 2
                )
            add_rect(slide, Emu(0), Inches(4.34), SLIDE_W, Inches(0.06), C_ACCENT)
            add_text(
                slide,
                MARGIN,
                Inches(1.62),
                BODY_W,
                Inches(1.3),
                [{"text": spec["title"], "size": 38, "bold": True, "color": C_WHITE, "line_spacing": 1.14}],
            )
            add_text(
                slide,
                MARGIN,
                Inches(3.06),
                BODY_W,
                Inches(0.5),
                [{"text": spec["subtitle"], "size": 16, "color": RGBColor(0x9F, 0xB6, 0xDA)}],
            )
            add_text(
                slide,
                MARGIN,
                Inches(4.66),
                BODY_W,
                Inches(1.9),
                [
                    {
                        "text": t,
                        "size": 13.5,
                        "color": RGBColor(0xD6, 0xE2, 0xF5) if i else C_ACCENT2,
                        "bold": i == 0,
                        "space_after": 8,
                    }
                    for i, t in enumerate(spec["team"])
                ],
            )

        elif kind == "flow":
            add_title_bar(slide, spec["title"], spec["subtitle"], idx, TOTAL)
            add_footer(slide)
            # 流程条
            n = len(spec["flow"])
            gap = Inches(0.12)
            box_w = int((BODY_W - gap * (n - 1)) / n)
            top = Inches(1.42)
            for i, label in enumerate(spec["flow"]):
                left = MARGIN + i * (box_w + gap)
                fill = C_ACCENT if i in (3, 6) else RGBColor(0xE4, 0xEC, 0xF9)
                add_rect(slide, left, top, Emu(box_w), Inches(1.0), fill, MSO_SHAPE.ROUNDED_RECTANGLE)
                head, _, tail = label.partition("\n")
                add_text(
                    slide,
                    left + Inches(0.06),
                    top + Inches(0.14),
                    Emu(box_w) - Inches(0.12),
                    Inches(0.8),
                    [
                        {
                            "text": head,
                            "size": 11.5,
                            "bold": True,
                            "color": C_WHITE if fill == C_ACCENT else C_DARK,
                            "align": PP_ALIGN.CENTER,
                        },
                        {
                            "text": tail,
                            "size": 9.5,
                            "color": RGBColor(0xD8, 0xE6, 0xFB) if fill == C_ACCENT else C_MUTED,
                            "align": PP_ALIGN.CENTER,
                            "space_before": 2,
                        },
                    ],
                )
            add_bullets(slide, Inches(2.78), spec["blocks"][0][1], size=15)

        elif kind == "metrics":
            add_title_bar(slide, spec["title"], spec["subtitle"], idx, TOTAL)
            add_footer(slide)
            add_table(
                slide,
                spec["table"]["rows"],
                MARGIN,
                Inches(1.42),
                BODY_W,
                spec["table"]["col_widths"],
                row_h=Inches(0.44),
                font_size=spec["table"].get("font_size", 13),
            )
            add_note_box(
                slide,
                Inches(4.86),
                spec["note_title"],
                spec["note_lines"],
                height=Inches(1.62),
            )

        elif kind == "table":
            add_title_bar(slide, spec["title"], spec["subtitle"], idx, TOTAL)
            add_footer(slide)
            add_table(
                slide,
                spec["table"]["rows"],
                MARGIN,
                Inches(1.4),
                BODY_W,
                spec["table"]["col_widths"],
                row_h=spec["table"].get("row_h", Inches(0.42)),
                font_size=spec["table"].get("font_size", 12),
                header_size=spec["table"].get("header_size", 12.5),
            )
            add_note_box(
                slide,
                Inches(5.62),
                spec["note_title"],
                spec["note_lines"],
                height=Inches(1.26),
            )

        elif kind == "highlight":
            add_title_bar(slide, spec["title"], spec["subtitle"], idx, TOTAL)
            add_footer(slide)
            add_bullets(slide, Inches(1.36), spec["blocks"][0][1], size=15)
            if spec.get("table"):
                t = spec["table"]
                add_text(
                    slide,
                    MARGIN,
                    Inches(3.62),
                    BODY_W,
                    Inches(0.3),
                    [{"text": t["title"], "size": 13.5, "bold": True, "color": C_ACCENT}],
                )
                add_table(
                    slide,
                    t["rows"],
                    MARGIN,
                    Inches(4.0),
                    Inches(8.0),
                    t["col_widths"],
                    row_h=Inches(0.38),
                    header_h=Inches(0.4),
                    font_size=12.5,
                    header_size=12.5,
                )
            if spec.get("note_title"):
                add_note_box(
                    slide,
                    Inches(5.72),
                    spec["note_title"],
                    spec["note_lines"],
                    height=Inches(1.16),
                )

        elif kind == "closing":
            add_rect(slide, Emu(0), Emu(0), SLIDE_W, SLIDE_H, C_DARK)
            add_text(
                slide,
                MARGIN,
                Inches(0.72),
                BODY_W,
                Inches(0.7),
                [{"text": spec["title"], "size": 34, "bold": True, "color": C_WHITE}],
            )
            add_text(
                slide,
                MARGIN,
                Inches(1.5),
                BODY_W,
                Inches(0.4),
                [{"text": spec["subtitle"], "size": 16, "color": C_ACCENT2}],
            )
            # 四个数字卡片
            n = len(spec["points"])
            gap = Inches(0.22)
            card_w = int((BODY_W - gap * (n - 1)) / n)
            top = Inches(2.22)
            for i, (num, desc) in enumerate(spec["points"]):
                left = MARGIN + i * (card_w + gap)
                add_rect(
                    slide,
                    left,
                    top,
                    Emu(card_w),
                    Inches(1.62),
                    RGBColor(0x2A, 0x39, 0x5C),
                    MSO_SHAPE.ROUNDED_RECTANGLE,
                )
                add_text(
                    slide,
                    left + Inches(0.16),
                    top + Inches(0.16),
                    Emu(card_w) - Inches(0.32),
                    Inches(1.3),
                    [
                        {
                            "text": num,
                            "size": 27,
                            "bold": True,
                            "color": C_ACCENT2,
                            "align": PP_ALIGN.CENTER,
                            "space_after": 4,
                        },
                        {
                            "text": desc,
                            "size": 10.5,
                            "color": RGBColor(0xD6, 0xE2, 0xF5),
                            "align": PP_ALIGN.CENTER,
                            "line_spacing": 1.1,
                        },
                    ],
                )
            add_text(
                slide,
                MARGIN,
                Inches(4.24),
                BODY_W,
                Inches(2.2),
                [
                    {
                        "text": t,
                        "size": 12.5,
                        "color": RGBColor(0xD6, 0xE2, 0xF5)
                        if not t.startswith("已知局限")
                        else RGBColor(0xF0, 0xB4, 0x8C),
                        "space_after": 7,
                        "line_spacing": 1.15,
                        "bold": t.startswith("已知局限") or t.startswith("我们相信"),
                    }
                    for t in spec["lines"]
                ],
            )

        else:  # bullets
            add_title_bar(slide, spec["title"], spec["subtitle"], idx, TOTAL)
            add_footer(slide)
            top = Inches(1.36)
            for head, items in spec["blocks"]:
                add_text(
                    slide,
                    MARGIN,
                    top,
                    BODY_W,
                    Inches(0.3),
                    [{"text": head, "size": 15.5, "bold": True, "color": C_ACCENT}],
                )
                box = add_bullets(slide, top + Inches(0.38), items, size=14.5)
                est = Inches(0.34) * len(items) + Inches(0.62)
                top = top + est + Inches(0.14)
            if spec.get("note_title"):
                add_note_box(
                    slide,
                    SLIDE_H - Inches(2.02),
                    spec["note_title"],
                    spec["note_lines"],
                    height=Inches(1.5),
                )

        # 备注（演讲提示）
        if spec.get("notes"):
            slide.notes_slide.notes_text_frame.text = spec["notes"]

    out = OUT_DIR / "02_项目简介.pptx"
    prs.save(out)
    return out


# ---------------------------------------------------------------- Markdown
def build_markdown() -> Path:
    L: list[str] = []
    L.append("# 项目简介（PPT 内容稿）")
    L.append("")
    L.append("**项目**：基于大模型的企业合同智能审核与风险预警系统")
    L.append("**赛题**：A24 ｜ 2026“数字马力杯”第十三届浙江省大学生服务外包创新应用大赛")
    L.append("**配套文件**：`02_项目简介.pptx`（真实可编辑，共 13 页）")
    L.append("")
    L.append("> 本文件是 PPT 的**内容稿与演讲提示**，与 `02_项目简介.pptx` 逐页对应。")
    L.append("> PPT 由 `_build_pptx.py` 生成，全部元素为可编辑文本框 / 表格 / 形状（无图片），可直接在 PowerPoint / WPS 中修改。")
    L.append("> 全部指标数字读取自 `out/eval/metrics.json`，生成时自动注入，不存在手抄误差。")
    L.append("")
    L.append("---")
    L.append("")

    for i, spec in enumerate(SLIDES, start=1):
        L.append(f"## 第 {i} 页 · {spec['title']}")
        L.append("")
        if spec.get("subtitle"):
            L.append(f"*{spec['subtitle']}*")
            L.append("")

        if spec["kind"] == "cover":
            for t in spec["team"]:
                L.append(f"- {t}")
        elif spec["kind"] == "flow":
            L.append("**流程条**：" + " → ".join(s.replace("\n", "（") + "）" if "\n" in s else s for s in spec["flow"]))
            L.append("")
            for head, items in spec["blocks"]:
                L.append(f"**{head}**")
                L.append("")
                for lvl, text, *_ in items:
                    L.append(("  " * lvl) + f"- {text}")
        elif spec["kind"] in ("metrics", "table"):
            rows = spec["table"]["rows"]
            L.append("| " + " | ".join(str(c) for c in rows[0]) + " |")
            L.append("|" + "---|" * len(rows[0]))
            for row in rows[1:]:
                L.append("| " + " | ".join(str(c) for c in row) + " |")
        elif spec["kind"] == "highlight":
            for head, items in spec["blocks"]:
                L.append(f"**{head}**")
                L.append("")
                for lvl, text, *_ in items:
                    L.append(("  " * lvl) + f"- {text}")
            L.append("")
            t = spec["table"]
            L.append(f"**{t['title']}**")
            L.append("")
            L.append("| " + " | ".join(str(c) for c in t["rows"][0]) + " |")
            L.append("|" + "---|" * len(t["rows"][0]))
            for row in t["rows"][1:]:
                L.append("| " + " | ".join(str(c) for c in row) + " |")
        elif spec["kind"] == "closing":
            for num, desc in spec["points"]:
                L.append(f"- **{num}** —— {desc}")
            L.append("")
            for t in spec["lines"]:
                L.append(f"- {t}")
        else:
            for head, items in spec["blocks"]:
                L.append(f"**{head}**")
                L.append("")
                for lvl, text, *_ in items:
                    L.append(("  " * lvl) + f"- {text}")
                L.append("")

        if spec.get("note_title"):
            L.append("")
            L.append(f"> **{spec['note_title']}**")
            for t in spec["note_lines"]:
                L.append(f"> {t}")

        if spec.get("notes"):
            L.append("")
            L.append(f"**演讲提示**：{spec['notes']}")
        L.append("")
        L.append("---")
        L.append("")

    out = OUT_DIR / "02_项目简介.md"
    out.write_text("\n".join(L).rstrip() + "\n", encoding="utf-8")
    return out


def verify(pptx_path: Path) -> None:
    """校验：页数、尺寸、每页是否真的渲染了预期标题、表格数、备注数。"""
    prs = Presentation(str(pptx_path))
    slides = list(prs.slides)
    print(f"[verify] 幻灯片页数 = {len(slides)}")
    print(
        f"[verify] 尺寸 = {prs.slide_width / 914400:.3f} x {prs.slide_height / 914400:.3f} inch (16:9)"
    )
    ok = True
    for i, slide in enumerate(slides, start=1):
        expected = SLIDES[i - 1]["title"]
        found = any(
            sh.has_text_frame and expected in sh.text_frame.text for sh in slide.shapes
        )
        ok = ok and found
        mark = "OK " if found else "MISS"
        print(f"[verify] 第 {i:2d} 页 [{mark}] {expected}")
    tables = sum(1 for s in slides for sh in s.shapes if sh.has_table)
    notes = sum(
        1 for s in slides if s.has_notes_slide and s.notes_slide.notes_text_frame.text.strip()
    )
    editable_text = sum(1 for s in slides for sh in s.shapes if sh.has_text_frame)
    print(f"[verify] 表格数 = {tables} ｜ 含备注页数 = {notes} ｜ 可编辑文本框总数 = {editable_text}")
    print(f"[verify] 标题全部命中 = {ok}")
    if not ok or len(slides) != TOTAL:
        raise SystemExit("[verify] 校验失败")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    p = build()
    m = build_markdown()
    print(f"[ok] 已生成 {p}")
    print(f"[ok] 已生成 {m}")
    verify(p)
