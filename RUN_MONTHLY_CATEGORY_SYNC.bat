@echo off
setlocal
cd /d "%~dp0"
py -3.12 --version >nul 2>&1 && set PY_CMD=py -3.12 || set PY_CMD=python
%PY_CMD% -m src.autonomous.runner --mode monthly_category_sync --sync-excel
endlocal
