---
name: packaging-sync
description: >-
  Use when editing Python dependencies, Docker files, Termux/Android scripts,
  or Windows/Linux installers (requirements*.txt, Dockerfile, docker-compose.yml,
  install-termux.sh, ANDROID-SERVER.md, install-windows.ps1, update*.sh/.ps1).
---

# Packaging & Installer Sync Workflow

## 1. Keep dependency lists aligned

- `requirements.txt` is the runtime baseline; `requirements-dev.txt` adds test/dev tools.
- `requirements-termux.txt` must stay compatible with Android/Termux (prefer pure-Python packages or packages with prebuilt wheels/Termux packages; avoid unpinned Rust/C build dependencies).
- When adding or upgrading a runtime dependency in `requirements.txt`, check whether `requirements-termux.txt` and `Dockerfile` need a matching update.

## 2. Keep platform scripts & docs in sync

- Server startup flags (`uvicorn backend.main:app ... --workers 1`, env vars, ports) should stay consistent across `entrypoint.py`, `Dockerfile`, `install-termux.sh`, `start-windows.bat`, and `ANDROID-SERVER.md` / `WINDOWS-INSTALL.md`.
- Keep `.env.example` updated whenever a new environment variable is added in `backend/config.py`.

## 3. Verify

- Run `bash -n` on any modified `.sh` scripts (e.g. `bash -n install-termux.sh update.sh`).
- Run `pytest -q -m "not browser" --tb=short` to verify runtime imports and config loading.
