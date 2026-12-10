"""tests/test_cli.py —— `run` 与 `export-prompts` 子命令冒烟。

对应 docs/接口契约.md §0 / §3.5 / §7。
export-prompts 直接调 main()；run 用契约 §0 的冻结命令行形式做真实冒烟。
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from contract_review import cli as cli_module

    HAS_CLI = True
except ImportError:
    HAS_CLI = False

try:
    from contract_review.agents import build_agent  # noqa: F401

    HAS_AGENTS = True
except ImportError:
    HAS_AGENTS = False

try:
    from contract_review.offline_engine import OfflineEngine  # noqa: F401

    HAS_ENGINE = True
except ImportError:
    HAS_ENGINE = False

HAS_PIPELINE = HAS_AGENTS and HAS_ENGINE

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "data" / "samples" / "sample_purchase_server.txt"

INLINE_CONTRACT = """采购合同

甲方：杭州示例科技有限公司
乙方：宁波样板服务器有限公司

第1条 标的：甲方向乙方采购机架式服务器 10 台。
第2条 合同金额：本合同总金额为人民币壹佰万元整。
第3条 履行期限：乙方应于 2026 年 6 月 30 日前完成交付。
第4条 违约责任：乙方逾期交付的，应承担无限赔偿责任。
第5条 争议解决：因本合同引起的争议，提交甲方所在地人民法院诉讼解决。
"""

STATE_LINE = re.compile(r"STATE=\S+\s+MODE=\S+\s+RISKS=高\d+/中\d+/低\d+")


def call_main(argv):
    """进程内调用 CLI main()，返回 (returncode, stdout)。"""
    buffer = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buffer):
        try:
            result = cli_module.main(argv)
            if isinstance(result, int):
                code = result
        except SystemExit as exc:  # argparse 的错误路径会 sys.exit
            code = int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    return code, buffer.getvalue()


def input_text():
    if SAMPLE.exists():
        text = SAMPLE.read_text(encoding="utf-8")
        if text.strip():
            return text, str(SAMPLE)
    return INLINE_CONTRACT, None


@unittest.skipUnless(HAS_CLI, "contract_review.cli 未就绪（flow-dev 交付后自动启用）")
class ExportPromptsSmokeTests(unittest.TestCase):
    def test_export_prompts_writes_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, output = call_main(["export-prompts", "--out", tmp])
            self.assertEqual(code, 0, msg=f"export-prompts 退出码非 0，stdout={output}")
            files = [path for path in Path(tmp).rglob("*") if path.is_file()]
            self.assertTrue(files, "export-prompts 未产出任何文件")
            for path in files:
                with self.subTest(file=path.name):
                    self.assertGreater(path.stat().st_size, 0, f"{path.name} 为空文件")

    def test_export_prompts_covers_both_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, output = call_main(["export-prompts", "--out", tmp])
            self.assertEqual(code, 0, msg=output)
            combined = "\n".join(
                path.read_text(encoding="utf-8", errors="replace")
                for path in Path(tmp).rglob("*")
                if path.is_file()
            )
            for version in ("v1.0", "v1.1"):
                with self.subTest(version=version):
                    self.assertIn(version, combined, f"导出内容未包含 {version} 提示词")

    def test_export_prompts_creates_missing_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "nested", "prompts")
            code, output = call_main(["export-prompts", "--out", target])
            self.assertEqual(code, 0, msg=output)
            self.assertTrue(Path(target).is_dir())


@unittest.skipUnless(HAS_CLI and HAS_PIPELINE, "CLI 或离线流水线未就绪")
class RunSmokeTests(unittest.TestCase):
    def test_run_prints_state_line_and_writes_outputs(self):
        text, source = input_text()
        with tempfile.TemporaryDirectory() as tmp:
            if source is None:
                input_path = Path(tmp) / "contract.txt"
                input_path.write_text(text, encoding="utf-8")
            else:
                input_path = Path(source)
            out_dir = Path(tmp) / "run_out"
            command = [
                sys.executable,
                "-m",
                "contract_review.cli",
                "run",
                "--input",
                str(input_path),
                "--out",
                str(out_dir),
                "--offline",
            ]
            completed = subprocess.run(
                command,
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=600,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(
                completed.returncode,
                0,
                msg=f"run 退出码非 0：\n{completed.stdout[-2000:]}\n{completed.stderr[-2000:]}",
            )
            self.assertRegex(
                completed.stdout,
                STATE_LINE,
                msg=f"run 未按契约 §3.5 打印 STATE/MODE/RISKS 行：\n{completed.stdout[-2000:]}",
            )
            self.assertTrue((out_dir / "01_parse.json").exists(), "缺少 01_parse.json")
            self.assertTrue((out_dir / "09_validate.json").exists(), "缺少 09_validate.json")
            self.assertTrue((out_dir / "report.md").exists(), "缺少 report.md")
            self.assertTrue((out_dir / "run_summary.json").exists(), "缺少 run_summary.json")

    def test_run_reports_done_state_in_stdout(self):
        text, source = input_text()
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(source) if source else Path(tmp) / "contract.txt"
            if source is None:
                input_path.write_text(text, encoding="utf-8")
            code, output = call_main(
                [
                    "run",
                    "--input",
                    str(input_path),
                    "--out",
                    str(Path(tmp) / "out"),
                    "--offline",
                ]
            )
            self.assertEqual(code, 0, msg=output)
            self.assertIn("STATE=", output)
            self.assertRegex(output, STATE_LINE)


@unittest.skipUnless(HAS_CLI, "contract_review.cli 未就绪（flow-dev 交付后自动启用）")
class CliSurfaceTests(unittest.TestCase):
    def test_help_lists_frozen_subcommands(self):
        code, output = call_main(["--help"])
        self.assertEqual(code, 0, msg=output)
        for subcommand in (
            "run",
            "batch",
            "compare-versions",
            "revise",
            "feedback",
            "export-prompts",
            "selftest",
        ):
            with self.subTest(subcommand=subcommand):
                self.assertIn(subcommand, output)

    def test_unknown_subcommand_exits_nonzero(self):
        code, _output = call_main(["不存在的子命令"])
        self.assertNotEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
