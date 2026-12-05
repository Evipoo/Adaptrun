# AdaptRun Engine v5.11.0 — Windows Edition

Self-contained Windows release with a zero-admin guided installer, Start Menu & Desktop shortcuts, in-place Git updater, and uninstaller.

## 1. Guided Installation (Recommended)
1. Extract `adaptrun-engine-v5.11.0-windows.zip` to a temporary folder (or Downloads).
2. Double-click **`Install-AdaptRun.bat`**.
3. Follow the prompts:
   - Automatically detects Python 3.10+ (or offers 1-click user-scope Python 3.12 install via `winget`).
   - Installs to `%LOCALAPPDATA%\AdaptRun Engine` by default (customizable; existing `data\`, `.env`, and `.venv\` are preserved on upgrades).
   - Creates an isolated `.venv` and installs FastAPI/Uvicorn dependencies.
   - Creates a **Desktop** shortcut (`AdaptRun Engine`), **Start Menu** shortcuts (`AdaptRun Engine`, `Update AdaptRun`, `Uninstall AdaptRun`), optional **Windows Startup** auto-launch, and **Installed Apps** registration.

## 2. Portable Run (Without Running the Installer)
- Double-click **`start-windows.bat`** directly inside the extracted folder. On first run it bootstraps `.venv` automatically, starts the single-worker Uvicorn server at `http://127.0.0.1:8000`, and opens your browser.
- If `AdaptRun Engine` is already running on `http://127.0.0.1:8000`, double-clicking the shortcut opens your dashboard immediately instead of failing with a port conflict.

## 3. Updating from Git (Default)
- Double-click **`update-windows.bat`** (or use **Start Menu -> AdaptRun Engine -> Update AdaptRun**) to pull the latest changes automatically from Git (`main` branch on `https://github.com/Evipoo/Adaptrun.git`). Your `.env`, `data\` SQLite database, and `.venv\` are preserved.
- Optional overrides: pass a branch name (`update-windows.bat feat/my-branch`), pass `-ZipFile path\to\release.zip` for offline ZIP updates (also opens as automatic fallback if `git` is not installed).

## 4. Uninstalling
- Run **`uninstall-windows.bat`**, use **Start Menu -> AdaptRun Engine -> Uninstall AdaptRun**, or uninstall from **Windows Settings -> Installed Apps**. You can choose whether to keep your `data\` folder and `.env`.
