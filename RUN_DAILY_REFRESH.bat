@echo off
setlocal
cd /d "%~dp0"
py -3.12 --version >nul 2>&1 && set PY_CMD=py -3.12 || set PY_CMD=python
%PY_CMD% -m src.autonomous.runner --mode daily_price_refresh --budget 5 --max-items 500
endlocal
