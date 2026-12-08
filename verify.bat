@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not defined TONGYU_DESKTOP_PYTHON if exist "%CD%\..\TongyuDesktop\.venv\Scripts\python.exe" set "TONGYU_DESKTOP_PYTHON=%CD%\..\TongyuDesktop\.venv\Scripts\python.exe"
if not defined TONGYU_DESKTOP_PYTHON set "TONGYU_DESKTOP_PYTHON=%CD%\desktop\.venv\Scripts\python.exe"
set "BRAIN_PY=%CD%\brain\.venv\Scripts\python.exe"
if not exist "%TONGYU_DESKTOP_PYTHON%" exit /b 1
if not exist "%BRAIN_PY%" exit /b 1
"%BRAIN_PY%" -m pip check || exit /b 1
"%TONGYU_DESKTOP_PYTHON%" -m pip check || exit /b 1
pushd brain
"%BRAIN_PY%" -m unittest discover -s tests -v
set "RC=%errorlevel%"
popd
if not "%RC%"=="0" exit /b 1
pushd desktop
"%TONGYU_DESKTOP_PYTHON%" -m unittest discover -s tests -v
set "RC=%errorlevel%"
popd
if not "%RC%"=="0" exit /b 1
pushd desktop
"%TONGYU_DESKTOP_PYTHON%" -c "from tongyu_desktop.app import Window; print('Qt imports: PASS')"
set "RC=%errorlevel%"
popd
if not "%RC%"=="0" exit /b 1
"%BRAIN_PY%" integration_test.py || exit /b 1
echo Full regression and integration: PASS
exit /b 0
