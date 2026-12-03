param(
    [string]$InstallDir = "",
    [switch]$Silent,
    [switch]$LaunchAfterInstall
)

$ErrorActionPreference = "Stop"
$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppName = "AdaptRun Engine"
$AppVersion = "5.10.0"
$DefaultDir = Join-Path $env:LOCALAPPDATA "AdaptRun Engine"

function Write-Banner {
    Write-Host "==========================================================" -ForegroundColor Green
    Write-Host "  AdaptRun Engine v$AppVersion - Guided Windows Installer" -ForegroundColor Green
    Write-Host "==========================================================" -ForegroundColor Green
    Write-Host ""
}

function Find-Python310Plus {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        try {
            & py -3 -c "import sys; assert sys.version_info >= (3, 10)" 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) {
                $exe = (& py -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1).Trim()
                if ($exe -and (Test-Path -LiteralPath $exe)) { return $exe }
            }
        } catch {}
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        try {
            & python -c "import sys; assert sys.version_info >= (3, 10)" 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) {
                $exe = (& python -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1).Trim()
                if ($exe -and (Test-Path -LiteralPath $exe)) { return $exe }
            }
        } catch {}
    }
    $localPyPattern = Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe"
    $hits = Get-ChildItem -Path $localPyPattern -ErrorAction SilentlyContinue | Sort-Object FullName -Descending
    foreach ($hit in $hits) {
        try {
            & $hit.FullName -c "import sys; assert sys.version_info >= (3, 10)" 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) { return $hit.FullName }
        } catch {}
    }
    return $null
}

function Normalize-FullPath([string]$p) {
    return [System.IO.Path]::GetFullPath($p.Trim().Trim('"')).TrimEnd('\')
}

Write-Banner

# 1. Check / install Python 3.10+
$PyExe = Find-Python310Plus
if (-not $PyExe) {
    Write-Host "[!] Python 3.10 or newer was not detected." -ForegroundColor Yellow
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        $doInstallPy = if ($Silent) { "Y" } else { Read-Host "Install Python 3.12 automatically via winget (no admin required)? [Y/n]" }
        if ([string]::IsNullOrWhiteSpace($doInstallPy) -or $doInstallPy -match "^[yY]") {
            Write-Host "Installing Python 3.12 via winget..."
            & winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
            $PyExe = Find-Python310Plus
        }
    }
    if (-not $PyExe) {
        Write-Host ""
        Write-Host "[ERROR] Python 3.10+ is required." -ForegroundColor Red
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
        Write-Host "Choose an installation folder (existing .env, data\, and .venv\ are preserved)."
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
    $skipNames = @(".env", "data", ".venv", "__pycache__", ".git")
    Get-ChildItem -LiteralPath $SourceDir -Force | ForEach-Object {
        if ($skipNames -contains $_.Name) { return }
        if ($_.Name -like "adaptrun.db*") { return }
        $dest = Join-Path $InstallDir $_.Name
        if ($_.PSIsContainer) {
            if (Test-Path -LiteralPath $dest) {
                Remove-Item -LiteralPath $dest -Recurse -Force
            }
            Copy-Item -LiteralPath $_.FullName -Destination $dest -Recurse -Force
        } else {
            Copy-Item -LiteralPath $_.FullName -Destination $dest -Force
        }
    }
}

# 4. Create isolated .venv and install Python dependencies
$VenvPython = Join-Path $InstallDir ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $VenvPython)) {
    Write-Host "[3/6] Creating isolated Python virtual environment (.venv)..."
    & $PyExe -m venv (Join-Path $InstallDir ".venv")
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $VenvPython)) {
        throw "Failed to create virtual environment at $InstallDir\.venv"
    }
} else {
    Write-Host "[3/6] Reusing existing virtual environment (.venv)..."
}

Write-Host "[4/6] Installing / updating AdaptRun dependencies..."
& $VenvPython -m pip install --upgrade pip >$null 2>&1
& $VenvPython -m pip install -r (Join-Path $InstallDir "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Dependency installation failed. Check internet connectivity and retry."
}
& $VenvPython -c "import fastapi, uvicorn, pydantic, multipart" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "Installed environment failed core import verification (fastapi/uvicorn/pydantic/multipart)."
}
Set-Content -LiteralPath (Join-Path $InstallDir ".venv\.deps_v5100") -Value "ok" -Encoding ASCII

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
