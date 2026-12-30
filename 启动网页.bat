@echo off
cd /d "%~dp0"

echo ==========================================
echo   douyin-notes launcher
echo   dir: %~dp0
echo ==========================================
echo.

echo [1/4] Checking Python ...
where py >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python launcher "py" not found.
    echo Please install Python 3.10+ from https://www.python.org/downloads/
    echo and tick "Add Python to PATH" during install.
    pause
    exit /b 1
)
py -3 --version
if errorlevel 1 (
    echo [ERROR] "py" exists but "py -3" failed.
    echo Please confirm Python 3.x is installed.
    pause
    exit /b 1
)
echo [OK] Python is ready
echo.

set "INIT_FLAG=%~dp0.initialized"
if not exist "%INIT_FLAG%" (
    echo [2/4] First run: installing Python deps (1-3 min) ...
    py -3 -m pip install --upgrade pip
    py -3 -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] pip install failed. Please check network and retry:
        echo   py -3 -m pip install -r requirements.txt
        pause
        exit /b 1
    )
    echo [OK] Python deps installed
    echo.

    echo [3/4] First run: installing Playwright Chromium (~150MB) ...
    py -3 -m playwright install chromium
    if errorlevel 1 (
        echo [WARN] Playwright Chromium install failed.
        echo You need it for audio fetch; retry later:
        echo   py -3 -m playwright install chromium
        echo Other features (view notes, LLM settings) still work.
    ) else (
        echo [OK] Chromium ready
    )
    echo.

    echo done > "%INIT_FLAG%"
) else (
    echo [2/4] Deps already installed (skip)
    echo [3/4] Chromium already installed (skip)
    echo.
)

echo [4/4] Starting server at http://127.0.0.1:5178 ...
echo Browser will open automatically; close this window to stop.
echo.

REM Open browser in background, 2s delay waiting for Flask
start "" /b py -3 -c "import time, webbrowser; time.sleep(2); webbrowser.open('http://127.0.0.1:5178')"

py -3 -m api.app --host 127.0.0.1 --port 5178

echo.
echo Server stopped.
pause
