param(
    [string]$ZipFile = ""
)

$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AppDir

if (-not $ZipFile) {
    Add-Type -AssemblyName System.Windows.Forms
    $dlg = New-Object System.Windows.Forms.OpenFileDialog
    $dlg.Title = "Select AdaptRun Update ZIP"
    $dlg.Filter = "ZIP archives (*.zip)|*.zip"
    $dlg.InitialDirectory = Join-Path $env:USERPROFILE "Downloads"
    if ($dlg.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
        Write-Host "Update cancelled."
        exit 0
    }
    $ZipFile = $dlg.FileName
}

if (-not (Test-Path -LiteralPath $ZipFile)) {
    throw "ZIP file not found: $ZipFile"
}

$TmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("adaptrun-update-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $TmpDir | Out-Null

try {
    Write-Host "[1/3] Extracting $(Split-Path -Leaf $ZipFile) (preserving .env, data\, and .venv\)..."
    Expand-Archive -LiteralPath $ZipFile -DestinationPath $TmpDir -Force

    $SrcDir = Join-Path $TmpDir "adaptrun-engine"
    if (-not (Test-Path -LiteralPath (Join-Path $SrcDir "backend"))) {
        $backendHit = Get-ChildItem -Path $TmpDir -Directory -Recurse -Depth 2 | Where-Object { $_.Name -eq "backend" } | Select-Object -First 1
        if (-not $backendHit) {
            throw "Could not locate AdaptRun project root inside $ZipFile"
        }
        $SrcDir = $backendHit.Parent.FullName
    }

    Write-Host "[2/3] Syncing application files..."
    $excludeNames = @(".env", "data", ".venv", "__pycache__", ".git")
    Get-ChildItem -LiteralPath $SrcDir -Force | ForEach-Object {
        if ($excludeNames -contains $_.Name) { return }
        if ($_.Name -like "adaptrun.db*") { return }
        $dest = Join-Path $AppDir $_.Name
        if ($_.PSIsContainer) {
            if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
            Copy-Item -LiteralPath $_.FullName -Destination $dest -Recurse -Force
        } else {
            Copy-Item -LiteralPath $_.FullName -Destination $dest -Force
        }
    }

    if (Test-Path -LiteralPath (Join-Path $AppDir ".venv\Scripts\python.exe")) {
        Write-Host "[3/3] Refreshing Python dependencies..."
        & (Join-Path $AppDir ".venv\Scripts\python.exe") -m pip install -r (Join-Path $AppDir "requirements.txt")
        if ($LASTEXITCODE -eq 0) {
            Set-Content -LiteralPath (Join-Path $AppDir ".venv\.deps_v5100") -Value "ok" -Encoding ASCII
        }
    }

    Write-Host ""
    Write-Host "Update complete! Double-click start-windows.bat or the Desktop shortcut to launch AdaptRun Engine." -ForegroundColor Green
} finally {
    if (Test-Path -LiteralPath $TmpDir) {
        Remove-Item -LiteralPath $TmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
