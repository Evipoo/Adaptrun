@echo off
setlocal EnableExtensions
title AdaptRun Engine - Uninstaller

cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall-windows.ps1"
if errorlevel 1 (
    echo.
    echo [ERROR] Uninstall encountered an issue. Review the messages above.
    pause
    exit /b 1
)
echo.
pause
endlocal
