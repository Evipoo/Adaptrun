---
name: physiology-change
description: >-
  Use when modifying AdaptRun physiology, training load, HR zones, heat/WBGT,
  workout prescription, or periodization logic (physiology.py, hr_zones.py,
  periodization.py, planner.py, selector.py, weather.py, backtester.py, sanitizer.py).
---

# Physiology & Model Change Workflow

## 1. Check domain invariants before editing

Read only the relevant spec or ADR for the area being touched:

- **Heat / WBGT / acclimation**: `docs/adr/0003-true-hadley-wbgt-heat-model.md` (supersedes ADR-0001)
- **HR zones / LT1 / LT2 / Pa:Hr**: `docs/lthr-hr-zones-design.md`
- **CS, ACWR, load caps, sanitization**: `docs/audit/physiology-evidence.md`
- **Rep-split debrief / TSS modifier**: `docs/adr/0002-rep-split-debrief-opt-in-tss-modifier.md`
- **Terminology**: `GLOSSARY.md`

Use `rg -n` to locate target symbols in large backend files before reading slices (<= 150 lines).

## 2. Preserve parity across callers

- Keep live prescription (`planner.py` / `selector.py` / `main.py`) and simulation (`backtester.py`) aligned when changing thresholds, zone rules, or load caps.
- Keep API response shapes consistent with `frontend/js/` consumers and `tests/test_zone_governance_api_parity.py`.

## 3. Update docs when an invariant changes

- New or superseded physiological rule -> add/update an ADR in `docs/adr/`.
- New domain term or changed formula meaning -> update `GLOSSARY.md`.
- User-visible behavior change -> update the matching section of `FEATURES.md`.

## 4. Verify

Run targeted tests first, then the full non-browser suite (~10s):

```bash
pytest tests/test_physiology_evidence_audit.py tests/test_zone_governance_api_parity.py -q --tb=short
pytest -q -m "not browser" --tb=short
```
