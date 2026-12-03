@echo off
setlocal EnableExtensions

cd /d "%~dp0"
set "PORT=8000"
title AdaptRun Engine v5.10.0

echo ==================================================
echo   AdaptRun Engine v5.10.0 - Windows Launcher
echo ==================================================
echo.

REM 0. If AdaptRun Engine is already running on localhost:8000, just open the browser
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:%PORT%/api/health' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
if %ERRORLEVEL%==0 (
    echo AdaptRun Engine is already running at http://127.0.0.1:%PORT%
    echo Opening dashboard in your default browser...
    start "" "http://127.0.0.1:%PORT%"
    exit /b 0
)

REM 1. Locate Python 3.10+ (prefer py -3, fallback to python, then per-user Python folder)
set "PY_CMD="
where py >nul 2>&1
if %ERRORLEVEL%==0 (
    py -3 -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
    if %ERRORLEVEL%==0 set "PY_CMD=py -3"
)
if not defined PY_CMD (
    where python >nul 2>&1
    if %ERRORLEVEL%==0 (
        python -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
        if %ERRORLEVEL%==0 set "PY_CMD=python"
    )
)
if not defined PY_CMD (
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
        if exist "%%~fD\python.exe" (
            "%%~fD\python.exe" -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
            if %ERRORLEVEL%==0 if not defined PY_CMD set "PY_CMD=^"%%~fD\python.exe^""
        )
    )
)
if not defined PY_CMD (
    if not exist ".venv\Scripts\python.exe" (
        echo [ERROR] Python 3.10 or newer was not found.
        echo Run Install-AdaptRun.bat to install Python 3.12 automatically,
        echo or install Python 3.12 from https://www.python.org/downloads/windows/
        echo ^(check "Add python.exe to PATH" during installation^), then retry.
        echo.
        pause
        exit /b 1
    )
)

REM 2. Create isolated virtual environment on first run
if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating virtual environment ^(.venv^)...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create Python virtual environment.
        pause
        exit /b 1
    )
)

REM 3. Install / sync Python dependencies when needed
set "DEPS_OK=0"
if exist ".venv\.deps_v5100" (
    ".venv\Scripts\python.exe" -c "import fastapi, uvicorn, pydantic, multipart" >nul 2>&1
    if %ERRORLEVEL%==0 set "DEPS_OK=1"
)
if "%DEPS_OK%"=="0" (
    echo [2/3] Installing Python dependencies ^(first run may take 30-60s^)...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Dependency installation failed. Check your internet connection and retry.
        pause
        exit /b 1
    )
    echo ok > ".venv\.deps_v5100"
)

REM 4. Load optional .env file (skipping blank lines and # comments)
if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
        if not "%%~A"=="" (
            set "%%~A=%%~B"
        )
    )
)

REM 5. Ensure local data directory & default DB path
if not exist "data" mkdir "data"
if not defined ADAPTRUN_DB_PATH set "ADAPTRUN_DB_PATH=%~dp0data\adaptrun.db"

echo [3/3] Starting AdaptRun Engine at http://127.0.0.1:%PORT%
echo       Database: %ADAPTRUN_DB_PATH%
echo       Keep this window open while using AdaptRun. Press Ctrl+C to stop.
echo.

REM Open browser automatically after 2 seconds
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:%PORT%"

REM Single worker guarantees one background scheduler thread and safe SQLite WAL access
".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port %PORT% --workers 1
if errorlevel 1 (
    echo.
    echo [ERROR] AdaptRun Engine exited unexpectedly. See messages above.
    pause
    exit /b 1
)
endlocal
