@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
set "ivisauto_workspace=%~dp0."
set "ivisauto_mode="
set "ivisauto_prefill="
if not "%~1"=="" (
    set "ivisauto_batch=%~f1"
    goto classify
)
set "ivisauto_results=%~dp0results"
for /f "delims=" %%F in ('powershell -NoProfile -Command "[Console]::OutputEncoding = [Text.UTF8Encoding]::new(); Get-ChildItem -LiteralPath $env:ivisauto_results -Recurse -Filter sample_sheet.csv -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty DirectoryName"') do (
    set "ivisauto_batch=%%F"
    goto launch
)
set "ivisauto_mode=--empty"
goto launch

:classify
if exist "%ivisauto_batch%\sample_sheet.csv" goto launch
set "ivisauto_mode=--empty"
set "ivisauto_prefill=%ivisauto_batch%"

:launch
set "ivisauto_pushed="
if exist "%~dp0src\ivisauto\__init__.py" pushd "%~dp0src" && set "ivisauto_pushed=1"
if defined ivisauto_mode goto launch_empty
if exist "%ivisauto_batch%\打开ROI微调器.bat" (
    call "%ivisauto_batch%\打开ROI微调器.bat"
    goto finish
)
call "%~dp0src\ivisauto\_editor_launcher.bat" "%ivisauto_batch%"
goto finish

:launch_empty
if defined ivisauto_prefill (
    call "%~dp0src\ivisauto\_editor_launcher.bat" --empty --workspace-root "%ivisauto_workspace%" --initial-path "%ivisauto_prefill%\."
) else (
    call "%~dp0src\ivisauto\_editor_launcher.bat" --empty --workspace-root "%ivisauto_workspace%"
)

:finish
set "ivisauto_exit=%errorlevel%"
if defined ivisauto_pushed popd
exit /b %ivisauto_exit%
