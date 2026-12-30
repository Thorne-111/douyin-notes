@echo off
cd /d "%~dp0"
setlocal

echo ==========================================
echo   douyin-notes CLI mode
echo   cwd: %CD%
echo ==========================================
echo.

echo [1/2] Checking Python ...
py -3 --version
if errorlevel 1 goto :no_python
echo [OK] Python found.
echo.

echo [2/2] Starting interactive CLI ...
echo.
py -3 scripts\interactive.py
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
echo CLI exited.
pause
endlocal
