---
name: frontend-verify
description: >-
  Use when editing frontend HTML, CSS, or vanilla ES modules (frontend/index.html,
  frontend/styles.css, frontend/app.js, frontend/js/*.js) to follow UI conventions
  and verify browser behavior.
---

# Frontend & Browser Verification Workflow

## 1. Follow AdaptRun frontend conventions

- **Vanilla ES modules, no build step**: keep imports browser-native and never edit `frontend/vendor/`.
- **Service Worker cache bump**: bump the `CACHE_NAME` revision in `frontend/sw.js` (e.g., `-r5` → `-r6`) whenever editing `frontend/` files so browsers install the updated worker and purge stale cached assets.
- **Progressive disclosure**: read `docs/ui-progressive-disclosure-spec.md` before adding/changing drawers, info tooltips, or glossary terms (`frontend/js/glossary.js`).
- **Stretches / mobility UI**: read `docs/stretches-rework-design.md` before editing `frontend/js/mobility.js` or `stretch_*.js`.
- Search `frontend/styles.css` (~1.5k lines) with `grep -n` (or `rg -n` if installed) before reading or adding selectors.

## 2. Run browser tests

After frontend changes, run the Playwright browser test suite (~18s) and the non-browser suite:

```bash
pytest -q -m browser --tb=short
pytest -q -m "not browser" --tb=short
```

## 3. Live visual & console check (when changing layout or interactions)

If changing layout, responsive behavior, or interactive flows:

1. Start the local server: `uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1`.
2. Inspect desktop and mobile viewports (using the installed `chrome-devtools` skill or browser subagent) and confirm zero uncaught console errors or broken ES module imports.
