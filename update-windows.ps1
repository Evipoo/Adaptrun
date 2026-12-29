param(
    [Parameter(Position = 0)][string]$Target = "",
    [string]$Branch = "main",
    [string]$RepoUrl = "",
    [string]$ZipFile = "",
    [switch]$Silent
)

$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not [string]::IsNullOrWhiteSpace($Target)) {
    if ($Target -match '\.zip$') {
        if (-not $ZipFile) { $ZipFile = $Target }
    } elseif ($Branch -eq "main") {
        $Branch = $Target
    }
}

# Resolve relative ZIP path against PowerShell $PWD before changing directory
if (-not [string]::IsNullOrWhiteSpace($ZipFile)) {
    $ZipFile = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ZipFile)
}

Set-Location $AppDir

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

function Stop-RunBugProcesses([string]$InstallDir) {
    # Trailing backslash prevents matching sibling folders like "RunBug Engine 2"
    $normDir = ([System.IO.Path]::GetFullPath($InstallDir).TrimEnd('\') + '\').ToLowerInvariant()
    $selfPid = $PID
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.ProcessId -eq $selfPid) { return }
        $cmd = ([string]$_.CommandLine).ToLowerInvariant()
        $exe = ([string]$_.ExecutablePath).ToLowerInvariant()
        if ($exe.StartsWith($normDir) -or $cmd.Contains($normDir)) {
            Write-Host "Stopping running RunBug process (PID $($_.ProcessId))..."
            try {
                Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop
            } catch {
                Write-Host "[WARN] Could not stop PID $($_.ProcessId): $($_.Exception.Message)" -ForegroundColor Yellow
            }
        }
    }
    Start-Sleep -Milliseconds 500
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
        if ($item.Name -like "runbug.db*" -or $item.Name -like "adaptrun.db*") { continue }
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
            if ($_.Name -like "runbug.db*" -or $_.Name -like "adaptrun.db*") { return }
            if (-not $srcNames.ContainsKey($_.Name)) {
                Write-Host "Pruning removed item: $($_.Name)"
                Remove-Item -LiteralPath $_.FullName -Recurse -Force
            }
        }
    }
}

$PrimaryRepo = if (-not [string]::IsNullOrWhiteSpace($RepoUrl)) {
    $RepoUrl
} elseif (-not [string]::IsNullOrWhiteSpace($env:RUNBUG_GIT_REPO)) {
    $env:RUNBUG_GIT_REPO
} else {
    "https://github.com/Evipoo/Adaptrun.git"
}
$FallbackRepo = "git@github.com:Evipoo/Adaptrun.git"

$AppVersion = Get-RunBugVersion $AppDir
$Host.UI.RawUI.WindowTitle = "RunBug Engine v$AppVersion - Updater"

$GitCmd = Get-Command git -ErrorAction SilentlyContinue
$TmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("runbug-update-" + [System.Guid]::NewGuid().ToString("N"))

$updateExit = 0
try {
    Stop-RunBugProcesses -InstallDir $AppDir

    if (-not $ZipFile -and $GitCmd) {
        if (Test-Path -LiteralPath (Join-Path $AppDir ".git")) {
            Write-Host "[1/3] Pulling latest RunBug changes from Git (origin/$Branch)..."
            $prevEAP = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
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
            } finally {
                $ErrorActionPreference = $prevEAP
            }
            Write-Host "[2/3] Repository synced to commit $rev."
        } else {
            Write-Host "[1/3] Cloning latest Git revision ($Branch) from $PrimaryRepo (preserving .env, data\, backups\, and .venv\)..."
            New-Item -ItemType Directory -Path $TmpDir -Force | Out-Null
            $CloneDir = Join-Path $TmpDir "repo"
            $prevEAP = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                & git clone --depth 1 --branch $Branch $PrimaryRepo $CloneDir
                if ($LASTEXITCODE -ne 0 -and $PrimaryRepo -ne $FallbackRepo) {
                    Write-Host "Primary clone failed; retrying $FallbackRepo..." -ForegroundColor Yellow
                    if (Test-Path -LiteralPath $CloneDir) { Remove-Item -LiteralPath $CloneDir -Recurse -Force }
                    & git clone --depth 1 --branch $Branch $FallbackRepo $CloneDir
                }
                $cloneExit = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $prevEAP
            }
            if ($cloneExit -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $CloneDir "backend"))) {
                throw "Git clone failed from $PrimaryRepo."
            }

            Write-Host "[2/3] Syncing application files..."
            Sync-Tree -Source $CloneDir -Destination $AppDir -Prune
        }
    } else {
        if (-not $ZipFile) {
            Write-Host "[!] 'git' was not found on PATH. Tip: run 'winget install Git.Git' to enable automatic 1-click Git updates." -ForegroundColor Yellow
            Write-Host "Falling back to manual ZIP file selection..."
            Add-Type -AssemblyName System.Windows.Forms
            $dlg = New-Object System.Windows.Forms.OpenFileDialog
            $dlg.Title = "Select RunBug Update ZIP"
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
        Write-Host "[1/3] Extracting $(Split-Path -Leaf $ZipFile) (preserving .env, data\, backups\, and .venv\)..."
        Expand-Archive -LiteralPath $ZipFile -DestinationPath $TmpDir -Force

        $SrcDir = Join-Path $TmpDir "runbug-engine"
        if (-not (Test-Path -LiteralPath (Join-Path $SrcDir "backend"))) {
            $backendHit = Get-ChildItem -Path $TmpDir -Directory -Recurse -Depth 2 | Where-Object { $_.Name -eq "backend" } | Select-Object -First 1
            if (-not $backendHit) {
                throw "Could not locate RunBug project root inside $ZipFile"
            }
            $SrcDir = $backendHit.Parent.FullName
        }

        Write-Host "[2/3] Syncing application files..."
        Sync-Tree -Source $SrcDir -Destination $AppDir -Prune
    }

    $VenvPython = Join-Path $AppDir ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $VenvPython) {
        $ReqPath = Join-Path $AppDir "requirements.txt"
        Write-Host "[3/3] Refreshing Python dependencies..."
        $prevEAP = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & $VenvPython -m pip install -r $ReqPath
            $pipExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEAP
        }
        if ($pipExit -ne 0) {
            throw "pip install failed with exit code $pipExit."
        }
        $impCheck = Invoke-NativeQuiet $VenvPython @("-c", "import fastapi, uvicorn, pydantic, python_multipart")
        if ($impCheck.ExitCode -ne 0) {
            throw "Dependency verification failed (fastapi/uvicorn/pydantic/python_multipart)."
        }
        $ReqHash = (Get-FileHash -LiteralPath $ReqPath -Algorithm SHA256).Hash.ToLowerInvariant()
        Set-Content -LiteralPath (Join-Path $AppDir ".venv\.deps_sha256") -Value $ReqHash -Encoding ASCII
    }

    Write-Host ""
    Write-Host "Update complete! Double-click start-windows.bat or the Desktop shortcut to launch RunBug Engine." -ForegroundColor Green
} catch {
    $updateExit = 1
    Write-Host ""
    Write-Host "[ERROR] $($_.Exception.Message)" -ForegroundColor Red
} finally {
    if (Test-Path -LiteralPath $TmpDir) {
        Remove-Item -LiteralPath $TmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (-not $Silent) {
        Read-Host "Press Enter to close" | Out-Null
    }
}
if ($updateExit -ne 0) { exit $updateExit }
