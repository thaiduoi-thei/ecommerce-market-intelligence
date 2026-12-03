@echo off
setlocal
cd /d "%~dp0"
py -3.12 --version >nul 2>&1 && set PY_CMD=py -3.12 || set PY_CMD=python
%PY_CMD% -m src.autonomous.runner --mode weekly_discovery --budget 10 --max-items 250
%PY_CMD% -m src.autonomous.runner --mode weekly_shop_refresh --budget 6 --max-items 100
endlocal
