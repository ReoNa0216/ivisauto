@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
set "ivisauto_python="
set "ivisauto_generated_python="
set "ivisauto_config="
rem IVISAUTO_GENERATED_DEFAULTS

set "ivisauto_batch=%~dp0."
if not "%~1"=="" set "ivisauto_batch=%~f1\."
if not exist "%ivisauto_batch%\sample_sheet.csv" (
    echo 结果目录缺少 sample_sheet.csv。
    pause
    exit /b 1
)

set "ivisauto_candidate=%IVISAUTO_PYTHON%"
call :probe
if defined ivisauto_python goto launch
set "ivisauto_candidate=%ivisauto_generated_python%"
call :probe
if defined ivisauto_python goto launch
for /f "delims=" %%P in ('where.exe python.exe 2^>nul ^| findstr /i /v /l "Microsoft\WindowsApps"') do (
    set "ivisauto_candidate=%%P"
    call :probe
    if defined ivisauto_python goto launch
)
for %%D in ("%CONDA_PREFIX%" "%VIRTUAL_ENV%") do if not "%%~D"=="" (
    set "ivisauto_candidate=%%~D\python.exe"
    call :probe
    if defined ivisauto_python goto launch
)
for /f "delims=" %%C in ('where.exe conda.bat conda.exe 2^>nul') do (
    for %%R in ("%%~dpC..") do (
        set "ivisauto_candidate=%%~fR\python.exe"
        call :probe
        if defined ivisauto_python goto launch
        for /d %%D in ("%%~fR\envs\*") do (
            set "ivisauto_candidate=%%~D\python.exe"
            call :probe
            if defined ivisauto_python goto launch
        )
    )
)
for %%R in ("%USERPROFILE%" "%LOCALAPPDATA%" "%ProgramData%") do (
    for %%C in (miniconda3 anaconda3 miniforge3 mambaforge) do (
        set "ivisauto_candidate=%%~R\%%C\python.exe"
        call :probe
        if defined ivisauto_python goto launch
        for /d %%D in ("%%~R\%%C\envs\*") do (
            set "ivisauto_candidate=%%~D\python.exe"
            call :probe
            if defined ivisauto_python goto launch
        )
    )
)
for /d %%D in ("%USERPROFILE%\.conda\envs\*" "%LOCALAPPDATA%\Programs\Python\Python*") do (
    set "ivisauto_candidate=%%~D\python.exe"
    call :probe
    if defined ivisauto_python goto launch
)
echo 找不到装有 ivisauto 的 Python。
echo 请在仓库目录运行 python -m pip install -e .，或把 IVISAUTO_PYTHON 设为已安装环境的 python.exe。
pause
exit /b 1

:launch
if exist "%ivisauto_config%" (
    "%ivisauto_python%" -B -X utf8 -m ivisauto edit-rois --sample-sheet "%ivisauto_batch%\sample_sheet.csv" --output-dir "%ivisauto_batch%" --config "%ivisauto_config%"
) else (
    "%ivisauto_python%" -B -X utf8 -m ivisauto edit-rois --sample-sheet "%ivisauto_batch%\sample_sheet.csv" --output-dir "%ivisauto_batch%"
)
if errorlevel 1 (pause & exit /b 1)
exit /b 0

:probe
if not defined ivisauto_candidate exit /b
if not exist "%ivisauto_candidate%" exit /b
"%ivisauto_candidate%" -B -c "import ivisauto, numpy, PIL" >nul 2>&1
if not errorlevel 1 set "ivisauto_python=%ivisauto_candidate%"
exit /b
