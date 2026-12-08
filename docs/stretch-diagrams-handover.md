# Stretch Diagrams Rework — Handover (resolved)

**Status:** done. All 44 Stretches-tab drills use the 2D figure engine, signed
off visually by the user.

## Outcome

- `frontend/js/stretch_figure.js` (new): a 2D posable runner figure. Each body
  part is a smooth silhouette generated from an anatomical width profile along
  a bone; poses are short joint-angle / end-target specs solved with two-bone IK.
  Each limb chain is outlined as one union (strokes first, fills on top), so
  joints never show seams.
- `frontend/js/stretch_diagrams.js`: rewritten as 44 compact pose specs
  (`POSES`). Public API unchanged: `getAvailableDiagramKeys()` and
  `renderStretchDiagram(id, { isAlt, mirror, label })`, `viewBox="0 0 360 225"`,
  mirroring via `translate(360,0) scale(-1,1)`. Rendered markup is cached per key.
- `frontend/styles.css`: legacy `.sd-*` stick-figure rules replaced by `.sf-*`
  figure colours. Card diagram height raised 122px → 140px.
- `frontend/sw.js`: precaches `stretch_figure.js`. Cache name changed to
  `adaptrun-v5.12.0-stretch-figures` (it must contain the app version, which a
  test asserts).

Style: male runner, cream skin, sage tee, dark olive shorts, dark shoes, brown
hair, face as a profile silhouette only. Limbs on the far side are a shade
darker, the target muscle is green, and arrows are amber.

## Why the earlier 3D prototype was abandoned

The previous approach (`draw-better-svg`'s ray-marched SDF anatomy traced to
SVG) produced wobbly, stair-stepped outlines, patchy fills and lumpy limbs.
Those artefacts come from the rendering method itself, so re-prompting and pose
tuning could not fix them. The 2D engine draws every edge as a smooth curve by
construction. The `draw-better-svg` skill is no longer used by this feature.

## Camera views per drill

- Side view: most drills.
- Top-down: `thoracic_open_book`, `hip_90_90__alt`, `adductor_rockback`.
- Front view: `hip_90_90`, `adductor_rockback__alt`, `dyn_leg_swings_lat__alt`,
  `copenhagen_adductor`, `hip_airplane` (clamshell with band).
- Back view: `dyn_leg_swings_lat` (hands on a wall behind).

## Maintaining diagrams

Use the project skill `.agents/skills/stretch-pose-diagrams/` (workflow + QA
checklist) and `references/pose-authoring.md` (spec format and view recipes).
Render a contact sheet before committing any pose change:

```bash
node .agents/skills/stretch-pose-diagrams/scripts/contact_sheet.mjs /tmp/sheet.html [key,key]
python -m pytest tests/test_stretches_rework.py -q --tb=short
```

## Known test notes (unrelated to diagrams)

- `test_browser_stretches_rework_end_to_end` is flaky at its 390px mobile step
  (the card bounding box is sometimes `None`). It fails the same way on the
  pre-rework code.
- 5 other suite failures predate this work: `test_api_integration` (1),
  `test_audit_regressions` (1), `test_backtester_ui` (1), and
  `test_calibration_prescription_record` (2).
