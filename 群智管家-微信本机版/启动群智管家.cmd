@echo off
setlocal
cd /d "%~dp0"
if /i "%~d0"=="C:" goto drive
set "TEMP=%~dp0"
set "TMP=%TEMP%"
set "TMPDIR=%TEMP%"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONUTF8=1"
set "RUNTIME=%USERPROFILE%\.wechat-chat-exporter\runtime\.venv\Scripts\python.exe"
if not exist "%RUNTIME%" goto runtime
echo Local teacher demo: T682415
"%RUNTIME%" -B "%~dp0bridge.py"
if errorlevel 1 (
 echo If the app is running, use its existing window. Otherwise check the local reader setup.
 pause
)
exit /b
:drive
echo Please put the app on drive D.
pause
exit /b
:runtime
echo This computer needs the configured local WeChat exporter.
pause
