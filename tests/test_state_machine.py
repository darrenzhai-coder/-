"""tests/test_state_machine.py —— AC-9 顺序、AC-10 打回、AC-11 并行重叠、AC-12 超时降级/关键状态失败。

对应 docs/接口契约.md §3.4 / §7。
故障注入：FaultInjectingClient 包装真实离线客户端（build_client(config)），
按 agent_name 触发 LLMTimeout / 坏 JSON / 篡改输出，注入给 Orchestrator(config, client=...)。
依赖未就绪时显式 skip。
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from contract_review import constants as C
from contract_review.config import Config
from contract_review.llm import BaseClient, LLMResult, LLMTimeout, build_client

try:  # engine-dev 交付
    from contract_review.agents import build_agent  # noqa: F401

    HAS_AGENTS = True
except ImportError:
    HAS_AGENTS = False

try:  # engine-dev 交付
    from contract_review.offline_engine import OfflineEngine  # noqa: F401

    HAS_ENGINE = True
except ImportError:
    HAS_ENGINE = False

try:  # flow-dev 交付
    from contract_review.orchestrator import Orchestrator, RunResult  # noqa: F401

    HAS_ORCHESTRATOR = True
except ImportError:
    HAS_ORCHESTRATOR = False

HAS_PIPELINE = HAS_AGENTS and HAS_ENGINE and HAS_ORCHESTRATOR

SKIP_REASON = (
    "依赖未就绪（需 contract_review.agents + offline_engine + orchestrator，"
    f"agents={HAS_AGENTS}, offline_engine={HAS_ENGINE}, orchestrator={HAS_ORCHESTRATOR}）"
)

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "data" / "samples" / "sample_purchase_server.txt"

INLINE_CONTRACT = """采购合同

甲方：杭州示例科技有限公司
乙方：宁波样板服务器有限公司

第1条 标的：甲方向乙方采购机架式服务器 10 台，型号规格以附件一为准。
第2条 合同金额：本合同总金额为人民币壹佰万元整（￥1,000,000.00）。
第3条 履行期限：乙方应于 2026 年 6 月 30 日前完成交付与安装调试。
第4条 付款条件：合同签订后甲方向乙方支付 100% 款项，乙方验收后开票。
第5条 违约责任：乙方逾期交付的，应承担无限赔偿责任，赔偿甲方全部损失。
第6条 争议解决：因本合同引起的争议，提交甲方所在地人民法院诉讼解决。
第7条 不可抗力：因不可抗力导致不能履行的，双方互不承担责任。
"""

# 明显不可解析为 JSON 的文本（无闭合花括号，json_utils 的最小修复也无法挽救）
BAD_JSON_TEXT = "注入的坏 JSON：{ 未闭合"


class FaultInjectingClient(BaseClient):
    """按 agent_name 注入故障的客户端包装器。

    - timeout_agents：该 Agent 的每次调用都抛 LLMTimeout（验证重试后降级/失败）
    - fail_first_n：该 Agent 前 n 次调用返回坏 JSON（验证打回重跑后恢复）
    - tamper：callable(agent_name, text) -> text，篡改输出（验证打回后仍不通过）
    """

    backend = "fault-injecting"

    def __init__(self, inner, *, timeout_agents=(), fail_first_n=None, tamper=None):
        self.inner = inner
        self.timeout_agents = set(timeout_agents)
        self.fail_first_n = dict(fail_first_n or {})
        self.tamper = tamper
        self.calls = {}

    def generate(
        self,
        system_prompt,
        user_prompt,
        *,
        agent_name,
        prompt_version,
        context=None,
        temperature=0.2,
        max_tokens=3000,
        json_mode=True,
        timeout=60.0,
    ):
        count = self.calls.get(agent_name, 0) + 1
        self.calls[agent_name] = count

        if agent_name in self.timeout_agents:
            raise LLMTimeout(f"注入超时：{agent_name}（第 {count} 次）")

        limit = self.fail_first_n.get(agent_name, 0)
        if count <= limit:
            return LLMResult(
                text=BAD_JSON_TEXT, attempts=1, duration=0.0, backend=self.backend
            )

        result = self.inner.generate(
            system_prompt,
            user_prompt,
            agent_name=agent_name,
            prompt_version=prompt_version,
            context=context,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            timeout=timeout,
        )
        text = result.text
        if self.tamper is not None:
            text = self.tamper(agent_name, text)
        return LLMResult(
            text=text,
            attempts=result.attempts,
            duration=result.duration,
            backend=self.backend,
            warnings=list(result.warnings),
        )


def tamper_compliance(agent_name, text):
    """在合规输出里塞一条引用不存在条款的合规问题（CHK-HALLUC 必判高）。"""
    if agent_name != C.AGENT_COMPLIANCE:
        return text
    try:
        parsed = json.loads(text)
    except ValueError:
        return text
    if not isinstance(parsed, dict):
        return text
    output = parsed.get("output")
    if not isinstance(output, dict):
        return text
    issues = output.setdefault("compliance_issues", [])
    if not isinstance(issues, list):
        return text
    issues.append(
        {
            "clause_id": "第999条",
            "issue": "注入的编造合规问题",
            "legal_basis": "《民法典》第584条",
            "suggestion": "删除该条",
        }
    )
    return json.dumps(parsed, ensure_ascii=False)


def contract_text():
    if SAMPLE.exists():
        try:
            text = SAMPLE.read_text(encoding="utf-8")
            if text.strip():
                return text
        except OSError:
            pass
    return INLINE_CONTRACT


def stage_of(state):
    """裁决 D-9 阶段序号：OCR=0、PARSING=1、并行组=2、COMPLIANCE=3、REPORTING=4、VALIDATING=5。"""
    if state == C.STATE_OCR:
        return 0
    if state == C.STATE_PARSING:
        return 1
    if state in C.PARALLEL_GROUP:
        return 2
    if state == C.STATE_COMPLIANCE:
        return 3
    if state == C.STATE_REPORTING:
        return 4
    if state == C.STATE_VALIDATING:
        return 5
    return None


def order_violations(trace):
    """按裁决 D-9 校验 trace 顺序（OCR 触发：OCR→PARSING→…；未触发：首步 PARSING）。"""
    states = [item["state"] for item in trace]
    problems = []
    if C.STATE_PARSING not in states:
        return [f"trace 缺少 PARSING：{states}"]
    parse_index = states.index(C.STATE_PARSING)
    if C.STATE_OCR in states:
        if states.index(C.STATE_OCR) > parse_index:
            problems.append("OCR 触发时 OCR 必须出现在 PARSING 之前（裁决 D-9）")
    elif parse_index != 0:
        problems.append(f"未触发 OCR 时首步必须是 PARSING，实际 {states[0]}")
    if C.STATE_VALIDATING in states:
        end = states.index(C.STATE_VALIDATING) + 1
        stages = [stage_of(state) for state in states[parse_index:end]]
        if any(stage is None for stage in stages):
            problems.append(f"PARSING 之后出现未知状态：{states[parse_index:end]}")
        elif stages != sorted(stages):
            problems.append(f"PARSING 之后阶段顺序错误：{stages}")
    return problems


@unittest.skipUnless(HAS_PIPELINE, SKIP_REASON)
class PipelineTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = contract_text()

    def make_config(self, **overrides):
        config = Config(
            offline=True,
            enable_ocr="never",
            enable_compliance=True,
            parallel=True,
            max_workers=4,
        )
        for key, value in overrides.items():
            setattr(config, key, value)
        return config

    def run_pipeline(self, client=None, **config_overrides):
        config = self.make_config(**config_overrides)
        orchestrator = Orchestrator(config, client=client)
        return orchestrator.run(
            self.text,
            filename="state_machine_sample.txt",
            standard_clauses=[],
        )

    def fault_client(self, **kwargs):
        config = self.make_config()
        return FaultInjectingClient(build_client(config), **kwargs)


class StateOrderTests(PipelineTestBase):
    """AC-9：状态机顺序。"""

    def test_run_reaches_done(self):
        result = self.run_pipeline()
        self.assertEqual(result.state, C.STATE_DONE, msg=result.warnings)
        self.assertTrue(result.envelopes)

    def test_trace_order_follows_standard_flow(self):
        result = self.run_pipeline()
        trace = result.trace
        self.assertTrue(trace)
        self.assertEqual(trace[0]["state"], C.STATE_PARSING)
        self.assertEqual(order_violations(trace), [], msg=f"状态顺序违反裁决 D-9：{trace}")

    def test_all_standard_states_executed(self):
        result = self.run_pipeline()
        states = [item["state"] for item in result.trace]
        expected = {C.STATE_PARSING, C.STATE_COMPLIANCE, C.STATE_REPORTING, C.STATE_VALIDATING}
        expected.update(C.PARALLEL_GROUP)
        for state in expected:
            with self.subTest(state=state):
                self.assertIn(state, states)

    def test_ocr_skipped_when_disabled(self):
        result = self.run_pipeline(enable_ocr="never")
        self.assertNotIn(C.STATE_OCR, [item["state"] for item in result.trace])

    def test_ocr_runs_before_parallel_group_when_forced(self):
        result = self.run_pipeline(enable_ocr="always")
        trace = result.trace
        ocr_indexes = [i for i, item in enumerate(trace) if item["state"] == C.STATE_OCR]
        self.assertTrue(ocr_indexes, "enable_ocr=always 时未执行 OCR 状态")
        parallel_indexes = [
            i for i, item in enumerate(trace) if item["state"] in C.PARALLEL_GROUP
        ]
        self.assertLess(min(ocr_indexes), min(parallel_indexes))

    def test_ocr_precedes_parsing_when_triggered(self):
        """裁决 D-9：OCR 触发时状态顺序为 OCR → PARSING → …。"""
        result = self.run_pipeline(enable_ocr="always")
        states = [item["state"] for item in result.trace]
        self.assertIn(C.STATE_OCR, states)
        self.assertIn(C.STATE_PARSING, states)
        self.assertLess(states.index(C.STATE_OCR), states.index(C.STATE_PARSING))
        self.assertEqual(states.index(C.STATE_OCR), 0)
        self.assertEqual(order_violations(result.trace), [])

    def test_trace_item_keys(self):
        result = self.run_pipeline()
        for item in result.trace:
            with self.subTest(seq=item.get("seq")):
                for key in (
                    "seq",
                    "state",
                    "agent",
                    "status",
                    "started_at",
                    "ended_at",
                    "duration",
                    "attempts",
                    "retries",
                    "error",
                    "degraded",
                    "parallel_batch",
                ):
                    self.assertIn(key, item)
                self.assertLessEqual(item["started_at"], item["ended_at"])

    def test_trace_seq_is_unique_and_ordered(self):
        result = self.run_pipeline()
        seqs = [item["seq"] for item in result.trace]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(seqs), len(set(seqs)))

    def test_state_to_agent_mapping_is_respected(self):
        result = self.run_pipeline()
        for item in result.trace:
            expected = C.STATE_TO_AGENT.get(item["state"])
            if expected is not None:
                with self.subTest(state=item["state"]):
                    self.assertEqual(item["agent"], expected)


class ParallelOverlapTests(PipelineTestBase):
    """AC-11：并行组同一批次且时间区间真实重叠。"""

    def test_parallel_group_shares_batch_and_overlaps(self):
        result = self.run_pipeline()
        batch_items = [item for item in result.trace if item["parallel_batch"] is not None]
        self.assertEqual(
            {item["state"] for item in batch_items},
            set(C.PARALLEL_GROUP),
            msg=f"并行批次状态不匹配：{[i['state'] for i in batch_items]}",
        )
        self.assertEqual(len(batch_items), len(C.PARALLEL_GROUP))
        self.assertEqual(
            len({item["parallel_batch"] for item in batch_items}),
            1,
            msg="并行组四项的 parallel_batch 必须相同",
        )
        latest_start = max(item["started_at"] for item in batch_items)
        earliest_end = min(item["ended_at"] for item in batch_items)
        self.assertGreater(
            earliest_end,
            latest_start,
            msg=f"并行组时间区间未真实重叠（最晚开始 {latest_start}，最早结束 {earliest_end}）",
        )

    def test_serial_mode_has_no_parallel_batch(self):
        result = self.run_pipeline(parallel=False)
        self.assertTrue(all(item["parallel_batch"] is None for item in result.trace))

    def test_compensation_risk_call_is_not_in_parallel_batch(self):
        result = self.run_pipeline()
        risk_items = [item for item in result.trace if item["state"] == C.STATE_RISK]
        self.assertTrue(risk_items)
        if len(risk_items) > 1:
            self.assertTrue(
                any(item["parallel_batch"] is None for item in risk_items),
                "类型对齐补偿调用应记为 parallel_batch=None",
            )
        else:
            self.assertEqual(len(risk_items), 1)
            self.assertIsNotNone(risk_items[0]["parallel_batch"])


class RedoTests(PipelineTestBase):
    """AC-10：注入失败输出 → 打回重跑。"""

    def test_transient_failure_is_retried_and_recovers(self):
        client = self.fault_client(fail_first_n={C.AGENT_COMPLIANCE: 2})
        result = self.run_pipeline(client=client)
        self.assertEqual(result.state, C.STATE_DONE, msg=result.warnings)
        # AC-10 只要求"注入失败输出后发生打回重跑并恢复"；重跑次数由缺陷数量决定，
        # 故此处用 >=1（超限行为由 test_permanent_failure_exhausts_redo_and_finishes_done 覆盖）
        self.assertGreaterEqual(result.redo_count, 1, "注入失败输出后未发生打回重跑")
        self.assertGreaterEqual(client.calls.get(C.AGENT_COMPLIANCE, 0), 3)
        self.assertEqual(
            result.envelopes[C.AGENT_COMPLIANCE]["status"],
            C.STATUS_OK,
            "打回重跑后合规 Agent 仍未恢复成功",
        )
        validating = [item for item in result.trace if item["state"] == C.STATE_VALIDATING]
        self.assertGreaterEqual(len(validating), 2, "打回后必须再次执行 VALIDATING")

    def test_permanent_failure_exhausts_redo_and_finishes_done(self):
        client = self.fault_client(tamper=tamper_compliance)
        result = self.run_pipeline(client=client)
        self.assertEqual(result.state, C.STATE_DONE)
        self.assertEqual(result.redo_count, self.make_config().redo_max_retries)
        self.assertTrue(result.warnings, "打回超限必须在 warnings 中说明")
        compliance_output = result.envelopes[C.AGENT_COMPLIANCE]["output"]
        clause_ids = [item.get("clause_id") for item in compliance_output["compliance_issues"]]
        self.assertIn("第999条", clause_ids, "篡改输出未生效，用例失效")

    def test_redo_count_never_exceeds_limit(self):
        client = self.fault_client(tamper=tamper_compliance)
        result = self.run_pipeline(client=client)
        self.assertLessEqual(result.redo_count, self.make_config().redo_max_retries)


class TimeoutTests(PipelineTestBase):
    """AC-12：超时重试后降级 / 关键状态 FAILED。"""

    def test_non_critical_timeout_degrades_and_continues(self):
        client = self.fault_client(timeout_agents={C.AGENT_COMPLIANCE})
        result = self.run_pipeline(client=client)
        self.assertEqual(result.state, C.STATE_DONE, msg=result.warnings)
        items = [item for item in result.trace if item["agent"] == C.AGENT_COMPLIANCE]
        self.assertTrue(items, "合规 Agent 未执行")
        self.assertTrue(any(item["degraded"] for item in items), "非关键状态超时未标记 degraded")
        self.assertTrue(any(item["attempts"] >= 2 for item in items), "超时未按 timeout_retries 重试")
        self.assertTrue(any(item["error"] for item in items), "降级项应记录 error 原因")
        self.assertEqual(result.envelopes[C.AGENT_COMPLIANCE]["status"], C.STATUS_FAILED)
        self.assertTrue(result.warnings)

    def test_parsing_timeout_fails_the_run(self):
        client = self.fault_client(timeout_agents={C.AGENT_PARSER})
        result = self.run_pipeline(client=client)
        self.assertEqual(result.state, C.STATE_FAILED, "关键状态 PARSING 失败必须终止")
        first = result.trace[0]
        self.assertEqual(first["state"], C.STATE_PARSING)
        self.assertEqual(first["status"], C.STATUS_FAILED)
        self.assertFalse(first["degraded"], "关键状态不走降级路径")
        self.assertGreaterEqual(first["attempts"], 2, "超时应重试后再判失败")
        self.assertNotIn(
            C.STATE_VALIDATING, [item["state"] for item in result.trace], "关键状态失败后不得继续"
        )
        self.assertNotIn(
            C.STATE_REPORTING, [item["state"] for item in result.trace], "关键状态失败后不得继续"
        )

    def test_reporting_timeout_fails_the_run(self):
        client = self.fault_client(timeout_agents={C.AGENT_REPORTER})
        result = self.run_pipeline(client=client)
        self.assertEqual(result.state, C.STATE_FAILED, "关键状态 REPORTING 失败必须终止")
        items = [item for item in result.trace if item["state"] == C.STATE_REPORTING]
        self.assertTrue(items)
        self.assertEqual(items[0]["status"], C.STATUS_FAILED)
        self.assertFalse(items[0]["degraded"])
        self.assertGreaterEqual(items[0]["attempts"], 2)
        self.assertNotIn(
            C.STATE_VALIDATING, [item["state"] for item in result.trace], "关键状态失败后不得继续"
        )

    def test_critical_states_constant_matches_contract(self):
        self.assertEqual(set(C.CRITICAL_STATES), {C.STATE_PARSING, C.STATE_REPORTING})

    def test_fault_client_only_intercepts_targeted_agents(self):
        client = self.fault_client(timeout_agents={C.AGENT_PARSER})
        result = self.run_pipeline(client=client)
        self.assertEqual(result.state, C.STATE_FAILED)
        self.assertEqual(
            set(client.calls),
            {C.AGENT_PARSER},
            "PARSING 失败即终止，不应调用其它 Agent",
        )


if __name__ == "__main__":
    unittest.main()
