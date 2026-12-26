param(
    [switch]$Silent,
    [switch]$RemoveData
)

$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$errors = New-Object System.Collections.Generic.List[string]

function Remove-SafeItem([string]$Path, [switch]$Recurse) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    try {
        Remove-Item -LiteralPath $Path -Recurse:$Recurse -Force -ErrorAction Stop
    } catch {
        $msg = "Failed to remove '$Path': $($_.Exception.Message)"
        $errors.Add($msg)
        Write-Host "[ERROR] $msg" -ForegroundColor Red
    }
}

$uninstallExit = 0
try {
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
    $ansData = Read-Host "Keep your training database (data\), backups\, and settings (.env)? [Y/n]"
    $keepData = ([string]::IsNullOrWhiteSpace($ansData) -or $ansData -match "^[yY]")
}

# 1. Stop any running Uvicorn/Python processes launched from this install directory
Write-Host "[1/4] Checking for running AdaptRun processes..."
# Trailing backslash prevents matching sibling folders like "AdaptRun Engine 2"
$normDir = ([System.IO.Path]::GetFullPath($AppDir).TrimEnd('\') + '\').ToLowerInvariant()
Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction SilentlyContinue | ForEach-Object {
    if ($_.ProcessId -eq $PID) { return }
    $cmd = ([string]$_.CommandLine).ToLowerInvariant()
    $exe = ([string]$_.ExecutablePath).ToLowerInvariant()
    if ($exe.StartsWith($normDir) -or $cmd.Contains($normDir)) {
        try {
            Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop
        } catch {
            $msg = "Failed to stop process PID $($_.ProcessId): $($_.Exception.Message)"
            $errors.Add($msg)
            Write-Host "[ERROR] $msg" -ForegroundColor Red
        }
    }
}
Start-Sleep -Milliseconds 300

# 2. Remove shortcuts
Write-Host "[2/4] Removing Desktop, Start Menu, and Startup shortcuts..."
$DesktopLink = Join-Path ([Environment]::GetFolderPath("Desktop")) "AdaptRun Engine.lnk"
Remove-SafeItem -Path $DesktopLink

$StartMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "AdaptRun Engine"
Remove-SafeItem -Path $StartMenuDir -Recurse

$StartupLink = Join-Path ([Environment]::GetFolderPath("Startup")) "AdaptRun Engine.lnk"
Remove-SafeItem -Path $StartupLink

# 3. Remove Add/Remove Programs registration
Write-Host "[3/4] Removing Windows Apps registration..."
$RegPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AdaptRunEngine"
if (Test-Path -LiteralPath $RegPath) {
    try {
        Remove-Item -Path $RegPath -Recurse -Force -ErrorAction Stop
    } catch {
        $msg = "Failed to remove registry key '$RegPath': $($_.Exception.Message)"
        $errors.Add($msg)
        Write-Host "[ERROR] $msg" -ForegroundColor Red
    }
}

# 4. Remove application files
Write-Host "[4/4] Cleaning application files..."
$preserve = if ($keepData) { @("data", ".env", "backups") } else { @() }
Get-ChildItem -LiteralPath $AppDir -Force | ForEach-Object {
    if ($preserve -contains $_.Name) { return }
    if ($keepData -and ($_.Name -like "adaptrun.db*")) { return }
    if ($_.Name -eq "uninstall-windows.ps1" -or $_.Name -eq "uninstall-windows.bat") { return }
    Remove-SafeItem -Path $_.FullName -Recurse:$($_.PSIsContainer)
}

Write-Host ""
if ($errors.Count -gt 0) {
    $uninstallExit = 1
    Write-Host "Uninstall completed with $($errors.Count) error(s). Review the messages above." -ForegroundColor Red
} elseif ($keepData) {
    Write-Host "AdaptRun Engine uninstalled. Your data\, backups\, and .env were preserved in: $AppDir" -ForegroundColor Green
} else {
    # Schedule removal of the uninstaller scripts and $AppDir after this process exits
    Set-Location ([System.IO.Path]::GetTempPath())
    $safeDir = $AppDir.TrimEnd('\')
    Start-Process -FilePath "cmd.exe" -ArgumentList @("/c", "ping -n 2 127.0.0.1 >nul & rmdir /s /q `"$safeDir`"") -WindowStyle Hidden
    Write-Host "AdaptRun Engine uninstalled cleanly (removing $safeDir)." -ForegroundColor Green
}
} catch {
    $uninstallExit = 1
    Write-Host ""
    Write-Host "[ERROR] $($_.Exception.Message)" -ForegroundColor Red
} finally {
    if (-not $Silent) {
        Read-Host "Press Enter to close" | Out-Null
    }
}
if ($uninstallExit -ne 0) { exit $uninstallExit }
