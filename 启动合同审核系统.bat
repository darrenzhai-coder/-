@echo off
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
