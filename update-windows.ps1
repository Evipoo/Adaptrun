param(
    [string]$Branch = "main",
    [string]$RepoUrl = "",
    [string]$ZipFile = ""
)

$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AppDir

$PrimaryRepo = if (-not [string]::IsNullOrWhiteSpace($RepoUrl)) {
    $RepoUrl
} elseif (-not [string]::IsNullOrWhiteSpace($env:ADAPTRUN_GIT_REPO)) {
    $env:ADAPTRUN_GIT_REPO
} else {
    "https://github.com/Evipoo/Adaptrun.git"
}
$FallbackRepo = "git@github.com:Evipoo/Adaptrun.git"

$GitCmd = Get-Command git -ErrorAction SilentlyContinue
$TmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("adaptrun-update-" + [System.Guid]::NewGuid().ToString("N"))

try {
    if (-not $ZipFile -and $GitCmd) {
        if (Test-Path -LiteralPath (Join-Path $AppDir ".git")) {
            Write-Host "[1/3] Pulling latest AdaptRun changes from Git (origin/$Branch)..."
            & git diff --quiet
            $dirtyWork = ($LASTEXITCODE -ne 0)
            & git diff --cached --quiet
            $dirtyIndex = ($LASTEXITCODE -ne 0)
            if ($dirtyWork -or $dirtyIndex) {
                throw "Local tracked modifications detected in $AppDir. Commit or stash changes before updating."
            }
            & git fetch origin $Branch
            if ($LASTEXITCODE -ne 0) { throw "git fetch origin $Branch failed." }
            & git show-ref --verify --quiet "refs/heads/$Branch"
            if ($LASTEXITCODE -eq 0) {
                & git checkout $Branch
            } else {
                & git checkout -B $Branch "origin/$Branch"
            }
            if ($LASTEXITCODE -ne 0) { throw "git checkout $Branch failed." }
            & git pull --ff-only origin $Branch
            if ($LASTEXITCODE -ne 0) { throw "git pull --ff-only origin $Branch failed." }
            $rev = (& git rev-parse --short HEAD 2>$null | Select-Object -First 1)
            Write-Host "[2/3] Repository synced to commit $rev."
        } else {
            Write-Host "[1/3] Cloning latest Git revision ($Branch) from $PrimaryRepo (preserving .env, data\, and .venv\)..."
            New-Item -ItemType Directory -Path $TmpDir -Force | Out-Null
            $CloneDir = Join-Path $TmpDir "repo"
            & git clone --depth 1 --branch $Branch $PrimaryRepo $CloneDir
            if ($LASTEXITCODE -ne 0 -and $PrimaryRepo -ne $FallbackRepo) {
                Write-Host "Primary clone failed; retrying $FallbackRepo..." -ForegroundColor Yellow
                if (Test-Path -LiteralPath $CloneDir) { Remove-Item -LiteralPath $CloneDir -Recurse -Force }
                & git clone --depth 1 --branch $Branch $FallbackRepo $CloneDir
            }
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $CloneDir "backend"))) {
                throw "Git clone failed from $PrimaryRepo."
            }

            Write-Host "[2/3] Syncing application files..."
            $excludeNames = @(".env", "data", ".venv", "__pycache__", ".git")
            Get-ChildItem -LiteralPath $CloneDir -Force | ForEach-Object {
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
        }
    } else {
        if (-not $ZipFile) {
            Write-Host "[!] 'git' was not found on PATH. Tip: run 'winget install Git.Git' to enable automatic 1-click Git updates." -ForegroundColor Yellow
            Write-Host "Falling back to manual ZIP file selection..."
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

        New-Item -ItemType Directory -Path $TmpDir -Force | Out-Null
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
