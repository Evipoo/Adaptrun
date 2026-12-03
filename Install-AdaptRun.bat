@echo off
setlocal EnableExtensions
title AdaptRun Engine v5.10.0 - Windows Installer

cd /d "%~dp0"

where powershell >nul 2>&1
if not %ERRORLEVEL%==0 (
    echo [ERROR] Windows PowerShell was not found on this system.
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1"
if errorlevel 1 (
    echo.
    echo [ERROR] Installation did not complete. Review the messages above.
    pause
    exit /b 1
)
endlocal
