"""生成跨端启动脚本（.bat 必须 CRLF）与仓库自带的 PDF 测试夹具。

为什么用脚本而不是直接写文件：
1. `cmd.exe` 解析 `goto`/括号块时依赖 CRLF，LF-only 的 .bat 在部分 Windows 上会错行，
   而文本工具写入的是 LF，因此必须显式写 `\\r\\n`；
2. 自带一份最小 PDF 夹具，避免 PDF 解析路径在别人机器上因缺少我的本地文件而**静默跳过**。
"""
from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]  # tools/ 的上一级即仓库根

BAT_BODY = """@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo   企业合同智能审核系统  ·  一键启动
echo ============================================================
echo.

set "PYCMD="
where python >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
if defined PYCMD goto :run
where py >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
if defined PYCMD goto :run

echo [错误] 未检测到 Python。
echo        请先安装 Python 3.9 或更高版本，安装时务必勾选
echo        "Add python.exe to PATH"，然后重新双击本文件。
echo        下载地址：https://www.python.org/downloads/
echo.
pause
exit /b 1

:run
echo [1/2] 正在启动本地服务（首次启动约 1-2 秒，无需联网、无需密钥）……
echo [2/2] 启动成功后浏览器会自动打开；若没有自动打开，请手动访问窗口中显示的地址。
echo.
echo       关闭本窗口即可停止服务。
echo.

%PYCMD% -m webapp.server --port 8000 --open
set "CODE=%ERRORLEVEL%"

if not "%CODE%"=="0" (
  echo.
  echo [错误] 服务启动失败（退出码 %CODE%）。
  echo        请将本窗口内容截图反馈给开发同学。
  echo.
  pause
)
endlocal
"""

SH_BODY = """#!/usr/bin/env bash
# 企业合同智能审核系统 · 一键启动（Linux / macOS）
# 用法：bash start.sh   或   ./start.sh（需先 chmod +x start.sh）
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then PY="$candidate"; break; fi
  done
fi
if [ -z "$PY" ]; then
  echo "[错误] 未检测到 Python。请安装 Python 3.9+ 后重试。" >&2
  exit 1
fi

echo "============================================================"
echo "  企业合同智能审核系统 · 一键启动"
echo "============================================================"
echo "[1/2] 正在启动本地服务（无需联网、无需密钥）……"
echo "[2/2] 启动成功后浏览器会自动打开；否则请手动访问窗口中显示的地址。"
echo
echo "      按 Ctrl+C 停止服务。"
echo

exec "$PY" -m webapp.server --port 8000 --open
"""


def write_crlf(path: pathlib.Path, text: str) -> None:
    path.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))


def write_lf(path: pathlib.Path, text: str) -> None:
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def minimal_pdf() -> bytes:
    """生成一份结构合法、文本可被 pypdf 抽取的最小 PDF（ASCII，避免字体/编码问题）。"""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        None,  # contents 流，稍后填充
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    lines = [
        b"BT /F1 12 Tf 72 720 Td (Sample Contract - Article 1: Party A shall purchase servers.) Tj ET",
        b"BT /F1 12 Tf 72 700 Td (Article 2: Party B shall not bear unlimited liability.) Tj ET",
    ]
    stream = b"\n".join(lines)
    objects[3] = b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n"
            f"{xref_at}\n%%EOF\n").encode()
    return bytes(out)


def main() -> int:
    bat_cn = ROOT / "启动合同审核系统.bat"
    bat_ascii = ROOT / "start.bat"
    sh = ROOT / "start.sh"
    write_crlf(bat_cn, BAT_BODY)
    write_crlf(bat_ascii, BAT_BODY)
    write_lf(sh, SH_BODY)
    for path in (bat_cn, bat_ascii, sh):
        raw = path.read_bytes()
        crlf = raw.count(b"\r\n")
        lf = raw.count(b"\n") - crlf
        print(f"[gen] {path.name:<28} CRLF={crlf} LF={lf} ({len(raw)} 字节)")

    # 放在 data/fixtures/ 而不是 data/samples/：samples/ 是"6 份样例合同"（契约 §5.2）的语义位置，
    # 一份 722 字节的手写 PDF 是**测试夹具**，混进样例目录会污染其语义（也会让按目录扫描的工具多算一个文件）。
    fixtures_dir = ROOT / "data" / "fixtures"
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = fixtures_dir / "sample_mini.pdf"
    pdf_path.write_bytes(minimal_pdf())
    print(f"[gen] {pdf_path.relative_to(ROOT)} ({pdf_path.stat().st_size} 字节)")

    # 立即验证 pypdf 能否抽取文本
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
        ok = "Article 1" in text and "unlimited liability" in text
        print(f"[verify] pypdf 抽取：pages={len(reader.pages)} chars={len(text)} 命中关键句={ok}")
        print(f"[verify] 文本片段：{text.strip()[:90]!r}")
        if not ok:
            return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[verify] pypdf 不可用或抽取失败：{type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
