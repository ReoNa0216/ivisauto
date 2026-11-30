@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
if not "%~1"=="" (
    set "ivisauto_batch=%~f1"
    goto launch
)
set "ivisauto_results=%~dp0results"
for /f "delims=" %%F in ('powershell -NoProfile -Command "Get-ChildItem -LiteralPath $env:ivisauto_results -Recurse -Filter sample_sheet.csv -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty DirectoryName"') do (
    set "ivisauto_batch=%%F"
    goto launch
)
echo results 目录下没有含 sample_sheet.csv 的分析结果。
pause
exit /b 1

:launch
if not exist "%ivisauto_batch%\sample_sheet.csv" (
    echo 所选目录缺少 sample_sheet.csv： "%ivisauto_batch%"
    pause
    exit /b 1
)
if exist "%~dp0src\ivisauto\__init__.py" (
    if defined PYTHONPATH (
        set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
    ) else (
        set "PYTHONPATH=%~dp0src"
    )
)
if exist "%ivisauto_batch%\打开ROI微调器.bat" (
    call "%ivisauto_batch%\打开ROI微调器.bat"
    exit /b %errorlevel%
)
"%~dp0src\ivisauto\_editor_launcher.bat" "%ivisauto_batch%"
