"""Web 服务入口（契约 §10.6）。

默认走 **stdlib http.server**（零第三方依赖，必须能跑）::

    python -m webapp.server --port 8000

检测到 ``fastapi`` + ``uvicorn`` 时可用 ``--fastapi`` 切到 ASGI 适配层；
两条路径共享同一个 ``webapp.api.handle``，行为一致。
"""

from __future__ import annotations

import argparse
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, List, Optional
from urllib.parse import urlsplit

if __package__ in (None, ""):  # 支持 python webapp/server.py 直跑
    import os
    import pathlib

    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
    __package__ = "webapp"

from . import api  # noqa: E402

BANNER = "合同智能审核系统 · Web 可视化界面"


def _print_banner(host: str, port: int, backend: str, ctx: api.WebContext) -> None:
    caps = api.capabilities()
    lines = [
        "",
        "=" * 62,
        f"  {BANNER}  v{api.VERSION}",
        "=" * 62,
        f"  服务地址   : http://{host}:{port}/",
        f"  HTTP 后端  : {backend}",
        f"  运行模式   : {'离线规则引擎（无需 API Key）' if ctx.offline else 'LLM（需 API Key）'}",
        f"  存储后端   : {ctx.store_kind}  ({ctx.db_path})",
        f"  文件加载器 : {'已就绪' if caps['loaders'] else '未就绪 → 仅支持粘贴文本 / .txt / .md'}",
        f"  审核引擎   : {'已就绪' if caps['engine_ready'] else '未就绪 → ' + caps['engine_error']}",
        f"  跨条款分析 : {'contract_review.cross_clause' if caps['cross_clause'] else '内置启发式兜底'}",
        "=" * 62,
        "",
    ]
    print("\n".join(lines), flush=True)
    for note in caps["notes"]:
        print(f"  [降级] {note}", flush=True)


# ---------------------------------------------------------------------------
# 1) stdlib http.server（默认，零依赖）
# ---------------------------------------------------------------------------
class StdlibHandler(BaseHTTPRequestHandler):
    server_version = f"ContractReviewWeb/{api.VERSION}"
    protocol_version = "HTTP/1.1"

    def _serve(self, method: str) -> None:
        length = 0
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        split = urlsplit(self.path)
        status, headers, payload = api.handle(
            method,
            split.path,
            split.query,
            {k: v for k, v in self.headers.items()},
            body,
        )
        try:
            self.send_response(status)
            for key, value in (headers or {}).items():
                self.send_header(key, str(value))
            self.end_headers()
            if method != "HEAD" and payload:
                self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 浏览器提前断开（下载取消），不是错误

    def do_GET(self) -> None:  # noqa: N802
        self._serve("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._serve("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._serve("PUT")  # 契约 §11.2：PUT /api/settings

    def do_HEAD(self) -> None:  # noqa: N802
        self._serve("HEAD")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._serve("OPTIONS")

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[web] {self.address_string()} {fmt % args}\n")


def _bind(host: str, port: int, attempts: int = 10) -> "tuple[ThreadingHTTPServer, int]":
    """绑定端口；被占用时自动顺延，避免非技术用户看到 OSError 堆栈。

    面向企业法务用户的体验问题：端口 8000 常被其他程序占用，直接抛
    ``OSError: [WinError 10048]`` 会让"一键启动"看起来像坏了。
    """
    last_error: Optional[Exception] = None
    for offset in range(attempts):
        candidate = port + offset
        try:
            httpd = ThreadingHTTPServer((host, candidate), StdlibHandler)
            httpd.daemon_threads = True
            return httpd, candidate
        except OSError as exc:
            last_error = exc
    raise OSError(f"{host} 上 {port}~{port + attempts - 1} 端口均被占用：{last_error}")


def _open_browser(url: str) -> None:
    """启动后自动打开浏览器（失败只提示，不影响服务）。"""
    try:
        import webbrowser

        webbrowser.open(url)
    except Exception as exc:  # noqa: BLE001 - 打开浏览器失败不应影响服务
        print(f"[web] 自动打开浏览器失败，请手动访问 {url}（{type(exc).__name__}: {exc}）", flush=True)


def serve_stdlib(host: str, port: int, quiet: bool = False, auto_open: bool = False) -> int:
    httpd, actual_port = _bind(host, port)
    display_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    url = f"http://{display_host}:{actual_port}/"
    if not quiet:
        _print_banner(host, actual_port, "stdlib http.server", api.get_context())
        if actual_port != port:
            print(f"  [提示] 端口 {port} 已被占用，已自动改用 {actual_port}", flush=True)
        print(f"  浏览器访问 : {url}", flush=True)
        print("  停止服务   : 在本窗口按 Ctrl+C\n", flush=True)
    if auto_open:
        _open_browser(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[web] 收到 Ctrl+C，正在关闭……", flush=True)
    finally:
        httpd.server_close()
    return 0


# ---------------------------------------------------------------------------
# 2) fastapi + uvicorn 适配层（可选，缺失时明确报错）
# ---------------------------------------------------------------------------
def build_fastapi_app():
    """构造 FastAPI 应用；fastapi 未安装时返回 (None, 原因)。"""
    try:
        from fastapi import FastAPI, Request
        from fastapi.responses import Response
    except Exception as exc:
        return None, f"fastapi 不可用：{type(exc).__name__}: {exc}（请 pip install fastapi uvicorn）"

    app = FastAPI(title=BANNER, version=api.VERSION)

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "HEAD", "OPTIONS"])
    async def catch_all(full_path: str, request: Request) -> Response:
        body = await request.body()
        status, headers, payload = api.handle(
            request.method,
            "/" + full_path,
            dict(request.query_params),
            dict(request.headers),
            body,
        )
        headers = {k: v for k, v in (headers or {}).items() if k.lower() != "content-length"}
        return Response(content=payload, status_code=status, headers=headers)

    return app, ""


def serve_fastapi(host: str, port: int) -> int:
    app, reason = build_fastapi_app()
    if app is None:
        print(f"[web] --fastapi 不可用：{reason}", file=sys.stderr)
        print("[web] 提示：本机未安装 fastapi/uvicorn 时请去掉 --fastapi 使用 stdlib 后端。", file=sys.stderr)
        return 2
    try:
        import uvicorn
    except Exception as exc:
        print(f"[web] uvicorn 不可用：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    _print_banner(host, port, "fastapi + uvicorn", api.get_context())
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m webapp.server",
        description="合同智能审核系统 Web 可视化界面",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（Docker 中用 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口，默认 8000")
    parser.add_argument("--db", default="", help="SQLite 路径，默认 out/app.db")
    parser.add_argument("--fastapi", action="store_true", help="使用 fastapi+uvicorn 适配层（需已安装）")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", dest="offline", action="store_true", help="强制离线规则引擎（默认）")
    group.add_argument("--llm", dest="offline", action="store_false", help="使用真实 LLM（需 API Key）")
    parser.set_defaults(offline=True)
    parser.add_argument("--quiet", action="store_true", help="不打印启动横幅")
    parser.add_argument("--open", dest="auto_open", action="store_true",
                        help="启动后自动打开浏览器（一键启动脚本使用）")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    api.configure(db_path=args.db, offline=args.offline)
    if args.fastapi:
        return serve_fastapi(args.host, args.port)
    return serve_stdlib(args.host, args.port, quiet=args.quiet, auto_open=args.auto_open)


if __name__ == "__main__":
    raise SystemExit(main())
