@echo off
setlocal EnableExtensions
title AdaptRun Engine v5.10.0 - Git Updater

cd /d "%~dp0"
if "%~1"=="" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update-windows.ps1"
) else (
    echo "%~1" | findstr /i /r "\.zip\"$" >nul 2>&1
    if %ERRORLEVEL%==0 (
        powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update-windows.ps1" -ZipFile "%~1"
    ) else (
        powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update-windows.ps1" -Branch "%~1"
    )
)
if errorlevel 1 (
    echo.
    echo [ERROR] Update failed. See messages above.
    pause
    exit /b 1
)
echo.
pause
endlocal
