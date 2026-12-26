$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AppDir

function Get-AdaptRunVersion([string]$Root) {
    $mainPy = Join-Path $Root "backend\main.py"
    if (Test-Path -LiteralPath $mainPy) {
        $content = Get-Content -LiteralPath $mainPy -Raw -ErrorAction SilentlyContinue
        if ($content -and $content -match 'version\s*=\s*"([^"]+)"') {
            return $Matches[1]
        }
    }
    return "5.13.0"
}

function Invoke-NativeQuiet([string]$FilePath, [string[]]$Arguments) {
    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $FilePath @Arguments 2>&1
        return [pscustomobject]@{
            ExitCode = $LASTEXITCODE
            Output   = ($out | ForEach-Object { [string]$_ })
        }
    } finally {
        $ErrorActionPreference = $prevEAP
    }
}

function Find-Python311Plus {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $r = Invoke-NativeQuiet "py" @("-3", "-c", "import sys; assert sys.version_info >= (3, 11); print(sys.executable)")
        if ($r.ExitCode -eq 0 -and $r.Output.Count -gt 0) {
            $exe = ($r.Output | Select-Object -Last 1).Trim()
            if ($exe -and (Test-Path -LiteralPath $exe)) { return $exe }
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $r = Invoke-NativeQuiet "python" @("-c", "import sys; assert sys.version_info >= (3, 11); print(sys.executable)")
        if ($r.ExitCode -eq 0 -and $r.Output.Count -gt 0) {
            $exe = ($r.Output | Select-Object -Last 1).Trim()
            if ($exe -and (Test-Path -LiteralPath $exe)) { return $exe }
        }
    }
    $localPyPattern = Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe"
    $hits = Get-ChildItem -Path $localPyPattern -ErrorAction SilentlyContinue | Sort-Object FullName -Descending
    foreach ($hit in $hits) {
        $r = Invoke-NativeQuiet $hit.FullName @("-c", "import sys; assert sys.version_info >= (3, 11)")
        if ($r.ExitCode -eq 0) { return $hit.FullName }
    }
    return $null
}

function Import-DotEnv([string]$EnvPath) {
    if (-not (Test-Path -LiteralPath $EnvPath)) { return }
    Get-Content -LiteralPath $EnvPath | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#")) { return }
        $idx = $line.IndexOf("=")
        if ($idx -lt 1) { return }
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1).Trim()
        if (($val.Length -ge 2) -and (
            ($val.StartsWith('"') -and $val.EndsWith('"')) -or
            ($val.StartsWith("'") -and $val.EndsWith("'"))
        )) {
            $val = $val.Substring(1, $val.Length - 2)
        }
        # Skip IANA TZ names (e.g. Africa/Johannesburg) that break MSVC CRT tzset on Windows.
        if ($key -eq "TZ" -and $val -match "/") { return }
        [Environment]::SetEnvironmentVariable($key, $val, "Process")
    }
}

$AppVersion = Get-AdaptRunVersion $AppDir
$Host.UI.RawUI.WindowTitle = "AdaptRun Engine v$AppVersion"

# Load optional .env before reading ADAPTRUN_PORT / ADAPTRUN_DB_PATH
Import-DotEnv (Join-Path $AppDir ".env")

$Port = 8000
if (-not [string]::IsNullOrWhiteSpace($env:ADAPTRUN_PORT)) {
    $parsedPort = 0
    if ([int]::TryParse($env:ADAPTRUN_PORT.Trim(), [ref]$parsedPort) -and $parsedPort -ge 1 -and $parsedPort -le 65535) {
        $Port = $parsedPort
    } else {
        Write-Host "[WARN] Invalid ADAPTRUN_PORT='$($env:ADAPTRUN_PORT)'; using default 8000." -ForegroundColor Yellow
    }
}
$LocalUrl = "http://127.0.0.1:$Port"

Write-Host "=================================================="
Write-Host "  AdaptRun Engine v$AppVersion - Windows Launcher"
Write-Host "=================================================="
Write-Host ""

# 0. If AdaptRun Engine is already running, just open the browser
try {
    $resp = Invoke-WebRequest -UseBasicParsing -Uri "$LocalUrl/manifest.json" -TimeoutSec 2
    if ($resp.StatusCode -eq 200) {
        Write-Host "AdaptRun Engine is already running at $LocalUrl"
        Write-Host "Opening dashboard in your default browser..."
        Start-Process $LocalUrl | Out-Null
        exit 0
    }
} catch {
    # Not running yet
}

$VenvDir = Join-Path $AppDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

# 1. Locate Python 3.11+ (required by Starlette 1.10+); recreate stale pre-3.11 .venv if present
if (Test-Path -LiteralPath $VenvPython) {
    $venvVer = Invoke-NativeQuiet $VenvPython @("-c", "import sys; assert sys.version_info >= (3, 11)")
    if ($venvVer.ExitCode -ne 0) {
        Write-Host "[!] Existing .venv uses Python < 3.11 (Starlette 1.10+ requires 3.11+). Recreating .venv..." -ForegroundColor Yellow
        Remove-Item -LiteralPath $VenvDir -Recurse -Force
    }
}
if (-not (Test-Path -LiteralPath $VenvPython)) {
    $PyExe = Find-Python311Plus
    if (-not $PyExe) {
        Write-Host "[ERROR] Python 3.11 or newer was not found (required for Starlette 1.10+)." -ForegroundColor Red
        Write-Host "Run Install-AdaptRun.bat to install Python 3.12 automatically,"
        Write-Host "or install Python 3.12 from https://www.python.org/downloads/windows/"
        Write-Host "(check 'Add python.exe to PATH' during installation), then retry."
        Read-Host "Press Enter to close" | Out-Null
        exit 1
    }

    # 2. Create isolated virtual environment on first run
    Write-Host "[1/3] Creating virtual environment (.venv)..."
    $venvRes = Invoke-NativeQuiet $PyExe @("-m", "venv", $VenvDir)
    if ($venvRes.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $VenvPython)) {
        Write-Host "[ERROR] Failed to create Python virtual environment." -ForegroundColor Red
        $venvRes.Output | ForEach-Object { Write-Host $_ }
        Read-Host "Press Enter to close" | Out-Null
        exit 1
    }
}

# 3. Install / sync Python dependencies when requirements.txt hash changes or imports fail
$ReqPath = Join-Path $AppDir "requirements.txt"
$ReqHash = (Get-FileHash -LiteralPath $ReqPath -Algorithm SHA256).Hash.ToLowerInvariant()
$SentinelPath = Join-Path $VenvDir ".deps_sha256"
$DepsOk = $false

if (Test-Path -LiteralPath $SentinelPath) {
    $savedHash = (Get-Content -LiteralPath $SentinelPath -Raw -ErrorAction SilentlyContinue)
    if ($savedHash -and $savedHash.Trim().ToLowerInvariant() -eq $ReqHash) {
        $impCheck = Invoke-NativeQuiet $VenvPython @("-c", "import fastapi, uvicorn, pydantic, python_multipart")
        if ($impCheck.ExitCode -eq 0) {
            $DepsOk = $true
        }
    }
}

if (-not $DepsOk) {
    Write-Host "[2/3] Installing Python dependencies (first run may take 30-60s)..."
    $null = Invoke-NativeQuiet $VenvPython @("-m", "pip", "install", "--upgrade", "pip")
    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $VenvPython -m pip install -r $ReqPath
        $pipExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEAP
    }
    if ($pipExit -ne 0) {
        Write-Host "[ERROR] Dependency installation failed. Check your internet connection and retry." -ForegroundColor Red
        Read-Host "Press Enter to close" | Out-Null
        exit 1
    }
    $impAfter = Invoke-NativeQuiet $VenvPython @("-c", "import fastapi, uvicorn, pydantic, python_multipart")
    if ($impAfter.ExitCode -ne 0) {
        Write-Host "[ERROR] Installed environment failed import check (fastapi/uvicorn/pydantic/python_multipart)." -ForegroundColor Red
        $impAfter.Output | ForEach-Object { Write-Host $_ }
        Read-Host "Press Enter to close" | Out-Null
        exit 1
    }
    Set-Content -LiteralPath $SentinelPath -Value $ReqHash -Encoding ASCII
}

# 4. Ensure local data directory & default DB path
$DataDir = Join-Path $AppDir "data"
if (-not (Test-Path -LiteralPath $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}
if ([string]::IsNullOrWhiteSpace($env:ADAPTRUN_DB_PATH)) {
    $env:ADAPTRUN_DB_PATH = Join-Path $DataDir "adaptrun.db"
}

Write-Host "[3/3] Starting AdaptRun Engine at $LocalUrl"
Write-Host "      Database: $($env:ADAPTRUN_DB_PATH)"
Write-Host "      Keep this window open while using AdaptRun. Press Ctrl+C to stop."
Write-Host ""

# Open browser automatically after 2 seconds
Start-Job -ScriptBlock {
    param($Url)
    Start-Sleep -Seconds 2
    Start-Process $Url | Out-Null
} -ArgumentList $LocalUrl | Out-Null

# Single worker guarantees one background scheduler thread and safe SQLite WAL access
& $VenvPython -m uvicorn backend.main:app --host 127.0.0.1 --port $Port --workers 1
$exitCode = $LASTEXITCODE
if ($exitCode -ne 0) {
    Write-Host ""
    Write-Host "[ERROR] AdaptRun Engine exited unexpectedly (code $exitCode). See messages above." -ForegroundColor Red
    Read-Host "Press Enter to close" | Out-Null
    exit $exitCode
}
