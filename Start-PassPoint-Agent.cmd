@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYEXE=python"
if exist ".venv\Scripts\python.exe" set "PYEXE=.venv\Scripts\python.exe"
echo Starting PassPoint.agent at http://127.0.0.1:8765 ...
"%PYEXE%" -m passpoint --host 127.0.0.1 --port 8765 --open
set "RESULT=%ERRORLEVEL%"
popd
if not "%RESULT%"=="0" pause
exit /b %RESULT%
