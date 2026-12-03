@echo off
setlocal
cd /d "%~dp0"
echo === Running Ecommerce Market Intelligence Pipeline ===

py -3.12 --version >nul 2>&1
if %errorlevel%==0 (
    set PY_CMD=py -3.12
) else (
    set PY_CMD=python
)

%PY_CMD% -m src.pipeline
if %errorlevel% neq 0 (
    echo Pipeline execution failed.
    exit /b 1
)

echo Pipeline completed. Launching dashboard...
call OPEN_DASHBOARD.bat
endlocal
