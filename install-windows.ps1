param(
    [string]$InstallDir = "",
    [switch]$Silent,
    [switch]$LaunchAfterInstall
)

$ErrorActionPreference = "Stop"
$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppName = "AdaptRun Engine"
$DefaultDir = Join-Path $env:LOCALAPPDATA "AdaptRun Engine"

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
    # PowerShell 5.1 turns native stderr redirected with 2>&1 into terminating errors under Stop.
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

function Sync-Tree {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination,
        [switch]$Prune
    )
    $preserveNames = @(".env", "data", ".venv", "__pycache__", ".git", "backups")
    $srcItems = Get-ChildItem -LiteralPath $Source -Force
    $srcNames = @{}

    foreach ($item in $srcItems) {
        $srcNames[$item.Name] = $true
        if ($preserveNames -contains $item.Name) { continue }
        if ($item.Name -like "adaptrun.db*") { continue }
        $dest = Join-Path $Destination $item.Name
        if ($item.PSIsContainer) {
            if (Test-Path -LiteralPath $dest) {
                Remove-Item -LiteralPath $dest -Recurse -Force
            }
            Copy-Item -LiteralPath $item.FullName -Destination $dest -Recurse -Force
        } else {
            Copy-Item -LiteralPath $item.FullName -Destination $dest -Force
        }
    }

    if ($Prune) {
        Get-ChildItem -LiteralPath $Destination -Force | ForEach-Object {
            if ($preserveNames -contains $_.Name) { return }
            if ($_.Name -like "adaptrun.db*") { return }
            if (-not $srcNames.ContainsKey($_.Name)) {
                Remove-Item -LiteralPath $_.FullName -Recurse -Force
            }
        }
    }
}

$AppVersion = Get-AdaptRunVersion $SourceDir

function Write-Banner {
    Write-Host "==========================================================" -ForegroundColor Green
    Write-Host "  AdaptRun Engine v$AppVersion - Guided Windows Installer" -ForegroundColor Green
    Write-Host "==========================================================" -ForegroundColor Green
    Write-Host ""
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

function Normalize-FullPath([string]$p) {
    return [System.IO.Path]::GetFullPath($p.Trim().Trim('"')).TrimEnd('\')
}

$installExit = 0
try {
Write-Banner

# 1. Check / install Python 3.11+ (required for Starlette 1.10+)
$PyExe = Find-Python311Plus
if (-not $PyExe) {
    Write-Host "[!] Python 3.11 or newer was not detected (required for Starlette 1.10+)." -ForegroundColor Yellow
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        $doInstallPy = if ($Silent) { "Y" } else { Read-Host "Install Python 3.12 automatically via winget (no admin required)? [Y/n]" }
        if ([string]::IsNullOrWhiteSpace($doInstallPy) -or $doInstallPy -match "^[yY]") {
            Write-Host "Installing Python 3.12 via winget..."
            $prevEAP = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                & winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
            } finally {
                $ErrorActionPreference = $prevEAP
            }
            $PyExe = Find-Python311Plus
        }
    }
    if (-not $PyExe) {
        Write-Host ""
        Write-Host "[ERROR] Python 3.11+ is required (Starlette 1.10+)." -ForegroundColor Red
        Write-Host "Download Python 3.12 from: https://www.python.org/downloads/windows/"
        Write-Host "During setup, check 'Add python.exe to PATH', then run Install-AdaptRun.bat again."
        exit 1
    }
}
Write-Host "[1/6] Using Python: $PyExe"

# 2. Choose installation directory
if ([string]::IsNullOrWhiteSpace($InstallDir)) {
    if ($Silent) {
        $InstallDir = $DefaultDir
    } else {
        Write-Host ""
        Write-Host "Choose an installation folder (existing .env, data\, backups\, and .venv\ are preserved)."
        $userInput = Read-Host "Install directory [$DefaultDir]"
        $InstallDir = if ([string]::IsNullOrWhiteSpace($userInput)) { $DefaultDir } else { $userInput }
    }
}
$InstallNorm = Normalize-FullPath $InstallDir
$SourceNorm = Normalize-FullPath $SourceDir
$InstallDir = $InstallNorm

# 3. Copy files cleanly unless installing in-place
Write-Host "[2/6] Installing files to: $InstallDir"
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $InstallDir "data") -Force | Out-Null

if ($InstallNorm -ine $SourceNorm) {
    Sync-Tree -Source $SourceDir -Destination $InstallDir
}

# 4. Create isolated .venv and install Python dependencies
$VenvPython = Join-Path $InstallDir ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $VenvPython) {
    $venvVer = Invoke-NativeQuiet $VenvPython @("-c", "import sys; assert sys.version_info >= (3, 11)")
    if ($venvVer.ExitCode -ne 0) {
        Write-Host "[3/6] Existing .venv uses Python < 3.11; recreating with $PyExe..." -ForegroundColor Yellow
        Remove-Item -LiteralPath (Join-Path $InstallDir ".venv") -Recurse -Force
    }
}
if (-not (Test-Path -LiteralPath $VenvPython)) {
    Write-Host "[3/6] Creating isolated Python virtual environment (.venv)..."
    $venvRes = Invoke-NativeQuiet $PyExe @("-m", "venv", (Join-Path $InstallDir ".venv"))
    if ($venvRes.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $VenvPython)) {
        $details = ($venvRes.Output -join "`n")
        throw "Failed to create virtual environment at $InstallDir\.venv`n$details"
    }
} else {
    Write-Host "[3/6] Reusing existing virtual environment (.venv)..."
}

Write-Host "[4/6] Installing / updating AdaptRun dependencies..."
$ReqPath = Join-Path $InstallDir "requirements.txt"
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
    throw "Dependency installation failed (exit code $pipExit). Check internet connectivity and retry."
}
$impCheck = Invoke-NativeQuiet $VenvPython @("-c", "import fastapi, uvicorn, pydantic, python_multipart")
if ($impCheck.ExitCode -ne 0) {
    throw "Installed environment failed core import verification (fastapi/uvicorn/pydantic/python_multipart)."
}
$ReqHash = (Get-FileHash -LiteralPath $ReqPath -Algorithm SHA256).Hash.ToLowerInvariant()
Set-Content -LiteralPath (Join-Path $InstallDir ".venv\.deps_sha256") -Value $ReqHash -Encoding ASCII

# 5. Create Desktop & Start Menu shortcuts + Register Add/Remove Programs
Write-Host "[5/6] Creating shortcuts and registering AdaptRun Engine..."
& (Join-Path $InstallDir "install-windows-shortcut.ps1")

$RegPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AdaptRunEngine"
New-Item -Path $RegPath -Force | Out-Null
New-ItemProperty -Path $RegPath -Name "DisplayName" -Value "$AppName" -PropertyType String -Force | Out-Null
New-ItemProperty -Path $RegPath -Name "DisplayVersion" -Value "$AppVersion" -PropertyType String -Force | Out-Null
New-ItemProperty -Path $RegPath -Name "Publisher" -Value "AdaptRun" -PropertyType String -Force | Out-Null
New-ItemProperty -Path $RegPath -Name "InstallLocation" -Value "$InstallDir" -PropertyType String -Force | Out-Null
New-ItemProperty -Path $RegPath -Name "UninstallString" -Value "`"$InstallDir\uninstall-windows.bat`"" -PropertyType String -Force | Out-Null
New-ItemProperty -Path $RegPath -Name "NoModify" -Value 1 -PropertyType DWord -Force | Out-Null
New-ItemProperty -Path $RegPath -Name "NoRepair" -Value 1 -PropertyType DWord -Force | Out-Null

# Optional Windows Startup shortcut
$StartupLink = Join-Path ([Environment]::GetFolderPath("Startup")) "AdaptRun Engine.lnk"
if (-not $Silent) {
    $ansStartup = Read-Host "Launch AdaptRun Engine automatically when signing in to Windows? [y/N]"
    if ($ansStartup -match "^[yY]") {
        $Wsh = New-Object -ComObject WScript.Shell
        $sc = $Wsh.CreateShortcut($StartupLink)
        $sc.TargetPath = Join-Path $InstallDir "start-windows.bat"
        $sc.WorkingDirectory = $InstallDir
        $sc.Description = "Auto-start AdaptRun Engine v$AppVersion"
        $sc.WindowStyle = 7
        $sc.Save()
        Write-Host "Added Windows sign-in Startup shortcut." -ForegroundColor Green
    }
}

Write-Host "[6/6] AdaptRun Engine v$AppVersion installed successfully!" -ForegroundColor Green
Write-Host "      Install path : $InstallDir"
Write-Host "      Data folder  : $InstallDir\data"
Write-Host "      Desktop icon : AdaptRun Engine"
Write-Host ""

$shouldLaunch = $LaunchAfterInstall.IsPresent
if (-not $Silent -and -not $shouldLaunch) {
    $ansLaunch = Read-Host "Start AdaptRun Engine now? [Y/n]"
    $shouldLaunch = ([string]::IsNullOrWhiteSpace($ansLaunch) -or $ansLaunch -match "^[yY]")
}
if ($shouldLaunch) {
    Start-Process -FilePath (Join-Path $InstallDir "start-windows.bat") -WorkingDirectory $InstallDir
}
} catch {
    $installExit = 1
    Write-Host ""
    Write-Host "[ERROR] $($_.Exception.Message)" -ForegroundColor Red
} finally {
    if ($installExit -ne 0 -and -not $Silent) {
        Read-Host "Press Enter to close" | Out-Null
    }
}
if ($installExit -ne 0) { exit $installExit }
