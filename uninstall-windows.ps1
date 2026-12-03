param(
    [switch]$Silent,
    [switch]$RemoveData
)

$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "==========================================================" -ForegroundColor Yellow
Write-Host "  AdaptRun Engine - Windows Uninstaller" -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Yellow
Write-Host ""
Write-Host "Install folder: $AppDir"

if (-not $Silent) {
    $confirm = Read-Host "Remove AdaptRun Engine shortcuts and application files? [y/N]"
    if ($confirm -notmatch "^[yY]") {
        Write-Host "Uninstall cancelled."
        exit 0
    }
}

$keepData = -not $RemoveData.IsPresent
if (-not $Silent -and -not $RemoveData.IsPresent) {
    $ansData = Read-Host "Keep your training database (data\) and settings (.env)? [Y/n]"
    $keepData = ([string]::IsNullOrWhiteSpace($ansData) -or $ansData -match "^[yY]")
}

# 1. Stop any running Uvicorn/Python processes launched from this install directory
Write-Host "[1/4] Checking for running AdaptRun processes..."
$normDir = $AppDir.ToLowerInvariant()
Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction SilentlyContinue | ForEach-Object {
    $cmd = [string]($_.CommandLine)
    $exe = [string]($_.ExecutablePath)
    if (($cmd.ToLowerInvariant().Contains($normDir)) -or ($exe.ToLowerInvariant().StartsWith($normDir))) {
        try { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } catch {}
    }
}

# 2. Remove shortcuts
Write-Host "[2/4] Removing Desktop, Start Menu, and Startup shortcuts..."
$DesktopLink = Join-Path ([Environment]::GetFolderPath("Desktop")) "AdaptRun Engine.lnk"
if (Test-Path -LiteralPath $DesktopLink) { Remove-Item -LiteralPath $DesktopLink -Force -ErrorAction SilentlyContinue }

$StartMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "AdaptRun Engine"
if (Test-Path -LiteralPath $StartMenuDir) { Remove-Item -LiteralPath $StartMenuDir -Recurse -Force -ErrorAction SilentlyContinue }

$StartupLink = Join-Path ([Environment]::GetFolderPath("Startup")) "AdaptRun Engine.lnk"
if (Test-Path -LiteralPath $StartupLink) { Remove-Item -LiteralPath $StartupLink -Force -ErrorAction SilentlyContinue }

# 3. Remove Add/Remove Programs registration
Write-Host "[3/4] Removing Windows Apps registration..."
$RegPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AdaptRunEngine"
if (Test-Path -LiteralPath $RegPath) {
    Remove-Item -Path $RegPath -Recurse -Force -ErrorAction SilentlyContinue
}

# 4. Remove application files
Write-Host "[4/4] Cleaning application files..."
$preserve = if ($keepData) { @("data", ".env") } else { @() }
Get-ChildItem -LiteralPath $AppDir -Force | ForEach-Object {
    if ($preserve -contains $_.Name) { return }
    if ($keepData -and ($_.Name -like "adaptrun.db*")) { return }
    if ($_.Name -eq "uninstall-windows.ps1" -or $_.Name -eq "uninstall-windows.bat") { return }
    Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host ""
if ($keepData) {
    Write-Host "AdaptRun Engine uninstalled. Your data\ and .env were preserved in: $AppDir" -ForegroundColor Green
} else {
    Write-Host "AdaptRun Engine uninstalled cleanly." -ForegroundColor Green
}
