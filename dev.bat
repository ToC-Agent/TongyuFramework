@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not defined TONGYU_DESKTOP_PYTHON if exist "%CD%\..\TongyuDesktop\.venv\Scripts\python.exe" set "TONGYU_DESKTOP_PYTHON=%CD%\..\TongyuDesktop\.venv\Scripts\python.exe"
if not defined TONGYU_DESKTOP_PYTHON set "TONGYU_DESKTOP_PYTHON=%CD%\desktop\.venv\Scripts\python.exe"
if not exist "%TONGYU_DESKTOP_PYTHON%" (
    echo Run install.bat or set TONGYU_DESKTOP_PYTHON to your existing desktop interpreter.
    exit /b 1
)
cd desktop || exit /b 1
"%TONGYU_DESKTOP_PYTHON%" -m tongyu_desktop --dev
exit /b %errorlevel%
