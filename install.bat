@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not defined TONGYU_DESKTOP_PYTHON if exist "%CD%\..\TongyuDesktop\.venv\Scripts\python.exe" set "TONGYU_DESKTOP_PYTHON=%CD%\..\TongyuDesktop\.venv\Scripts\python.exe"
py -3.11 --version || goto :fail
if not defined TONGYU_PIP_INDEX set "TONGYU_PIP_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple"
if not exist "brain\.venv\Scripts\python.exe" (
    py -3.11 -m venv brain\.venv || goto :fail
)
"brain\.venv\Scripts\python.exe" -m pip --isolated install --timeout 120 --retries 5 --index-url "%TONGYU_PIP_INDEX%" -r brain\requirements.txt || goto :fail
if not defined TONGYU_DESKTOP_PYTHON (
    if not exist "desktop\.venv\Scripts\python.exe" (
        py -3.11 -m venv desktop\.venv || goto :fail
    )
    set "TONGYU_DESKTOP_PYTHON=%CD%\desktop\.venv\Scripts\python.exe"
    call :desktop_install
    if errorlevel 1 goto :fail
)
if not exist "%TONGYU_DESKTOP_PYTHON%" goto :fail
"%TONGYU_DESKTOP_PYTHON%" -c "import sys, PySide6, httpx, paramiko, keyring, websockets; assert sys.version_info[:2]==(3,11); print('Desktop dependencies: PASS')" || goto :fail
call verify.bat || goto :fail
echo Tongyu Framework 0.5.0 READY.
exit /b 0
:desktop_install
"%TONGYU_DESKTOP_PYTHON%" -m pip --isolated install --timeout 120 --retries 5 --index-url "%TONGYU_PIP_INDEX%" -r desktop\requirements.txt
exit /b %errorlevel%
:fail
echo Installation or verification failed. Read the error above. Production Brain was not changed.
exit /b 1
