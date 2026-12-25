@echo off
chcp 65001 >nul
setlocal
set "PY=%USERPROFILE%\.wechat-chat-exporter\runtime\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set "SCRIPT=%~dp0wechat-chat-exporter\scripts\export_for_site.py"
if not exist "%SCRIPT%" goto missing

set "TARGET=%~1"
if "%TARGET%"=="" set /p "TARGET=请输入要同步的微信群名: "
if "%TARGET%"=="" goto end

echo 正在导出聊天记录并准备照片、视频附件…
"%PY%" "%SCRIPT%" --target "%TARGET%" --days 7 %2 %3 %4 %5 %6 %7 %8 %9
if errorlevel 1 goto end

set "SITE=%~dp0..\群管家-打开即用.html"
if exist "%SITE%" (
  echo 正在打开群管家网页，登录后点「同步文件夹」选择 D:\12月\群管家同步包 即可自动上传。
  start "" "%SITE%"
) else (
  echo 未找到 %SITE% ，请手动打开网页。
)
goto end

:missing
echo 未找到同步脚本：%SCRIPT%
pause
:end
echo.
pause
