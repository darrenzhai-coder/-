#!/usr/bin/env python
"""命令行指标评测（契约 §10.4）：读金标 + 运行结果 → `out/eval/metrics.json` + `metrics.md`。

用法（在仓库根目录运行）：

    python tools/evaluate.py                                  # 金标 data/expected，结果 out/run
    python tools/evaluate.py --runs out/batch                 # 批量跑的结果目录
    python tools/evaluate.py --samples data/samples --offline # 一条命令：离线引擎跑样例 → 出指标
    python tools/evaluate.py --gold <合并金标.json> --samples-json <样例.json>   # 临时数据自测
    python tools/evaluate.py --generated-at 2026-01-01T00:00:00  # 固定时间戳，便于复现

退出码：
    0  正常（阈值不达标也算正常，判定写在 metrics.json 的 pass 里）
    2  参数用法错误
    3  金标或运行结果缺失 —— **不写 metrics.json**，避免 Web `/api/metrics` 读到一份
       "0 样例"的假指标（契约 §10.6 要求文件不存在时 404 + 提示先跑 evaluate）
    4  阈值不达标且指定了 `--fail-on-threshold`

与 `batch` 退出码的关系（重要）：
    `--samples` 模式下会调用 `cli batch`。flow-dev 已给 batch 加了 `--allow-failures`
    （有失败样例且未带该 flag 时返回 1）。评测**必须**带这个 flag：评测的口径是
    "失败样例以无产物形态进入分母"，把准确率拉低而不是让指标消失；若因 batch 返回 1
    就终止，失败样例反而不进分母，与评测口径自相矛盾。
    该 flag 用**能力探测**决定是否追加（见 `_batch_supports_allow_failures`），
    这样它落地前后 evaluate 都不会被 argparse 的 exit 2 打挂，也无需二次改动。
    兜底：万一 batch 仍以非 0 退出，只要 `batch_summary.json` 已落盘（它在 cmd_batch
    末尾才写，存在即代表"全部被尝试的样例"已枚举）就继续评测并告警；没有 summary 时
    无法确定真实分母，宁可退出码 3 也不产出一份分母悄悄缩小的假指标。

输入约定：
- 金标：`data/expected/risk_expectations.json`（契约 §5.3）与
  `data/expected/element_expectations.json`（契约 §10.4）；任一存在即可跑，缺失的按空处理并告警。
- 运行结果：目录下每个样例一个子目录，内含 orchestrator 落盘的
  `01_parse.json` … `09_validate.json` / `report.md`（契约 §3.4 的 `_STATE_FILES` 命名）。
  样例集合以 `batch_summary.json` 的 `entries` 为准（它记录全部**被尝试过**的样例），
  因此中途失败的样例也会以"无产物"形态进入分母 —— 指标只能因失败而下降，不能因失败而消失。
- 默认路径锚定仓库根目录，从任意工作目录调用读写的是同一份产物。
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contract_review.evaluation import (  # noqa: E402  (需先补 sys.path)
    evaluate,
    metrics_markdown,
)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_MISSING_INPUT = 3
EXIT_THRESHOLD = 4

# 默认路径锚定仓库根目录：从任意工作目录调用都读写同一份产物，
# 避免"在别的目录跑一次，静默写到别处 / 找不到金标"。
DEFAULT_RUNS = str(ROOT / "out" / "run")
DEFAULT_EXPECTED = str(ROOT / "data" / "expected")
DEFAULT_OUT = str(ROOT / "out" / "eval")

# orchestrator 落盘的状态文件名（契约 §3.4 `_STATE_FILES`）
_STATE_FILE_NAMES = (
    "01_parse.json", "02_ocr.json", "03_classify.json", "04_extract.json",
    "05_risk.json", "06_compare.json", "07_compliance.json", "08_report.json",
    "09_validate.json",
)


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------
def _read_json(path: Path) -> Any:
    """读 JSON。文件不存在是**正常情况**（可选输入），静默返回 None；
    只有"文件在但读不动/解析不了"才告警 —— 否则"数据未就绪"这条正常路径会刷一堆噪声。"""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[evaluate][warn] 解析失败 {path}：{type(exc).__name__}: {exc}", file=sys.stderr)
        return None


def load_gold(expected_dir: Path, gold_file: Optional[Path]) -> Dict[str, Any]:
    """返回拆分式金标 `{"risks": ..., "elements": ...}`（缺失的部分为空字典）。"""
    if gold_file is not None:
        data = _read_json(gold_file)
        if not isinstance(data, dict):
            return {}
        if isinstance(data.get("risks"), dict) or isinstance(data.get("elements"), dict):
            return {"risks": data.get("risks") or {}, "elements": data.get("elements") or {}}
        return {"risks": data, "elements": data}

    risks = _read_json(expected_dir / "risk_expectations.json")
    elements = _read_json(expected_dir / "element_expectations.json")
    if risks is None and elements is None:
        return {}
    if risks is None:
        print(
            f"[evaluate][warn] 缺少 {expected_dir / 'risk_expectations.json'}，"
            "风险指标将按'金标为空'计算（recall/precision 恒为 0）",
            file=sys.stderr,
        )
    if elements is None:
        print(
            f"[evaluate][warn] 缺少 {expected_dir / 'element_expectations.json'}，"
            "要素指标将按'金标为空'计算（F1 恒为 0）",
            file=sys.stderr,
        )
    return {"risks": risks or {}, "elements": elements or {}}


def _envelope_output(path: Path) -> Dict[str, Any]:
    """读 envelope 文件并返回 `output`；文件本身是裸 output 时原样返回。"""
    data = _read_json(path)
    if not isinstance(data, dict):
        return {}
    output = data.get("output")
    if isinstance(output, dict):
        return output
    return data


def _has_run_output(directory: Path) -> bool:
    """目录里是否有 orchestrator 的落盘文件（**任一**状态文件即可）。

    不能只认 04/05 号文件：跑到一半失败的样例（只有 `01_parse.json`）同样是
    "总样例数"的一部分。把它排除会让分类准确率的分母悄悄缩小、指标虚高 ——
    这是指标模块最不能有的错误（指标只能因失败而下降，不能因失败而消失）。
    """
    return any((directory / name).is_file() for name in _STATE_FILE_NAMES)


def _sample_dirs(runs_dir: Path) -> List[Path]:
    if not runs_dir.is_dir():
        return []
    found: List[Path] = []
    if _has_run_output(runs_dir):
        found.append(runs_dir)
    for child in sorted(runs_dir.iterdir()):
        if child.is_dir() and _has_run_output(child):
            found.append(child)
    return found


def _sample_from_dir(directory: Path, filename: Optional[str]) -> Dict[str, Any]:
    """从一个样例的输出目录还原评测输入。"""
    if not filename:
        summary = _read_json(directory / "run_summary.json")
        if isinstance(summary, dict) and isinstance(summary.get("filename"), str):
            filename = summary["filename"]
    if not filename:
        name = directory.name
        filename = name if name.endswith((".txt", ".md")) else name + ".txt"

    classify = _envelope_output(directory / "03_classify.json")
    extract = _envelope_output(directory / "04_extract.json")
    risk = _envelope_output(directory / "05_risk.json")
    report = _envelope_output(directory / "08_report.json")

    report_markdown = None
    report_md_path = directory / "report.md"
    if report_md_path.is_file():
        try:
            report_markdown = report_md_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            report_markdown = None

    return {
        "filename": filename,
        "contract_type": classify.get("contract_type"),
        "elements": extract,
        "risks": risk.get("risks") or [],
        "report": {
            "sections": report.get("sections"),
            "report_markdown": report.get("report_markdown") or report_markdown,
        },
    }


def _empty_sample(filename: str, state: Any = None) -> Dict[str, Any]:
    """没有产物的样例（运行失败/中断）：按"什么都没识别出来"参与评测。

    分类预测为空 ⇒ 与金标不等 ⇒ 记不正确；风险与要素为空 ⇒ 全部记 FN。
    `state` 仅作诊断信息，`evaluate` 会忽略未知键。
    """
    return {
        "filename": filename,
        "contract_type": None,
        "elements": {},
        "risks": [],
        "report": None,
        "state": state,
    }


def load_samples_from_runs(runs_dir: Path) -> List[Dict[str, Any]]:
    """从 orchestrator 的落盘目录还原评测所需的样例结果。

    样例集合优先以 `batch_summary.json` 的 `entries` 为准：它记录了**全部被尝试过的样例**
    （包括中途失败、连输出目录都没建起来的那些），这样"总样例数"才等于真实运行规模。
    没有 summary 时退回扫描子目录。
    """
    samples: List[Dict[str, Any]] = []
    covered: set = set()

    summary = _read_json(runs_dir / "batch_summary.json")
    if isinstance(summary, dict) and isinstance(summary.get("entries"), list):
        for entry in summary["entries"]:
            if not isinstance(entry, dict):
                continue
            filename = entry.get("file") if isinstance(entry.get("file"), str) else None
            out_dir = entry.get("out_dir")
            directory = Path(out_dir) if isinstance(out_dir, str) else None
            if directory is not None and _has_run_output(directory):
                covered.add(str(directory.resolve()).lower())
                samples.append(_sample_from_dir(directory, filename))
            else:
                samples.append(_empty_sample(filename or "", entry.get("state")))

    for directory in _sample_dirs(runs_dir):
        if str(directory.resolve()).lower() in covered:
            continue
        samples.append(_sample_from_dir(directory, None))
    return samples


def load_samples_json(path: Path) -> List[Dict[str, Any]]:
    data = _read_json(path)
    if isinstance(data, dict):
        data = data.get("samples")
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _mode_from_runs(runs_dir: Path) -> Optional[str]:
    for directory in _sample_dirs(runs_dir):
        summary = _read_json(directory / "run_summary.json")
        if isinstance(summary, dict) and isinstance(summary.get("mode"), str):
            return summary["mode"]
    return None


def _batch_supports_allow_failures() -> bool:
    """`cli batch` 是否已支持 `--allow-failures`（flow-dev 正在加）。

    能力探测而不是硬加：硬加会让老版本 argparse 直接 `SystemExit(2)`，把评测打挂。
    探测只调用 `build_parser().parse_args(...)` —— `cli.main` 里 handler 是在
    `parse_args` **之后**才 dispatch 的，所以这一步没有任何副作用（不会真的跑 batch）。
    """
    try:
        from contract_review.cli import build_parser
    except Exception:  # pragma: no cover - CLI 不可导入时按"不支持"处理
        return False
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stderr(buffer):
            build_parser().parse_args(["batch", "--allow-failures"])
    except SystemExit:
        return False
    except Exception:  # pragma: no cover - 解析异常一律按不支持
        return False
    return True


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="evaluate",
        description="契约 §10.4 指标评测：分类准确率 / 要素字段级 F1 / 风险召回精准 / 报告完整性",
    )
    parser.add_argument("--runs", default=DEFAULT_RUNS, help=f"运行结果目录（默认 {DEFAULT_RUNS}）")
    parser.add_argument(
        "--samples",
        default=None,
        help="样例**文本**目录：给出时先用引擎跑一遍（等价 `cli batch`）再评测，落盘到 --runs-out"
             "（默认 <out>/runs）。与 --runs 二选一，本参数优先；用于一条命令从 data/samples 直出指标。",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="配合 --samples：强制离线规则引擎。评测本身不需要该开关（模式从 run_summary.json 读取）",
    )
    parser.add_argument("--runs-out", default=None, help="--samples 模式下引擎落盘目录（默认 <out>/runs）")
    parser.add_argument("--expected-dir", default=DEFAULT_EXPECTED, help=f"金标目录（默认 {DEFAULT_EXPECTED}）")
    parser.add_argument("--gold", default=None, help="合并式金标 JSON（临时/自测数据用，优先于 --expected-dir）")
    parser.add_argument("--samples-json", default=None, help="样例结果 JSON（临时/自测数据用，优先于 --runs）")
    parser.add_argument("--out", default=DEFAULT_OUT, help=f"输出目录（默认 {DEFAULT_OUT}）")
    parser.add_argument("--mode", default=None, help="审核模式（默认从 run_summary.json 推断，否则 offline）")
    parser.add_argument("--generated-at", default=None, help="覆盖 generated_at（固定时间戳，便于复现）")
    parser.add_argument("--fail-on-threshold", action="store_true", help="阈值不达标时退出码 4")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    runs_dir = Path(args.runs)
    out_dir = Path(args.out)

    # `--samples <文本目录>`：先用引擎跑一遍（复用 cli 的 batch 处理器，不重复实现调度），
    # 再对落盘结果评测。让"从样例到指标"是一条命令、可复现，而不是手工两步。
    if args.samples:
        samples_text_dir = Path(args.samples)
        if not samples_text_dir.is_dir():
            print(f"[evaluate] 错误：--samples 目录不存在：{samples_text_dir}", file=sys.stderr)
            return EXIT_USAGE
        runs_dir = Path(args.runs_out) if args.runs_out else out_dir / "runs"
        from contract_review.cli import main as cli_main  # 延迟导入：评测不依赖 CLI 可用

        batch_argv = ["batch", "--samples", str(samples_text_dir), "--out", str(runs_dir)]
        if args.offline:
            batch_argv.append("--offline")
        if _batch_supports_allow_failures():
            # 评测**需要把失败样例计入分母**（见 load_samples_from_runs：失败样例以"无产物"
            # 形态进入总样例数，把准确率拉低而不是让指标消失）。因此必须告诉 batch
            # "有样例失败也别用退出码 1 表达"——否则 evaluate 会在下面直接终止，
            # 失败样例反而不进分母，与评测口径自相矛盾。
            # 失败样例由 evaluate 自身的 batch_summary/gold_missing/无产物逻辑处理。
            batch_argv.append("--allow-failures")
        print(f"[evaluate] 先用引擎跑样例：{' '.join(batch_argv)}")
        code = cli_main(batch_argv)
        if code != 0:
            # 兜底：即使 batch 仍以非 0 退出（flag 未落地 / 实现口径不同），只要
            # batch_summary.json 已落盘，就说明"全部被尝试的样例"已知 —— 失败样例能进分母，
            # 继续评测比终止更有价值。没有 summary 时无法确定真实分母，
            # 静默按现存产物评测会让分母悄悄缩小、指标虚高，此时宁可失败。
            if (runs_dir / "batch_summary.json").is_file():
                print(
                    f"[evaluate][warn] 引擎批量审核返回 exit={code}，但 batch_summary.json 已落盘；"
                    "失败样例将按「无产物」进入分母，继续评测。",
                    file=sys.stderr,
                )
            else:
                print(
                    f"[evaluate] 错误：引擎批量审核失败（exit={code}）且未落盘 batch_summary.json，"
                    "无法确定真实样例总数（分母会悄悄缩小），未写 metrics.json。",
                    file=sys.stderr,
                )
                return EXIT_MISSING_INPUT

    gold = load_gold(Path(args.expected_dir), Path(args.gold) if args.gold else None)
    if not gold or (not gold.get("risks") and not gold.get("elements")):
        print(
            f"[evaluate] 错误：金标缺失（{args.expected_dir} 下没有 risk_expectations.json / "
            "element_expectations.json，且未提供 --gold）。无法计算漏报/误报，已终止且未写 metrics.json。",
            file=sys.stderr,
        )
        return EXIT_MISSING_INPUT

    if args.samples_json:
        samples = load_samples_json(Path(args.samples_json))
        if not samples:
            print(f"[evaluate] 错误：--samples-json 未读到任何样例：{args.samples_json}", file=sys.stderr)
            return EXIT_MISSING_INPUT
    else:
        samples = load_samples_from_runs(runs_dir)
        if not samples:
            print(
                f"[evaluate] 错误：{runs_dir} 下没有可评测的运行结果（未找到 03/04/05/08 号落盘文件）。"
                "请先执行 `python -m contract_review.cli run` 或 `batch`；已终止且未写 metrics.json。",
                file=sys.stderr,
            )
            return EXIT_MISSING_INPUT

    mode = args.mode or (_mode_from_runs(runs_dir) if not args.samples_json else None) or "offline"
    prompt_versions = {}
    for directory in _sample_dirs(runs_dir):
        summary = _read_json(directory / "run_summary.json")
        if isinstance(summary, dict) and isinstance(summary.get("prompt_versions"), dict):
            prompt_versions = summary["prompt_versions"]
            break

    metrics = evaluate(samples, gold, prompt_versions, mode)
    if args.generated_at:
        metrics["generated_at"] = args.generated_at

    out_dir.mkdir(parents=True, exist_ok=True)
    metrics_path = out_dir / "metrics.json"
    markdown_path = out_dir / "metrics.md"
    metrics_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown_path.write_text(metrics_markdown(metrics), encoding="utf-8")

    classification = metrics["classification"]
    micro = metrics["elements"]["micro"]
    risks = metrics["risks"]
    report = metrics["report"]
    print(
        f"[evaluate] 样例={classification['total']} "
        f"分类准确率={classification['accuracy']:.4f} ({classification['correct']}/{classification['total']}) "
        f"要素micro-F1={micro['f1']:.4f} (tp={micro['tp']}/fn={micro['fn']}) "
        f"风险recall={risks['recall']:.4f} precision={risks['precision']:.4f} "
        f"(tp={risks['tp']}/fp={risks['fp']}/fn={risks['fn']}/unlabeled={risks['unlabeled']}) "
        f"报告六章节齐全={report['samples_all_sections']}/{report['samples']}"
    )
    print(f"[evaluate] pass={json.dumps(metrics['pass'], ensure_ascii=False)}")
    print(f"[evaluate] 已写入 {metrics_path} 与 {markdown_path}")

    if args.fail_on_threshold and not all(metrics["pass"].values()):
        return EXIT_THRESHOLD
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
