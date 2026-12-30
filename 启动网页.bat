@echo off
cd /d "%~dp0"
setlocal

echo ==========================================
echo   douyin-notes launcher
echo   cwd: %CD%
echo ==========================================
echo.

echo [1/4] Checking Python ...
py -3 --version
if errorlevel 1 goto :no_python
echo [OK] Python found.
echo.

REM ---------- 首次运行才装依赖 ----------
set "INIT_FLAG=%CD%\.initialized"
if exist "%INIT_FLAG%" goto :skip_install

echo [2/4] First run: installing Python deps (1-3 min) ...
py -3 -m pip install --upgrade pip
if errorlevel 1 echo [WARN] pip upgrade failed, continuing ...

py -3 -m pip install -r requirements.txt
if errorlevel 1 (
    echo [WARN] pip install deps failed, trying to start anyway ...
    echo   See error message above.
) else (
    echo [OK] Python deps installed
)
echo.

echo [3/4] First run: installing Playwright Chromium (~150MB) ...
py -3 -m playwright install chromium
if errorlevel 1 (
    echo [WARN] Chromium install failed. Audio fetch may not work.
    echo   Retry later: py -3 -m playwright install chromium
) else (
    echo [OK] Chromium ready
)
echo.

echo done > "%INIT_FLAG%"
goto :start_server

:skip_install
echo [2/4] Deps already installed (skip)
echo [3/4] Chromium already installed (skip)
echo.

:start_server
echo [4/4] Starting server at http://127.0.0.1:5178 ...
echo Browser will open automatically; close this window to stop.
echo.

start "" /b py -3 -c "import time, webbrowser; time.sleep(2); webbrowser.open('http://127.0.0.1:5178')"

py -3 -m api.app --host 127.0.0.1 --port 5178
goto :end

:no_python
echo.
echo [FAILED] Python not found.
echo Please install Python 3.10+ from https://www.python.org/downloads/
echo and tick "Add Python to PATH" during install.
echo.
pause
exit /b 1

:end
echo.
echo Server stopped.
pause
endlocal
