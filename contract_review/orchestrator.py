"""总控调度 Agent：状态机 + 并行 + 打回 + 超时降级（AC-9/10/11/12/13/14）。

状态机（AC-8/AC-9）：

    INIT → PARSING → [OCR] → ┌ CLASSIFYING ┐ → COMPLIANCE → REPORTING → VALIDATING → DONE
                             │ EXTRACTING │                                     ↓
                             │ RISK       │                                  FAILED
                             └ COMPARING  ┘

关键约定（与 docs/接口契约.md §3.4 逐条对应）：

1. **真并行**（AC-11）：并行组四个 Agent 用 `ThreadPoolExecutor` 同时启动，
   启动前用一个 `threading.Barrier` 对齐，因此四项 trace 的
   `parallel_batch` 相同且 `[started_at, ended_at]` 区间真实重叠（可被测试断言）。
2. **类型对齐补偿**：并行阶段 RISK 拿不到合同类型（`contract_type=None`）；
   合并后若分类结果为 {劳动合同, 保密协议}，或风险输出为空，则用分类结果
   **补偿调用 RISK 一次**（不计入 redo_count，trace 中 `parallel_batch=None`），
   结果按 `(clause_id, risk_type)` 去重合并（冲突时以补偿调用为准，因为它拿到了真实类型）。
3. **打回**（AC-10）：只按 validator 输出中 `severity="高"` 的 issue 路由，
   去重并保持流程顺序重跑；`redo_count` 上限 `config.redo_max_retries`(2)，
   超限则 `state=DONE` 并在 warnings 中说明"仍有未通过项"。
4. **超时/失败**（AC-12/AC-13）：`LLMTimeout` 由 BaseAgent 按 `timeout_retries` 重试；
   仍失败时——`state ∈ CRITICAL_STATES`(PARSING/REPORTING) → `state=FAILED` 并停止；
   其余状态降级继续（trace `degraded=True` + warnings），最终 `state=DONE`。
5. **不抛异常**：`run()` 全程兜底，任何意外都转成 `state=FAILED` + warnings。
6. **确定性**（AC-34）：离线模式下 `audit_time` 取契约 §3.2 规定的固定字符串"未提供"，
   保证"固定输入 → 固定输出"。

设计取舍（两处契约未明确、由本实现显式定义）：

- **打回期间关键状态重跑失败**：保留上一版成功输出并记 warning，不让一次抖动
  把已经完整的流程打成 FAILED；初始调用失败仍按第 4 条直接 FAILED。
- **打回判据来源**：以 ValidatorAgent 的 `output.issues` 为主，同时并入
  `quality.run_checks` 的确定性结论（去重合并）。契约要求 validator 是打回入口，
  而 quality 是它的确定性内核；两者取并集可避免"校验器漏判 → 缺陷输出直接交付"。
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import constants as C
from . import quality
from .config import Config
from .llm import BaseClient, build_client
from .schemas import empty_envelope

# 状态 → 落盘文件名（序号即状态机顺序，契约 §3.4）
_STATE_FILES: Tuple[Tuple[str, str], ...] = (
    (C.STATE_PARSING, "01_parse.json"),
    (C.STATE_OCR, "02_ocr.json"),
    (C.STATE_CLASSIFYING, "03_classify.json"),
    (C.STATE_EXTRACTING, "04_extract.json"),
    (C.STATE_RISK, "05_risk.json"),
    (C.STATE_COMPARING, "06_compare.json"),
    (C.STATE_COMPLIANCE, "07_compliance.json"),
    (C.STATE_REPORTING, "08_report.json"),
    (C.STATE_VALIDATING, "09_validate.json"),
)

# 契约 §6：这两类合同的判据依赖合同类型，需要补偿调用 RISK
_TYPE_ALIGNMENT_TYPES = {"劳动合同", "保密协议"}

# 并行组批次名
_BATCH_PARALLEL = "batch-1"


@dataclass
class RunResult:
    """一次完整审核的结果（契约 §3.4）。"""

    state: str
    filename: str
    contract_type: Optional[str]
    envelopes: Dict[str, dict]
    trace: List[dict]
    issues: List[dict]
    out_dir: Optional[str]
    mode: str
    redo_count: int
    warnings: List[str] = field(default_factory=list)

    def risk_counts(self) -> Dict[str, int]:
        """按最终风险输出统计高/中/低（用实际条目数，而非 risk_summary）。"""
        counts = {"高": 0, "中": 0, "低": 0}
        envelope = self.envelopes.get(C.AGENT_RISK) or {}
        output = envelope.get("output") if isinstance(envelope, dict) else None
        risks = output.get("risks") if isinstance(output, dict) else None
        for risk in risks if isinstance(risks, list) else []:
            if isinstance(risk, dict) and risk.get("level") in counts:
                counts[risk["level"]] += 1
        return counts

    def risk_counts_label(self) -> str:
        counts = self.risk_counts()
        return f"高{counts['高']}/中{counts['中']}/低{counts['低']}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "filename": self.filename,
            "contract_type": self.contract_type,
            "mode": self.mode,
            "redo_count": self.redo_count,
            "risk_counts": self.risk_counts(),
            "warnings": list(self.warnings),
            "issues": list(self.issues),
            "trace": list(self.trace),
            "agents": sorted(self.envelopes.keys()),
            "out_dir": self.out_dir,
        }


class Orchestrator:
    """总控调度 Agent。"""

    def __init__(self, config: Config, client: Optional[BaseClient] = None) -> None:
        self.config = config
        self.client = client if client is not None else build_client(config)
        self._lock = threading.Lock()
        self._seq = 0
        self._trace: Dict[int, Dict[str, Any]] = {}
        self._warnings: List[str] = []
        self._envelopes: Dict[str, dict] = {}
        self._redo_count = 0
        self._prompt_version_cache: Optional[Dict[str, str]] = None

    # ------------------------------------------------------------------
    # 对外入口
    # ------------------------------------------------------------------
    def run(
        self,
        contract_text: str,
        *,
        filename: str = "contract.txt",
        standard_clauses: Optional[List[dict]] = None,
        user_instruction: Optional[str] = None,
        out_dir: Optional[str] = None,
        paragraphs: Optional[List[dict]] = None,
        needs_ocr: Optional[bool] = None,
    ) -> RunResult:
        """执行一次完整审核。

        `paragraphs` 是契约 §10.7 的扩展入参（来自 `loaders.LoadResult.paragraphs`），
        供解析 Agent 定位条款所在页/段落；纯文本调用方可不传（等价空列表）。
        `needs_ocr` 来自 `loaders.LoadResult.needs_ocr`（图片 / 无文本层 PDF），
        用于 `enable_ocr="auto"` 的触发判定（见 `_ocr_needed`）。
        新增**可选**关键字参数不改变 §3.4 冻结签名的既有调用方式。
        """
        self._reset()
        filename = filename or "contract.txt"
        if not isinstance(contract_text, str):
            contract_text = "" if contract_text is None else str(contract_text)
        if standard_clauses is None:
            standard_clauses = self._load_standard_clauses()
        standard_clauses = [s for s in standard_clauses if isinstance(s, dict)]
        self._paragraphs = (
            [p for p in paragraphs if isinstance(p, dict)]
            if isinstance(paragraphs, list)
            else []
        )
        self._needs_ocr = bool(needs_ocr)

        state = C.STATE_INIT
        try:
            state = self._pipeline(
                contract_text, filename, standard_clauses, user_instruction
            )
        except Exception as exc:  # 兜底：run() 绝不向上抛异常
            state = C.STATE_FAILED
            self._warnings.append(
                f"总控捕获到未预期异常，已终止流程：{type(exc).__name__}: {exc}"
            )

        result = RunResult(
            state=state,
            filename=filename,
            contract_type=self._contract_type(),
            envelopes=dict(self._envelopes),
            trace=self._trace_list(),
            issues=self._last_issues,
            out_dir=None,
            mode=getattr(self.client, "backend", "unknown"),
            redo_count=self._redo_count,
            warnings=list(self._warnings),
        )
        if out_dir:
            try:
                written = self._write_outputs(out_dir, result)
                result.out_dir = written
            except Exception as exc:
                result.warnings.append(
                    f"落盘失败（不影响审核结论）：{type(exc).__name__}: {exc}"
                )
        return result

    # ------------------------------------------------------------------
    # 状态机主体
    # ------------------------------------------------------------------
    def _pipeline(
        self,
        contract_text: str,
        filename: str,
        standard_clauses: List[dict],
        user_instruction: Optional[str],
    ) -> str:
        # --- 1. OCR（文档摄取阶段，先于解析） --------------------------
        # 理由：OCR 脏文本若先交给解析 Agent，会污染下游全部判断（条款编号、
        # 主体名称、风险判据关键词都基于脏文本），而 OCR 后处理的 cleaned_text
        # 才是可解析的正文。因此 OCR 触发时先跑 OCR，并把 cleaned_text 作为
        # 解析及后续全部 Agent 的 contract_text。
        text_for_downstream = contract_text
        if self._ocr_needed(contract_text, filename):
            ocr_env = self._call(C.STATE_OCR, C.AGENT_OCR, {"ocr_text": contract_text})
            self._envelopes[C.AGENT_OCR] = ocr_env
            cleaned = self._out(ocr_env).get("cleaned_text")
            if self._is_ok(ocr_env) and isinstance(cleaned, str) and cleaned.strip():
                text_for_downstream = cleaned
                self._warnings.append(
                    "OCR 后处理已完成：解析及后续 Agent 使用 cleaned_text（不再使用原始脏文本）"
                )
            else:
                self._warnings.append("OCR 未产出可用 cleaned_text，下游回退使用原始文本")
        # 契约 §10.7：seal_check 由 seals/signatures 派生，供合规 Agent 判"缺章缺签"
        self._seal_check = self._derive_seal_check(text_for_downstream)

        # --- 2. PARSING（关键状态） ------------------------------------
        parse_env = self._call(
            C.STATE_PARSING,
            C.AGENT_PARSER,
            {"contract_text": text_for_downstream, "paragraphs": list(self._paragraphs)},
        )
        self._envelopes[C.AGENT_PARSER] = parse_env
        if not self._is_ok(parse_env):
            self._warnings.append("关键状态 PARSING 失败，流程终止（state=FAILED）")
            return C.STATE_FAILED
        clauses = self._list_out(parse_env, "clauses")
        # 解析异常必须进入 warnings（CLI 高亮 + run_summary.warnings + Web 的 warnings 区），
        # 否则"非合同输入"会被当成一次成功的审核（01_parse.json 里其实已有 anomaly=true）。
        if self._out(parse_env).get("anomaly"):
            parse_issues = [
                str(item) for item in self._as_list(self._out(parse_env).get("parse_issues"))
            ]
            detail = "；".join(parse_issues[:3]) or "解析器标记 anomaly=true 但未给出具体原因"
            self._warnings.append(
                f"解析异常（输入可能不是合同文本，结论仅供参考）：{detail}"
            )

        # --- 3. 并行组（AC-11） ---------------------------------------
        tasks: List[Tuple[str, str, Dict[str, Any]]] = [
            (
                C.STATE_CLASSIFYING,
                C.AGENT_CLASSIFIER,
                {"contract_text": text_for_downstream, "clauses": clauses},
            ),
            (
                C.STATE_EXTRACTING,
                C.AGENT_EXTRACTOR,
                {"contract_text": text_for_downstream, "clauses": clauses},
            ),
            (
                C.STATE_RISK,
                C.AGENT_RISK,
                {
                    "clauses": clauses,
                    "contract_type": None,
                    "contract_text": text_for_downstream,
                },
            ),
            (
                C.STATE_COMPARING,
                C.AGENT_COMPARATOR,
                {"clauses": clauses, "standard_clauses": standard_clauses},
            ),
        ]
        self._run_group(tasks, _BATCH_PARALLEL)

        contract_type = self._contract_type()

        # --- 4. 类型对齐补偿调用 --------------------------------------
        self._compensate_risk(clauses, contract_type, text_for_downstream)

        # 契约 §10.7：跨条款冲突分析（模块未就绪时优雅跳过，不影响主流程）
        self._cross_clause = self._compute_cross_clause(clauses)

        # --- 5. COMPLIANCE（可关闭，非关键） --------------------------
        if self.config.enable_compliance:
            compliance_env = self._call(
                C.STATE_COMPLIANCE,
                C.AGENT_COMPLIANCE,
                {
                    "risks": self._list_out(self._envelopes.get(C.AGENT_RISK), "risks"),
                    "comparisons": self._list_out(
                        self._envelopes.get(C.AGENT_COMPARATOR), "comparisons"
                    ),
                    "clauses": clauses,
                    "suggestions": self._suggestions(),
                    "seal_check": dict(self._seal_check),
                },
            )
            self._envelopes[C.AGENT_COMPLIANCE] = compliance_env

        # --- 6. REPORTING（关键状态） ---------------------------------
        report_env = self._call(
            C.STATE_REPORTING,
            C.AGENT_REPORTER,
            self._report_payload(
                filename, clauses, contract_type, text_for_downstream
            ),
        )
        self._envelopes[C.AGENT_REPORTER] = report_env
        if not self._is_ok(report_env):
            self._warnings.append("关键状态 REPORTING 失败，流程终止（state=FAILED）")
            return C.STATE_FAILED

        # --- 7. VALIDATING + 打回（AC-10） ----------------------------
        self._validate_with_redo(clauses, contract_type, text_for_downstream, standard_clauses, filename)
        return C.STATE_DONE

    # ------------------------------------------------------------------
    # 并行组
    # ------------------------------------------------------------------
    def _run_group(
        self, tasks: Sequence[Tuple[str, str, Dict[str, Any]]], batch: str
    ) -> None:
        if not self.config.parallel or len(tasks) <= 1:
            for state, agent, payload in tasks:
                self._envelopes[agent] = self._call(state, agent, payload)
            return

        workers = max(1, int(getattr(self.config, "max_workers", 4) or 1))
        # 并行组必须真并行：worker 数不小于任务数，否则排队的任务无法与前面的重叠
        workers = max(workers, len(tasks))
        barrier = threading.Barrier(len(tasks))
        # seq 在**主线程按提交顺序预分配**：若放到 worker 线程里分配，四个并行任务
        # 谁先拿到序号取决于线程被唤醒的顺序，trace 顺序会随运行浮动（破坏 AC-34 可复现性）。
        seqs = [self._next_seq() for _ in tasks]

        def work(
            state: str, agent: str, payload: Dict[str, Any], seq: int
        ) -> Dict[str, Any]:
            # started_at 记在**到达起跑线之前**：四个 worker 线程全部进入本函数并记录
            # 开始时间后，Barrier 才放行，因此任一任务的结束时间必然晚于全部开始时间
            # —— 时间区间真实重叠由同步原语保证，而不是靠"碰巧没被调度打断"。
            started = time.time()
            try:
                barrier.wait(timeout=10.0)
            except Exception:  # 极端情况下不因同步原语阻塞整个流程
                pass
            return self._call(
                state,
                agent,
                payload,
                parallel_batch=batch,
                started_at=started,
                seq=seq,
            )

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(work, s, a, p, seq)
                for (s, a, p), seq in zip(tasks, seqs)
            ]
            for (_, agent, _), future in zip(tasks, futures):
                try:
                    self._envelopes[agent] = future.result()
                except Exception as exc:  # _call 已兜底，此处为最后一道防线
                    env = empty_envelope(agent, self.config.version_for(agent))
                    env["errors"] = [f"{type(exc).__name__}: {exc}"]
                    self._envelopes[agent] = env

    # ------------------------------------------------------------------
    # 单次 Agent 调用
    # ------------------------------------------------------------------
    def _call(
        self,
        state: str,
        agent_name: str,
        payload: Dict[str, Any],
        parallel_batch: Optional[str] = None,
        started_at: Optional[float] = None,
        seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        seq = self._next_seq() if seq is None else int(seq)
        started = time.time() if started_at is None else float(started_at)
        envelope: Any = None
        error: Optional[str] = None
        try:
            from .agents import build_agent

            agent = build_agent(agent_name, self.client, self.config)
            envelope = agent.run(dict(payload))
            if not isinstance(envelope, dict):
                raise TypeError(f"Agent.run 返回 {type(envelope).__name__}，应为 dict")
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            envelope = empty_envelope(agent_name, self.config.version_for(agent_name))
            envelope["errors"] = [error]
        ended = time.time()

        status = envelope.get("status")
        if not isinstance(status, str):
            status = C.STATUS_FAILED
        meta = envelope.get("meta") if isinstance(envelope.get("meta"), dict) else {}
        try:
            attempts = int(meta.get("attempts", 1))
        except (TypeError, ValueError):
            attempts = 1
        attempts = max(1, attempts)

        degraded = bool(meta.get("degraded"))
        if status != C.STATUS_OK:
            if state in C.CRITICAL_STATES:
                degraded = False  # 关键状态直接 FAILED，不走降级路径
                if error is None:
                    error = self._first_error(envelope) or f"status={status}"
            else:
                degraded = True
                if error is None:
                    error = self._first_error(envelope) or f"status={status}"
                self._warnings.append(f"{state}/{agent_name} 失败（{error}），已降级继续")

        item = {
            "seq": seq,
            "state": state,
            "agent": agent_name,
            "status": status,
            "started_at": started,
            "ended_at": ended,
            "duration": round(ended - started, 6),
            "attempts": attempts,
            "retries": max(0, attempts - 1),
            "error": error,
            "degraded": degraded,
            "parallel_batch": parallel_batch,
        }
        with self._lock:
            self._trace[seq] = item
        return envelope

    # ------------------------------------------------------------------
    # 类型对齐补偿（契约 §3.4）
    # ------------------------------------------------------------------
    def _compensate_risk(
        self, clauses: List[Any], contract_type: Optional[str], contract_text: str
    ) -> None:
        primary = self._envelopes.get(C.AGENT_RISK)
        primary_risks = self._list_out(primary, "risks")
        needs = (contract_type in _TYPE_ALIGNMENT_TYPES) or (not primary_risks)
        if not needs:
            return

        secondary = self._call(
            C.STATE_RISK,
            C.AGENT_RISK,
            {
                "clauses": clauses,
                "contract_type": contract_type,
                "contract_text": contract_text,
            },
            parallel_batch=None,
        )
        secondary_risks = self._list_out(secondary, "risks")
        merged = self._merge_risks(primary_risks, secondary_risks)
        self._envelopes[C.AGENT_RISK] = self._merged_risk_envelope(
            primary, secondary, merged, contract_type
        )
        self._warnings.append(
            f"RISK 类型对齐补偿调用已完成（contract_type={contract_type}，"
            f"补偿前 {len(primary_risks)} 条，合并后 {len(merged)} 条）"
        )

    @staticmethod
    def _merge_risks(primary: List[Any], secondary: List[Any]) -> List[Dict[str, Any]]:
        """按 (clause_id, risk_type) 去重合并；冲突时以补偿调用（secondary）为准。"""
        merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for item in list(primary) + list(secondary):
            if not isinstance(item, dict):
                continue
            key = (str(item.get("clause_id")), str(item.get("risk_type")))
            merged[key] = item  # 后写入者覆盖：secondary 更可信（拿到了真实 contract_type）
        return list(merged.values())

    def _merged_risk_envelope(
        self,
        primary: Any,
        secondary: Any,
        merged: List[Dict[str, Any]],
        contract_type: Optional[str],
    ) -> Dict[str, Any]:
        base: Dict[str, Any] = {}
        for candidate in (secondary, primary):
            if isinstance(candidate, dict) and candidate:
                base = dict(candidate)
                break
        if not base:
            base = empty_envelope(C.AGENT_RISK, self.config.version_for(C.AGENT_RISK))

        counts = {"high": 0, "medium": 0, "low": 0}
        for risk in merged:
            if risk.get("level") == "高":
                counts["high"] += 1
            elif risk.get("level") == "中":
                counts["medium"] += 1
            elif risk.get("level") == "低":
                counts["low"] += 1

        succeeded = self._is_ok(secondary) or self._is_ok(primary)
        warnings = []
        for candidate in (primary, secondary):
            if isinstance(candidate, dict):
                warnings.extend(str(w) for w in candidate.get("warnings") or [])
        warnings.append(
            f"并行阶段 contract_type=None，已按分类结果 {contract_type} 补偿调用并合并去重"
        )
        base["agent_name"] = C.AGENT_RISK
        base["status"] = C.STATUS_OK if (succeeded or merged) else C.STATUS_FAILED
        base["confidence"] = max(
            [
                float(c.get("confidence") or 0.0)
                for c in (primary, secondary)
                if isinstance(c, dict) and isinstance(c.get("confidence"), (int, float))
            ]
            or [0.0]
        )
        base["output"] = {"risks": merged, "risk_summary": counts}
        base["errors"] = []
        base["warnings"] = warnings
        base.setdefault("prompt_version", self.config.version_for(C.AGENT_RISK))
        return base

    # ------------------------------------------------------------------
    # 校验 + 打回
    # ------------------------------------------------------------------
    def _validate_with_redo(
        self,
        clauses: List[Any],
        contract_type: Optional[str],
        contract_text: str,
        standard_clauses: List[dict],
        filename: str,
    ) -> None:
        self._last_issues = []
        max_redo = max(0, int(getattr(self.config, "redo_max_retries", 2) or 0))

        while True:
            payload = self._validator_payload(
                clauses, contract_type, contract_text, standard_clauses, filename
            )
            validator_env = self._call(
                C.STATE_VALIDATING, C.AGENT_VALIDATOR, payload
            )
            self._envelopes[C.AGENT_VALIDATOR] = validator_env
            issues = self._collect_issues(validator_env, payload)
            self._last_issues = issues
            high = [i for i in issues if i.get("severity") == quality.SEV_HIGH]
            if not high:
                break
            if self._redo_count >= max_redo:
                self._warnings.append(
                    f"质量校验打回已达上限 {max_redo} 次，仍有 {len(high)} 项高严重度问题未解决"
                    "（state=DONE，未通过项见 run_summary.json / 09_validate.json）"
                )
                break
            targets = self._redo_targets(high)
            if not targets:
                self._warnings.append(
                    f"质量校验发现 {len(high)} 项高严重度问题，但 issue['agent'] 无法映射到流程 Agent，已跳过打回"
                )
                break
            self._redo_count += 1
            self._warnings.append(
                f"第 {self._redo_count} 次打回：{'、'.join(targets)}（原因："
                + "；".join(str(i.get("issue", ""))[:60] for i in high[:3])
                + "）"
            )
            for agent_name in targets:
                state = self._agent_state(agent_name)
                new_env = self._call(
                    state,
                    agent_name,
                    self._payload_for(
                        agent_name, clauses, contract_type, contract_text, standard_clauses, filename
                    ),
                )
                if self._is_ok(new_env) or state not in C.CRITICAL_STATES:
                    self._envelopes[agent_name] = new_env
                else:
                    self._warnings.append(
                        f"打回重跑 {agent_name} 再次失败，保留上一版成功输出"
                    )

    def _validator_payload(
        self,
        clauses: List[Any],
        contract_type: Optional[str],
        contract_text: str,
        standard_clauses: List[dict],
        filename: str,
    ) -> Dict[str, Any]:
        return {
            "agent_outputs": {
                name: env
                for name, env in self._envelopes.items()
                if name != C.AGENT_VALIDATOR
            },
            "clauses": clauses,
            "contract_text": contract_text,
            "contract_type": contract_type,
            "standard_clauses": standard_clauses,
            "filename": filename,
        }

    def _collect_issues(
        self, validator_env: Any, payload: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """合并确定性检查结论与 ValidatorAgent 结论（去重）。

        契约要求打回以 validator 输出为准；而 ValidatorAgent 的 output.issues 本身就是
        `quality.run_checks` 的机读投影（见 agents/validator.py 的职责分工）。这里以
        确定性结论为主、validator 结论补充（按 (agent, issue) 去重），既满足契约的
        打回入口，又不会因校验器漏判而把缺陷输出直接交付。
        """
        try:
            issues: List[Dict[str, Any]] = [
                item for item in quality.run_checks(payload) if isinstance(item, dict)
            ]
        except Exception as exc:
            issues = []
            self._warnings.append(f"确定性质量检查执行失败：{type(exc).__name__}: {exc}")
        seen = {(str(i.get("agent")), str(i.get("issue"))[:40]) for i in issues}

        # ValidatorAgent 即使 client 调用失败，也会用确定性结果校正 output，
        # 因此这里不要求 status=成功，只要求 output.issues 是数组。
        declared = self._out(validator_env).get("issues")
        if isinstance(declared, list):
            for item in declared:
                if not isinstance(item, dict):
                    continue
                key = (str(item.get("agent")), str(item.get("issue"))[:40])
                if key in seen:
                    continue
                seen.add(key)
                issues.append(item)
        return issues

    def _redo_targets(self, high_issues: Sequence[Dict[str, Any]]) -> List[str]:
        """按 issue['agent'] 收集重跑 Agent：去重、保持流程顺序、剔除校验器自身。"""
        ordered: List[Tuple[int, str]] = []
        seen = set()
        for issue in high_issues:
            resolved = self._resolve_agent(issue.get("agent"))
            if resolved is None:
                continue
            if resolved == C.AGENT_VALIDATOR:
                continue
            state = self._agent_state(resolved)
            if state is None:
                continue
            try:
                index = C.STANDARD_FLOW.index(state)
            except ValueError:
                index = len(C.STANDARD_FLOW)
            if resolved in seen:
                continue
            seen.add(resolved)
            ordered.append((index, resolved))
        ordered.sort(key=lambda pair: pair[0])
        return [name for _, name in ordered]

    def _resolve_agent(self, name: Any) -> Optional[str]:
        """把 issue['agent'] 解析为规范 Agent 名（容忍 v1.0 提示词中的简称）。"""
        if not isinstance(name, str) or not name.strip():
            return None
        text = name.strip()
        known = [a for a in C.STATE_TO_AGENT.values()]
        if text in known:
            return text
        candidates = [a for a in known if text in a or a in text]
        if len(candidates) == 1:
            return candidates[0]
        stripped = text.replace("Agent", "").replace("agent", "").strip()
        candidates = [a for a in known if stripped and stripped in a]
        if len(candidates) == 1:
            return candidates[0]
        return None

    @staticmethod
    def _agent_state(agent_name: str) -> Optional[str]:
        for state, agent in C.STATE_TO_AGENT.items():
            if agent == agent_name:
                return state
        return None

    # ------------------------------------------------------------------
    # 打回重跑用的 payload 构造
    # ------------------------------------------------------------------
    def _payload_for(
        self,
        agent_name: str,
        clauses: List[Any],
        contract_type: Optional[str],
        contract_text: str,
        standard_clauses: List[dict],
        filename: str,
    ) -> Dict[str, Any]:
        if agent_name == C.AGENT_PARSER:
            return {"contract_text": contract_text, "paragraphs": list(self._paragraphs)}
        if agent_name == C.AGENT_OCR:
            return {"ocr_text": contract_text}
        if agent_name == C.AGENT_CLASSIFIER:
            return {"contract_text": contract_text, "clauses": clauses}
        if agent_name == C.AGENT_EXTRACTOR:
            return {"contract_text": contract_text, "clauses": clauses}
        if agent_name == C.AGENT_RISK:
            return {
                "clauses": clauses,
                "contract_type": contract_type,
                "contract_text": contract_text,
            }
        if agent_name == C.AGENT_COMPARATOR:
            return {"clauses": clauses, "standard_clauses": standard_clauses}
        if agent_name == C.AGENT_COMPLIANCE:
            return {
                "risks": self._list_out(self._envelopes.get(C.AGENT_RISK), "risks"),
                "comparisons": self._list_out(
                    self._envelopes.get(C.AGENT_COMPARATOR), "comparisons"
                ),
                "clauses": clauses,
                "suggestions": self._suggestions(),
                "seal_check": dict(self._seal_check),
            }
        if agent_name == C.AGENT_REPORTER:
            return self._report_payload(filename, clauses, contract_type, contract_text)
        return {}

    def _report_payload(
        self,
        filename: str,
        clauses: List[Any],
        contract_type: Optional[str],
        contract_text: str,
    ) -> Dict[str, Any]:
        return {
            "contract_info": {
                "filename": filename,
                "audit_time": self._audit_time(),
                "mode": self.config.mode_label(),
                "prompt_versions": self._prompt_versions(),
            },
            "contract_type": contract_type,
            "elements": self._out(self._envelopes.get(C.AGENT_EXTRACTOR)),
            "risks": self._list_out(self._envelopes.get(C.AGENT_RISK), "risks"),
            "comparisons": self._list_out(
                self._envelopes.get(C.AGENT_COMPARATOR), "comparisons"
            ),
            "compliance": self._out(self._envelopes.get(C.AGENT_COMPLIANCE)),
            "clauses": clauses,
            # 契约 §10.7 新增键：跨条款冲突章节与缺章缺签判据
            "cross_clause": dict(self._cross_clause),
            "seal_check": dict(self._seal_check),
        }

    def _suggestions(self) -> List[Dict[str, Any]]:
        """契约 §4.1：risks[].suggestion → source="risk"；comparisons[].suggestion（非 null）→ source="standard"。"""
        suggestions: List[Dict[str, Any]] = []
        for risk in self._list_out(self._envelopes.get(C.AGENT_RISK), "risks"):
            if isinstance(risk, dict) and risk.get("suggestion"):
                suggestions.append(
                    {
                        "clause_id": risk.get("clause_id"),
                        "suggestion": risk.get("suggestion"),
                        "source": "risk",
                    }
                )
        for item in self._list_out(self._envelopes.get(C.AGENT_COMPARATOR), "comparisons"):
            if isinstance(item, dict) and item.get("suggestion"):
                suggestions.append(
                    {
                        "clause_id": item.get("standard_clause_id")
                        or item.get("contract_clause_id"),
                        "suggestion": item.get("suggestion"),
                        "source": "standard",
                    }
                )
        return suggestions

    # ------------------------------------------------------------------
    # 小工具
    # ------------------------------------------------------------------
    def _reset(self) -> None:
        self._seq = 0
        self._trace = {}
        self._warnings = []
        self._envelopes = {}
        self._redo_count = 0
        self._last_issues: List[Dict[str, Any]] = []
        self._prompt_version_cache = None
        self._paragraphs: List[Dict[str, Any]] = []
        self._seal_check: Dict[str, Any] = {}
        self._cross_clause: Dict[str, Any] = {}
        self._needs_ocr: bool = False

    # ------------------------------------------------------------------
    # 契约 §10.7 派生上下文
    # ------------------------------------------------------------------
    def _derive_seal_check(self, contract_text: str) -> Dict[str, Any]:
        """由 OCR 的 seals/signatures 派生"缺章缺签"提示（契约 §10.7）。

        OCR 未启用/失败时退化为原文关键词粗判，并在 `source` 中如实标注来源，
        不把"没跑 OCR"伪装成"检测到缺章"。
        """
        seals: List[Any] = []
        signatures: List[Any] = []
        source = "contract_text"
        ocr_env = self._envelopes.get(C.AGENT_OCR)
        if self._is_ok(ocr_env):
            output = self._out(ocr_env)
            seals = self._as_list(output.get("seals"))
            signatures = self._as_list(output.get("signatures"))
            source = "ocr"
        else:
            if any(k in contract_text for k in ("印章", "盖章", "（章）", "(章)", "公章")):
                seals = [{"type": "印章", "position": None, "content": None}]
            if any(k in contract_text for k in ("签名", "签字", "签署")):
                signatures = [{"type": "签名", "position": None, "content": None}]

        markers = ("印章", "盖章", "签名", "签字", "公章", "（章）", "(章)")
        has_area = any(k in contract_text for k in markers)
        seals_missing = not seals
        signatures_missing = not signatures
        if not has_area and source == "contract_text":
            detail = "原文未出现印章/签名区域标识，缺章缺签判据不适用（需人工确认是否扫描件）"
        else:
            parts = []
            if seals_missing:
                parts.append("未检出印章")
            if signatures_missing:
                parts.append("未检出签名")
            detail = "；".join(parts) if parts else "印章与签名均已检出"
        return {
            "seals": seals,
            "signatures": signatures,
            "seals_missing": seals_missing,
            "signatures_missing": signatures_missing,
            "has_signature_area": has_area,
            "source": source,
            "detail": detail,
        }

    def _compute_cross_clause(self, clauses: List[Any]) -> Dict[str, Any]:
        """跨条款冲突分析（契约 §10.5）。模块未就绪时优雅跳过，不阻塞主流程。"""
        try:
            from .cross_clause import analyze  # type: ignore
        except Exception as exc:
            self._warnings.append(
                f"跨条款冲突分析模块未就绪（contract_review.cross_clause：{type(exc).__name__}），"
                "报告中跳过该章节"
            )
            return {}
        try:
            result = analyze(
                list(clauses),
                self._list_out(self._envelopes.get(C.AGENT_RISK), "risks"),
                self._list_out(self._envelopes.get(C.AGENT_COMPARATOR), "comparisons"),
            )
        except Exception as exc:
            self._warnings.append(
                f"跨条款冲突分析执行失败：{type(exc).__name__}: {exc}（报告中跳过该章节）"
            )
            return {}
        return result if isinstance(result, dict) else {}

    def _next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def _trace_list(self) -> List[dict]:
        return [self._trace[key] for key in sorted(self._trace)]

    @staticmethod
    def _out(envelope: Any) -> Dict[str, Any]:
        if isinstance(envelope, dict):
            output = envelope.get("output")
            if isinstance(output, dict):
                return output
        return {}

    def _list_out(self, envelope: Any, key: str) -> List[Any]:
        value = self._out(envelope).get(key)
        return list(value) if isinstance(value, list) else []

    @staticmethod
    def _as_list(value: Any) -> List[Any]:
        return list(value) if isinstance(value, list) else []

    @staticmethod
    def _is_ok(envelope: Any) -> bool:
        return isinstance(envelope, dict) and envelope.get("status") == C.STATUS_OK

    @staticmethod
    def _first_error(envelope: Any) -> Optional[str]:
        if isinstance(envelope, dict):
            errors = envelope.get("errors")
            if isinstance(errors, list) and errors:
                return str(errors[0])
        return None

    def _contract_type(self) -> Optional[str]:
        value = self._out(self._envelopes.get(C.AGENT_CLASSIFIER)).get("contract_type")
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    def _audit_time(self) -> str:
        """审核时间由**调用方注入**（契约 §4.1：离线引擎不取系统时间）。

        CLI 会把时间写入 `config.audit_time`；未注入时离线模式回落到契约 §3.2
        规定的固定字符串"未提供"，以保证"固定输入 → 固定输出"（AC-34）。
        """
        injected = getattr(self.config, "audit_time", None)
        if isinstance(injected, str) and injected.strip():
            return injected.strip()
        if self.config.is_offline():
            return "未提供"
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def _prompt_versions(self) -> Dict[str, str]:
        if self._prompt_version_cache is not None:
            return dict(self._prompt_version_cache)
        resolved: Dict[str, str] = {}
        try:
            from .prompts import get_prompt
        except Exception:
            self._prompt_version_cache = resolved
            return resolved
        for agent in C.ALL_AGENTS:
            try:
                spec, _warning = get_prompt(agent, self.config.version_for(agent))
                resolved[agent] = spec.version
            except Exception:
                continue
        self._prompt_version_cache = resolved
        return dict(resolved)

    def _ocr_needed(self, contract_text: str, filename: str) -> bool:
        """`enable_ocr` 三态判定。

        - `always` / `never`：显式开关；
        - `auto`：满足其一即触发 ——
          (a) 调用方声明 `needs_ocr=True`（来自 `loaders.LoadDocument`：图片 / 无文本层 PDF）；
          (b) 文本含已知 OCR 错误标记（**只读导入** `offline_engine._OCR_FIXES` 的键，
              不复制一份标记表，避免两处漂移）。
        """
        mode = str(getattr(self.config, "enable_ocr", "auto") or "auto").lower()
        if mode == "always":
            return True
        if mode == "never":
            return False
        if getattr(self, "_needs_ocr", False):
            return True
        markers = self._ocr_error_markers()
        if not markers:
            return False
        return any(marker in contract_text for marker in markers)

    def _ocr_error_markers(self) -> List[str]:
        """已知 OCR 错误词表（键）。只读复用离线引擎的修复表，失败时退化为空表。"""
        try:
            from .offline_engine import _OCR_FIXES  # type: ignore
        except Exception as exc:
            self._warnings.append(
                f"OCR 错误标记表不可用（contract_review.offline_engine：{type(exc).__name__}），"
                "enable_ocr=auto 仅按 needs_ocr 触发"
            )
            return []
        if isinstance(_OCR_FIXES, dict):
            return [key for key in _OCR_FIXES if isinstance(key, str) and key]
        return []

    def _load_standard_clauses(self) -> List[dict]:
        path = Path(__file__).resolve().parent.parent / "data" / "standard_clauses.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._warnings.append(f"标准条款模板缺失：{path}（比对将退化为无模板模式）")
            return []
        except Exception as exc:
            self._warnings.append(f"标准条款模板读取失败：{type(exc).__name__}: {exc}")
            return []
        if isinstance(raw, list):
            return [item for item in raw if isinstance(item, dict)]
        if isinstance(raw, dict):
            items = raw.get("standard_clauses")
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]
        self._warnings.append("标准条款模板结构异常（应为数组），已按空模板处理")
        return []

    # ------------------------------------------------------------------
    # 落盘
    # ------------------------------------------------------------------
    def _write_outputs(self, out_dir: str, result: RunResult) -> str:
        directory = Path(out_dir)
        directory.mkdir(parents=True, exist_ok=True)

        for state, filename in _STATE_FILES:
            agent = C.STATE_TO_AGENT[state]
            envelope = self._envelopes.get(agent)
            if envelope is None:
                continue  # 该状态未执行（如未启用 OCR / 合规）
            self._dump(directory / filename, envelope)

        reporter_out = self._out(self._envelopes.get(C.AGENT_REPORTER))
        markdown = reporter_out.get("report_markdown")
        html = reporter_out.get("report_html")
        # 报告正文原样落盘：HTML 内含内嵌 SVG 图表（§10.8），不得做任何转义
        if isinstance(markdown, str) and markdown.strip():
            (directory / "report.md").write_text(markdown, encoding="utf-8")
        if isinstance(html, str) and html.strip():
            (directory / "report.html").write_text(html, encoding="utf-8")

        if self._cross_clause:
            self._dump(directory / "cross_clause.json", self._cross_clause)

        self._dump(directory / "trace.json", result.trace)
        summary = result.to_dict()
        summary["prompt_versions"] = self._prompt_versions()
        summary["config"] = self.config.to_dict()
        summary["audit_time"] = self._audit_time()
        summary["seal_check"] = dict(self._seal_check)
        summary["cross_clause_summary"] = (
            self._cross_clause.get("summary") if isinstance(self._cross_clause, dict) else {}
        )
        summary["paragraph_count"] = len(self._paragraphs)
        # RunResult.out_dir 是在 _write_outputs 返回后才由调用方赋值的，此处若沿用
        # result.to_dict() 会恒为 null（独立评审第二轮发现：run_summary.json 的 out_dir
        # 与 stdout 打印的真实路径矛盾，机器可读记录定位不到产物）。
        summary["out_dir"] = str(directory)
        self._dump(directory / "run_summary.json", summary)
        return str(directory)

    @staticmethod
    def _dump(path: Path, payload: Any) -> None:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )


__all__ = ["Orchestrator", "RunResult"]
