@echo off
setlocal
cd /d "%~dp0brain" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Run install.bat first.
    exit /b 1
)
".venv\Scripts\python.exe" -m tongyu_brain.dev_server
exit /b %errorlevel%
