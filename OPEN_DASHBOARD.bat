@echo off
setlocal
cd /d "%~dp0"
echo === Launching Ecommerce Market Intelligence Dashboard ===

py -3.12 --version >nul 2>&1
if %errorlevel%==0 (
    set PY_CMD=py -3.12
) else (
    set PY_CMD=python
)

netstat -ano | findstr ":8501 " | findstr "LISTENING" >nul 2>&1
if %errorlevel%==0 (
    echo Dashboard already listening on http://localhost:8501
    start "" "http://localhost:8501"
    exit /b 0
)

echo Starting detached Streamlit server on http://localhost:8501 ...
start "Ecommerce Market Intelligence" cmd /k "%PY_CMD% -m streamlit run app/dashboard.py --server.port 8501 --server.headless true"
ping -n 5 127.0.0.1 >nul
start "" "http://localhost:8501"
endlocal
