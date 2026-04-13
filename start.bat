@echo off
setlocal
echo.
echo   InstaFlow v2 - Official Instagram Graph API
echo   Zero ban risk. Powered by Meta official API.
echo   ================================================
echo.
cd /d "%~dp0backend"
if exist ".venv\Scripts\activate.bat" (
    call .venv\Scripts\activate.bat >nul 2>&1
    python -c "import fastapi,uvicorn,httpx" >nul 2>&1
    if errorlevel 1 (rmdir /s /q .venv)
)
if not exist ".venv" (
    echo   Setting up environment...
    python -m venv .venv
    if errorlevel 1 (echo   ERROR: Install Python from python.org & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
if errorlevel 1 (echo   ERROR: Install failed & rmdir /s /q .venv & pause & exit /b 1)
echo.
echo   Dashboard: http://localhost:8000
echo   Webhook:   http://localhost:8000/webhook
echo   Keep this window open.
echo.
start "" http://localhost:8000
python main.py
if errorlevel 1 (echo. & echo   SERVER ERROR - see above & echo.)
pause
