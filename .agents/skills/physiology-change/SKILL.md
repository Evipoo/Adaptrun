---
name: physiology-change
description: >-
  Use when modifying AdaptRun physiology, training load, daily plan, injury risk,
  HR zones, heat/WBGT, workout prescription, or periodization logic.
---

# Physiology & Model Change Workflow

## 1. Check domain invariants before editing

Use the **"Read before editing"** table in `AGENTS.md` and read **only** the single ADR or spec matching the area you are touching (plus `GLOSSARY.md` for domain terms). Do not load unrelated ADRs.

Locate target symbols in large backend files with `grep -n` (or `rg -n` if installed) before reading slices (<= 150 lines).

## 2. Preserve parity across callers

- Keep live prescription (`daily_plan.py` / `sessions.py` / `planner.py` / `selector.py` / `main.py`) and simulation (`backtester.py` / `periodization.py`) aligned when changing thresholds, zone rules, or load caps.
- Keep API response shapes consistent with `frontend/js/` consumers and `tests/test_zone_governance_api_parity.py`.

## 3. Update docs when an invariant changes

- New or superseded physiological rule -> add/update an ADR in `docs/adr/`.
- New domain term or changed formula meaning -> update `GLOSSARY.md`.
- User-visible behavior change -> update `FEATURES.md`.

## 4. Verify

Run targeted tests first, then the full non-browser suite (~75s):

```bash
pytest tests/test_physiology_evidence_audit.py tests/test_zone_governance_api_parity.py -q --tb=short
pytest -q -m "not browser" --tb=short
```
