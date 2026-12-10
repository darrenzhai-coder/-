# -*- coding: utf-8 -*-
"""临时自检脚本（评审用，评审后删除）。"""
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
root = Path(r"D:\Desktop\AIWorkArea\省外包A24")
m = json.loads((root / "out/eval/metrics.json").read_text(encoding="utf-8"))
docs = ["02_项目简介.md", "05_系统使用说明.md", "06_模型与数据说明.md", "07_项目分工与开发过程记录.md"]
sub = root / "docs/submission"

print("=== A. 链接目标存在性 ===")
bad = 0
for d in docs:
    t = (sub / d).read_text(encoding="utf-8")
    for link in re.findall(r"\]\(([^)]+)\)", t):
        if link.startswith("http"):
            continue
        target = link.split("#")[0]
        p = (sub / target).resolve()
        if not p.exists():
            print(f"  MISSING in {d}: {link} -> {p}")
            bad += 1
print("  失效链接数 =", bad)

print("=== B. 关键指标核对 ===")
pairs = [
    ("分类准确率", "1.0000", f"{m['classification']['accuracy']:.4f}"),
    ("要素 micro F1", "0.9286", f"{m['elements']['micro']['f1']:.4f}"),
    ("要素 macro F1", "0.9141", f"{m['elements']['macro']['f1']:.4f}"),
    ("要素 micro recall", "0.8667", f"{m['elements']['micro']['recall']:.4f}"),
    ("风险 recall", "1.0000", f"{m['risks']['recall']:.4f}"),
    ("风险 precision", "1.0000", f"{m['risks']['precision']:.4f}"),
    ("perf_period F1", "0.6667", f"{m['elements']['per_field']['performance_period']['f1']:.4f}"),
    ("party_a F1", "0.9091", f"{m['elements']['per_field']['party_a']['f1']:.4f}"),
]
for name, claim, truth in pairs:
    print(f"  {name}: claim={claim} truth={truth} {'OK' if claim == truth else '*** MISMATCH ***'}")

print("=== C. 文档中所有 4 位小数 ===")
allowed = {"1.0000", "0.9286", "0.9141", "0.8667", "0.8611", "0.8333", "0.6667", "0.5000",
           "0.9091", "0.9355", "0.3784", "0.3214", "0.2857", "0.2361", "0.7500", "0.8500", "0.8000"}
seen = {}
for d in docs:
    t = (sub / d).read_text(encoding="utf-8")
    for v in set(re.findall(r"\b\d\.\d{4}\b", t)):
        seen.setdefault(v, set()).add(d)
for v in sorted(seen):
    tag = "in-metrics/evidence" if v in allowed else "*** UNVERIFIED ***"
    print(f"  {v}: {tag} <- {sorted(seen[v])}")

print("=== D. CLI 子命令与参数 ===")
cli = (root / "contract_review/cli.py").read_text(encoding="utf-8")
subcmds = ["run", "batch", "compare-versions", "revise", "feedback", "export-prompts", "evaluate", "serve", "selftest"]
for c in subcmds:
    print(f"  add_parser('{c}') {'OK' if f'\"{c}\"' in cli else '*** MISSING ***'}")
for flag in ["--offline", "--model", "--base-url", "--prompt-version", "--out", "--timeout",
             "--audit-time", "--input", "--file", "--samples", "--golden", "--request",
             "--version", "--golden-dir", "--port", "--host"]:
    print(f"  flag {flag} {'OK' if f'\"{flag}\"' in cli else '*** MISSING ***'}")

print("=== E. 整数指标核对 ===")
ints = [("risk TP", 31, m["risks"]["tp"]), ("risk FP", 0, m["risks"]["fp"]),
        ("risk FN", 0, m["risks"]["fn"]), ("elem TP", 26, m["elements"]["micro"]["tp"]),
        ("elem FN", 4, m["elements"]["micro"]["fn"]), ("cls correct", 6, m["classification"]["correct"]),
        ("cls total", 6, m["classification"]["total"]),
        ("report all", 6, m["report"]["samples_all_sections"]),
        ("must_detect", 31, sum(v["must_detect"] for v in m["risks"]["per_sample"])),
        ("risk types", 12, len(m["risks"]["per_type"]))]
for name, claim, truth in ints:
    print(f"  {name}: claim={claim} truth={truth} {'OK' if claim == truth else '*** MISMATCH ***'}")

print("=== F. pptx 结构 ===")
from pptx import Presentation
prs = Presentation(str(sub / "02_项目简介.pptx"))
slides = list(prs.slides)
pics = sum(1 for s in slides for sh in s.shapes if sh.shape_type == 13)
txt = sum(1 for s in slides for sh in s.shapes if sh.has_text_frame)
tbl = sum(1 for s in slides for sh in s.shapes if sh.has_table)
print(f"  页数={len(slides)} 文本框={txt} 表格={tbl} 图片={pics}")

print("=== G. 声明性文字是否出现（局限如实声明） ===")
allt = "".join((sub / d).read_text(encoding="utf-8") for d in docs) + (sub / "02_项目简介.md").read_text(encoding="utf-8")
for kw in ["未做权重微调", "无线上 LLM 实测", "可执行投影", "未实跑", "headless", "待补", "68 条"]:
    print(f"  '{kw}': {'OK' if kw in allt else '*** MISSING ***'}")
