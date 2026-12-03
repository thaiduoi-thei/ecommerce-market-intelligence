@echo off
setlocal
cd /d "%~dp0"
py -3.12 --version >nul 2>&1 && set PY_CMD=py -3.12 || set PY_CMD=python
%PY_CMD% -m src.autonomous.runner --mode watchlist_refresh --budget 3 --max-items 200
endlocal
