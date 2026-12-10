"""tests/test_version_regression.py —— v1.1 的 missed 总数 < v1.0，且 v1.1 无新增误报。

对应 docs/接口契约.md §5.3 / §6 / §7（AC-35）。
数据来源：直接调用 CLI `compare-versions`（契约 §0 冻结命令）产出 effect_data.json；
CLI 不可用时回退读取既有 out/compare/effect_data.json。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from contract_review import cli  # noqa: F401

    HAS_CLI = True
except ImportError:
    HAS_CLI = False

try:
    from contract_review.offline_engine import OfflineEngine  # noqa: F401

    HAS_ENGINE = True
except ImportError:
    HAS_ENGINE = False

ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = ROOT / "data" / "samples"
GOLD_PATH = ROOT / "data" / "expected" / "risk_expectations.json"
EXISTING_EFFECT = ROOT / "out" / "compare" / "effect_data.json"

SAMPLE_FILES = [
    "sample_purchase_server.txt",
    "sample_nda.txt",
    "sample_outsourcing.txt",
    "sample_labor.txt",
    "sample_sales_clean.txt",
    "sample_ocr_dirty.txt",
]

MISSING_SAMPLES = [name for name in SAMPLE_FILES if not (SAMPLES_DIR / name).exists()]
HAS_ALL_SAMPLES = not MISSING_SAMPLES
HAS_GOLD = GOLD_PATH.exists()

TOTAL_KEYS = ("must_detect", "detected", "missed", "false_positive")


def _run_compare():
    """跑 CLI compare-versions，返回 (effect_data, out_dir)。"""
    out_dir = Path(tempfile.mkdtemp(prefix="compare_versions_"))
    command = [
        sys.executable,
        "-m",
        "contract_review.cli",
        "compare-versions",
        "--samples",
        "data/samples",
        "--out",
        str(out_dir),
    ]
    completed = subprocess.run(
        command,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=900,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        raise AssertionError(
            "compare-versions 执行失败（returncode={}）：\n{}\n{}".format(
                completed.returncode, completed.stdout[-2000:], completed.stderr[-2000:]
            )
        )
    for candidate in (
        out_dir / "effect_data.json",
        out_dir / "compare" / "effect_data.json",
        EXISTING_EFFECT,
    ):
        if candidate.exists():
            return json.loads(candidate.read_text(encoding="utf-8")), out_dir, candidate
    raise AssertionError(
        f"compare-versions 未产出 effect_data.json（查找路径：{out_dir}、{EXISTING_EFFECT}）"
    )


class VersionRegressionTests(unittest.TestCase):
    effect = None
    out_dir = None
    source = None

    @classmethod
    def setUpClass(cls):
        if HAS_CLI and HAS_ENGINE and HAS_ALL_SAMPLES and HAS_GOLD:
            cls.effect, cls.out_dir, cls.source = _run_compare()
            return
        if EXISTING_EFFECT.exists():
            cls.effect = json.loads(EXISTING_EFFECT.read_text(encoding="utf-8"))
            cls.source = EXISTING_EFFECT
            return
        raise unittest.SkipTest(
            "版本回归依赖未就绪："
            f"cli={HAS_CLI}, offline_engine={HAS_ENGINE}, 样例缺失={MISSING_SAMPLES}, "
            f"金标存在={HAS_GOLD}, 既有 effect_data={EXISTING_EFFECT.exists()}"
            "（engine-dev / flow-dev / data-dev2 交付后自动启用）"
        )

    def versions(self):
        versions = self.effect.get("versions")
        self.assertIsInstance(versions, dict)
        self.assertIn("v1.0", versions)
        self.assertIn("v1.1", versions)
        return versions

    def totals(self, version):
        totals = self.versions()[version].get("totals")
        self.assertIsInstance(totals, dict, msg=f"{version} 缺少 totals")
        for key in TOTAL_KEYS:
            self.assertIn(key, totals, msg=f"{version}.totals 缺少 {key}")
            self.assertIsInstance(totals[key], int, msg=f"{version}.totals[{key}] 应为整数")
        return totals

    def test_effect_data_has_both_versions(self):
        versions = self.versions()
        for version in ("v1.0", "v1.1"):
            with self.subTest(version=version):
                self.assertIn("totals", versions[version])

    def test_v11_missed_is_lower_than_v10(self):
        v10 = self.totals("v1.0")
        v11 = self.totals("v1.1")
        self.assertLess(
            v11["missed"],
            v10["missed"],
            msg=f"v1.1 漏报未下降：v1.0={v10['missed']} vs v1.1={v11['missed']}",
        )

    def test_v11_has_no_new_false_positives(self):
        v10 = self.totals("v1.0")
        v11 = self.totals("v1.1")
        self.assertLessEqual(
            v11["false_positive"],
            v10["false_positive"],
            msg=f"v1.1 出现新增误报：v1.0={v10['false_positive']} vs v1.1={v11['false_positive']}",
        )

    def test_detected_does_not_regress(self):
        v10 = self.totals("v1.0")
        v11 = self.totals("v1.1")
        self.assertGreaterEqual(
            v11["detected"],
            v10["detected"],
            msg=f"v1.1 命中数下降：v1.0={v10['detected']} vs v1.1={v11['detected']}",
        )

    def test_gold_size_is_identical_for_both_versions(self):
        """同一份金标必须产生相同的 must_detect 总数，否则指标不可比。"""
        v10 = self.totals("v1.0")
        v11 = self.totals("v1.1")
        self.assertEqual(v11["must_detect"], v10["must_detect"])

    def test_per_sample_false_positives_do_not_increase(self):
        versions = self.versions()
        per_v10 = versions["v1.0"].get("per_sample")
        per_v11 = versions["v1.1"].get("per_sample")
        if not isinstance(per_v10, dict) or not isinstance(per_v11, dict):
            self.skipTest("effect_data 未提供 per_sample 明细")
        for name, entry in per_v10.items():
            if not isinstance(entry, dict) or "false_positive" not in entry:
                continue
            newer = per_v11.get(name)
            self.assertIsInstance(newer, dict, msg=f"v1.1 缺少样例 {name}")
            with self.subTest(sample=name):
                self.assertLessEqual(
                    newer["false_positive"],
                    entry["false_positive"],
                    msg=f"{name} 出现新增误报",
                )

    def test_per_sample_missed_improves_for_at_least_one_sample(self):
        versions = self.versions()
        per_v10 = versions["v1.0"].get("per_sample")
        per_v11 = versions["v1.1"].get("per_sample")
        if not isinstance(per_v10, dict) or not isinstance(per_v11, dict):
            self.skipTest("effect_data 未提供 per_sample 明细")
        improved = []
        for name, entry in per_v10.items():
            if not isinstance(entry, dict) or "missed" not in entry:
                continue
            newer = per_v11.get(name)
            if isinstance(newer, dict) and "missed" in newer and newer["missed"] < entry["missed"]:
                improved.append(name)
        self.assertTrue(improved, "没有任何样例的漏报下降，v1.1 的提升无法定位")

    def test_effect_report_is_written(self):
        """契约 §3.5：compare-versions 必须同时产出 effect_report.md。"""
        if self.out_dir is None:
            self.skipTest("未由本次 CLI 调用产出（回退读取既有 effect_data.json）")
        candidates = [
            Path(self.out_dir) / "effect_report.md",
            Path(self.out_dir) / "compare" / "effect_report.md",
            ROOT / "out" / "compare" / "effect_report.md",
        ]
        self.assertTrue(any(path.exists() for path in candidates), f"缺少 effect_report.md：{candidates}")

    def test_agent_versions_are_recorded(self):
        agent_versions = self.effect.get("agent_versions")
        self.assertIsInstance(agent_versions, dict)
        for version in ("v1.0", "v1.1"):
            self.assertIn(version, agent_versions)
            self.assertTrue(agent_versions[version])


if __name__ == "__main__":
    unittest.main()
