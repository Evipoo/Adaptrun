$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$StartTarget = Join-Path $AppDir "start-windows.bat"
$UpdateTarget = Join-Path $AppDir "update-windows.bat"
$UninstallTarget = Join-Path $AppDir "uninstall-windows.bat"

function Get-RunBugVersion([string]$Root) {
    $mainPy = Join-Path $Root "backend\main.py"
    if (Test-Path -LiteralPath $mainPy) {
        $content = Get-Content -LiteralPath $mainPy -Raw -ErrorAction SilentlyContinue
        if ($content -and $content -match 'version\s*=\s*"([^"]+)"') {
            return $Matches[1]
        }
    }
    return "5.13.0"
}

$AppVersion = Get-RunBugVersion $AppDir
$WshShell = New-Object -ComObject WScript.Shell

function New-AppShortcut([string]$Path, [string]$Target, [string]$Description) {
    $parent = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $sc = $WshShell.CreateShortcut($Path)
    $sc.TargetPath = $Target
    $sc.WorkingDirectory = $AppDir
    $sc.Description = $Description
    $sc.Save()
}

# Desktop shortcut
$Desktop = [Environment]::GetFolderPath("Desktop")
$DesktopShortcut = Join-Path $Desktop "RunBug Engine.lnk"
New-AppShortcut $DesktopShortcut $StartTarget "Launch RunBug Engine v$AppVersion"

# Start Menu folder & shortcuts
$StartMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "RunBug Engine"
New-AppShortcut (Join-Path $StartMenuDir "RunBug Engine.lnk") $StartTarget "Launch RunBug Engine v$AppVersion"
if (Test-Path -LiteralPath $UpdateTarget) {
    New-AppShortcut (Join-Path $StartMenuDir "Update RunBug.lnk") $UpdateTarget "Update RunBug Engine from Git"
}
if (Test-Path -LiteralPath $UninstallTarget) {
    New-AppShortcut (Join-Path $StartMenuDir "Uninstall RunBug.lnk") $UninstallTarget "Uninstall RunBug Engine"
}

Write-Host "Desktop shortcut created: $DesktopShortcut" -ForegroundColor Green
Write-Host "Start Menu shortcuts created: $StartMenuDir" -ForegroundColor Green
