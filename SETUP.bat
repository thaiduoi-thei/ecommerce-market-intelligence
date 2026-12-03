@echo off
setlocal
cd /d "%~dp0"
echo === Ecommerce Market Intelligence V1 Setup ===

py -3.12 --version >nul 2>&1
if %errorlevel%==0 (
    set PY_CMD=py -3.12
) else (
    set PY_CMD=python
)

if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
        echo Created .env from .env.example
    )
)

echo Installing dependencies using %PY_CMD%...
%PY_CMD% -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo Setup failed during pip install.
    exit /b 1
)

echo Setup complete.
endlocal
