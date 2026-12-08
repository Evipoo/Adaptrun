# Pose Authoring Reference

How to write a pose spec for `frontend/js/stretch_figure.js`. All examples are
real entries from `frontend/js/stretch_diagrams.js`.

## 1. Coordinates and angles

- **World units:** stature ≈ 168. Floor at `y = 0`, **+y is down**, so a
  standing hip is around `y = -88`. The figure always **faces +x** (right);
  mirroring for the Right side is done by `renderStretchDiagram`.
- **Angles are absolute screen degrees:** `0` = right, `90` = down,
  `-90` = up, `180` = left. They are *not* relative to the parent bone.
- **Auto-fit:** the scene is scaled (max 1.4×) and centred into the 360×225
  viewBox, so author at any convenient origin. Override with
  `fit: { smax, box: {x0,y0,x1,y1}, dx, dy }` if needed.
- **Body lengths (`BODY`):** thigh 41.5, shin 41.5, ankle height 6.3,
  upper arm 30.5, forearm 25, hand 16.5, pelvis 16, chest 39, neck 8.5.
  A flat foot's ankle sits at `y = -6.3`; a knee resting on the floor is at
  `y ≈ -5`; a seated hip is ~10 above the seat top; a supine hip is at `y = -12.5`.

## 2. Spec fields

```js
{
  hip: [x, y],                 // hip joint (centre of pelvis)
  pelvis, chest, neck, head,   // absolute angles: hip→waist, waist→neck base, neck, head "up"
  twist: { pelvis, chest, head },   // -1 back view … 0 profile … 1 facing viewer
  legN, legF, armN, armF,      // limb specs (below); N = near/front, F = far/behind (darker)
  fs: { thighN, shinN, upperN, foreN, handN, …F, pelvis, chest },  // foreshortening (length ×)
  sym: { legN, legF, armN, armF }, // symmetric silhouettes for front/back views
  muscles: [{ on, side, t: [t0, t1], depth }],
  order: ["armF", "legF", "torso", "legN", "armN"],  // draw order (default shown)
  floor: "floor" | "mat" | false,  matTop: true,      // ground; matTop = mat seen from above
  props: [...], front: [...],   // world-space props behind / in front of the figure
  arrows: [{ from, to, bend }], // bend bows the shaft (+/- picks the side)
}
```

`props`, `front` and `arrows` may be functions of the solved joints `J`
(`J.kneeN`, `J.ankleF`, `J.heelN`, `J.ballN`, `J.toeN`, `J.wristN`, `J.tipN`,
`J.shoulderN`, `J.hip`, `J.waist`, `J.neckBase`, `J.head`, …). Use
`add(J.kneeN, [dx, dy])` (from `vec`) to place arrows relative to a joint so
they follow pose tweaks. `contact_sheet.mjs --joints <key>` prints every `J`.

### Legs (`legN` / `legF`) — pick one form

| Form | Meaning |
|---|---|
| `{ ankle: [x,y], foot }` | IK to the ankle. Flat foot: `ankle: [x, -6.3], foot: 0` |
| `{ ball: [x,0], foot: 35 }` | Ball of foot planted, heel raised (calf raise, rear lunge foot) |
| `{ heel: [x,y], foot: -35 }` | Heel planted, toes up (tibialis, heel walk, heel on a step) |
| `{ knee: [x,y], shin, foot }` | Knee placed exactly (kneeling); shin angle given |
| `{ a: [thigh, shin] }` | Pure angles (raised / swinging / supine legs) |

`foot` is the absolute heel→toe angle (default: perpendicular to the shin).
`foot: 180` with the knee down = laces on the floor/bench (kneeling rear foot).
`bend: -1` flips the IK knee to the other side (only for projections where the
knee falls out to the side, e.g. the crossed leg of `figure4_glute`).
`shoe: "front"` draws the shoe seen from front/back (use in front/back views).

### Arms (`armN` / `armF`)

`{ palm: [x,y], hand }` (hand flat on a wall/floor/knee), `{ tip: [x,y], hand }`
(fingertips reach a point), `{ wrist: [x,y] }`, or `{ a: [upper, fore], hand }`.
Elbows bend backwards by default; `bend: 1` flips it (front-view hands-on-hips
need `bend: -1` on the left arm and `bend: 1` on the right).

### Muscles

`on`: `thighN/F`, `shinN/F`, `upperN/F`, `foreN/F`, `pelvis`, `chest`, or
`footN/F` (arch). `side`: `"a"` anterior (quads, shin, chest/belly),
`"p"` posterior (hamstrings, calves, glutes, upper back), `"c"` centred band,
`"full"`. `t` is the range along the bone (0 = proximal joint, 1 = distal).
Glutes: `{ on: "pelvis", side: "p", t: [-0.45, 0.5] }`.

### Props

`wall {x, side:'r'|'l'}`, `wallBack {x0, x1, y}` (wall behind, for back views),
`box {x, y, w, h}` (y = top; steps/blocks), `bench {x, w, h}`,
`chair {x, w, h, back:'l'|'r'}`, `rail {x, h}`, `strap {pts}`,
`dumbbell {at, ang}`, `band {at, rx, ry, ang}`, `roller {at, r}`.
Put held objects (strap, dumbbell, band) in `front`.

## 3. View recipes

**Side view (default).** Most standing, kneeling, supine and seated drills.
Supine: `hip: [x, -12.5], pelvis: 180, chest: ~177` — the front then faces up,
legs lifted with negative angles (`a: [-90, 0]` = tabletop).

**Top-down** (`floor: false, matTop: true`). Side-lying and quadruped moves
whose action is in the floor plane: `thoracic_open_book`,
`hip_90_90__alt`, `adductor_rockback`. Torso horizontal (`pelvis: 180`),
anterior faces image-up; `twist.chest: 0.75` shows a chest opening to the ceiling,
`twist: -1` shows the back.

**Front view** (`twist: {pelvis:1, chest:1, head:1}`, `sym` on all limbs,
`shoe: "front"`). Frontal-plane moves: lateral lunges, `hip_90_90`,
`copenhagen_adductor`, `hip_airplane` (clamshell). Hips sit ±8.5 and shoulders
±15.5 apart. Thighs pointing at the camera get `fs` ≈ 0.4–0.6.

**Back view** (`twist: -1` everywhere, `sym`, `shoe: "front"`). Use when the
figure faces a wall: `dyn_leg_swings_lat` with a `wallBack` prop.

**Twisted torso** — a profile pelvis with `twist.chest` 0.35–0.8 shows a
rotation toward the viewer (`dyn_worlds_greatest`, `thoracic_open_book__alt`);
pair with `twist.head ≈ 0.7` so the face follows.

## 4. Pitfalls seen so far

- A limb that should be seen at full length but is foreshortened reads as a
  broken stub (the original figure-4 bug). Prefer moving the knee/foot so the
  segment can stay full length.
- Very acute knee or elbow angles leave a dark ink wedge in the crease; open
  the angle a few degrees.
- Two arms crossing the chest in front views look tangled — use hands on hips,
  hands on a knee, or arms at the sides instead.
- Check that resting contacts really touch: a knee "on" a bench whose top is
  5 units too low floats visibly.
- In front views the bottom of a bent leg can dip through the floor — check
  the ankle `y` with `--joints`.
