# AdaptRun Engine v5.13.0 — Windows Edition

Self-contained Windows release with a zero-admin guided installer, Start Menu & Desktop shortcuts, Git/ZIP updater, and uninstaller. Each `.bat` file is a 1-line `powershell -File ... %*` shim wrapping its companion `.ps1` script.

## 1. Guided Installation (Recommended)
1. Extract `adaptrun-engine-v5.13.0-windows.zip` to a temporary folder (or Downloads).
2. Double-click **`Install-AdaptRun.bat`** (shim to `install-windows.ps1`).
3. Follow the prompts:
   - Automatically detects **Python 3.11+** (required for Starlette 1.10+; offers 1-click user-scope Python 3.12 install via `winget`).
   - Installs to `%LOCALAPPDATA%\AdaptRun Engine` by default (customizable; existing `data\`, `backups\`, `.env`, and `.venv\` are preserved on upgrades).
   - Creates an isolated `.venv` and installs FastAPI/Uvicorn dependencies from `requirements.txt`.
   - Creates a **Desktop** shortcut (`AdaptRun Engine`), **Start Menu** shortcuts (`AdaptRun Engine`, `Update AdaptRun`, `Uninstall AdaptRun`), optional **Windows Startup** auto-launch, and **Installed Apps** registration.

## 2. Portable Run (Without Running the Installer)
- Double-click **`start-windows.bat`** (shim to `start-windows.ps1`) directly inside the extracted folder. On first run it bootstraps `.venv` automatically, starts the single-worker Uvicorn server at `http://127.0.0.1:8000`, and opens your browser.
- The launcher probes `http://127.0.0.1:8000/manifest.json`: if `AdaptRun Engine` is already running, double-clicking the shortcut opens your dashboard immediately instead of failing with a port conflict.

## 3. Updating from Git (Default)
- Double-click **`update-windows.bat`** (shim to `update-windows.ps1`, or use **Start Menu -> AdaptRun Engine -> Update AdaptRun**) to fetch the latest changes from Git (`main` branch on `https://github.com/Evipoo/Adaptrun.git`). Your `.env`, `data\` SQLite database, `backups\`, and `.venv\` are preserved.
- Optional overrides: pass a branch name (`update-windows.bat feat/my-branch`), or pass `-ZipFile path\to\release.zip` for offline ZIP updates (also opens as automatic fallback if `git` is not installed).

## 4. Uninstalling
- Run **`uninstall-windows.bat`** (shim to `uninstall-windows.ps1`), use **Start Menu -> AdaptRun Engine -> Uninstall AdaptRun**, or uninstall from **Windows Settings -> Installed Apps**. You can choose whether to keep your `data\` folder and `.env`.
