@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0"
if errorlevel 1 exit /b 1
if not exist "runtime\python.exe" (
    echo [错误] 请先将整个压缩包完整解压后再双击运行 Start-PassPoint.cmd！
    pause
    exit /b 1
)
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
"runtime\python.exe" -B -X utf8 "app\launch_desktop.py" %*
set "RC=%ERRORLEVEL%"
popd
if not "%RC%"=="0" (
    echo.
    echo [提示] 服务异常退出（退出码 %RC%），请截图上方报错信息联系团队。
    pause
)
exit /b %RC%
