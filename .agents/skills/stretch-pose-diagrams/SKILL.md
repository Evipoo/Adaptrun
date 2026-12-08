---
name: stretch-pose-diagrams
description: >-
  Author, adjust, and visually audit AdaptRun's stretch, pre-run drill, and
  strength pose diagrams. Use whenever editing frontend/js/stretch_diagrams.js
  or frontend/js/stretch_figure.js, adding a new drill illustration, or fixing
  a diagram that looks wrong.
---

# AdaptRun Stretch & Mobility Pose Diagrams

Every drill in the Stretches tab has an illustration drawn at runtime by a small
**2D posable figure engine** — smooth anatomical silhouettes, flat fills, ink
outline, green target muscle, amber movement arrow.

- `frontend/js/stretch_figure.js` — the engine (body-part profiles, IK, chain
  outlining, props, arrows, auto-fit). Rarely needs changes.
- `frontend/js/stretch_diagrams.js` — the 44 pose specs (`POSES`) plus the
  public API `getAvailableDiagramKeys()` / `renderStretchDiagram(id, { isAlt, mirror, label })`.
- `frontend/styles.css` — the `.sf-*` colour rules (block starting `/* Pose figure`).
- `references/pose-authoring.md` — the full spec format, coordinate rules, and
  recipes for every camera view. **Read it before writing or changing a pose.**

## Why this approach (and what not to do)

An earlier attempt ray-marched a 3D blob body and traced its outline; the edges
came out wobbly and lumpy no matter how the poses were tuned, so it was
replaced. Do **not** reintroduce that pipeline, hand-typed per-pose Bézier
paths, or raster images. Poses are short joint-angle specs; the engine owns all
shape drawing, so every figure has the same proportions and clean contours.

## Workflow

1. **Find the drill's cue** in `backend/mobility.py` (`POST_RUN_LIBRARY`,
   `PRE_RUN_DYNAMIC_LIBRARY`, `STRENGTH_EXERCISES`) — the pose must match the
   cue and `target_area`.
2. **Pick the camera view** that shows the movement in-plane (side for most
   drills; top-down for side-lying / quadruped-with-leg-out; front or back for
   frontal-plane moves). See the view recipes in `references/pose-authoring.md`.
3. **Edit the spec** in `stretch_diagrams.js`. Start from the closest existing
   pose (they are grouped by family: wall, kneeling, supine, seated chair…).
4. **Render a contact sheet and look at it** — never ship a pose unseen:
   ```bash
   node .agents/skills/stretch-pose-diagrams/scripts/contact_sheet.mjs /tmp/sheet.html key1,key2
   node .agents/skills/stretch-pose-diagrams/scripts/contact_sheet.mjs --joints key1   # solved joint positions
   ```
   Open the sheet with `html_preview` (or a browser). It shows each pose at
   fullscreen (240px), card (140px) and thumbnail (82px, mirrored) sizes.
5. **Check every pose against the QA list** below; adjust and re-render.
6. **Run the tests:** `python -m pytest tests/test_stretches_rework.py -q --tb=short`
   (keys must match the library exactly — 44 unique diagrams — and mirroring
   must emit `scale(-1,1)`).

## Visual QA checklist

- [ ] Reads as the named drill at 82px thumbnail size.
- [ ] Knees and elbows bend the natural way; nothing stretched or stubby.
      (Foreshortening via `fs` is fine for limbs pointing at the camera, but a
      limb that should be seen full length must not be squashed.)
- [ ] Feet flat / on toes / on heels exactly where the cue says; hands and
      knees actually touch the wall, floor, bench or step they rest on.
- [ ] Green highlight sits on the target muscle from `target_area`.
- [ ] Arrow shows the cue's movement direction and doesn't hide the figure.
- [ ] Nothing collides with the `L / R` side-tag pill (top-right corner).
- [ ] No dark wedges or holes (usually a too-acute joint or a prop overlap).

## Delivery rules

- Keep the runtime contract: `renderStretchDiagram` returns `<svg …>…</svg>`
  with `viewBox="0 0 360 225"`; `mirror: true` wraps the inner markup in
  `<g transform="translate(360,0) scale(-1,1)">`.
- Every key in the backend libraries (including `__alt`) needs its own pose;
  the test asserts 44 unique SVGs.
- `frontend/sw.js` precaches both `stretch_diagrams.js` and `stretch_figure.js`.
  If you add another module, add it there too.
- Colours live in CSS (`.sf-*`), never inline in the engine.
