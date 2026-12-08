/**
 * Inline SVG Pose Diagram Library for AdaptRun Stretches, Pre-Run Drills & Strength/Prehab.
 *
 * Shared coordinate system: viewBox="0 0 220 130" (floor typically y=114).
 * Uses AdaptRun dark-theme CSS tokens so every pose stays crisp at card and fullscreen sizes
 * and mirrors horizontally when switching from Left Side to Right Side.
 */

const FLOOR_Y = 114;

function floor(y = FLOOR_Y) {
  return `<line x1="16" y1="${y}" x2="204" y2="${y}" class="sd-prop-floor"/>`;
}

function mat(x1 = 36, x2 = 184, y = FLOOR_Y) {
  return `<line x1="${x1}" y1="${y}" x2="${x2}" y2="${y}" class="sd-prop-mat"/>`;
}

function wall(x = 184, y1 = 16, y2 = FLOOR_Y) {
  return `<line x1="${x}" y1="${y1}" x2="${x}" y2="${y2}" class="sd-prop-wall"/>` +
    `<rect x="${x}" y="${y1}" width="10" height="${y2 - y1}" class="sd-prop-wall-fill"/>`;
}

function box(x, y, w, h) {
  return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="3" class="sd-prop-box"/>`;
}

function limb(x1, y1, x2, y2, isBack = false) {
  return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="${isBack ? "sd-limb-back" : "sd-limb"}"/>`;
}

function torso(x1, y1, x2, y2) {
  return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="sd-torso"/>`;
}

function head(cx, cy, r = 7.5) {
  return `<circle cx="${cx}" cy="${cy}" r="${r}" class="sd-head"/>`;
}

function target(x1, y1, x2, y2) {
  return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="sd-target-glow"/>` +
    `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="sd-target-core"/>`;
}

function targetDot(cx, cy, rx = 10, ry = 6, rot = 0) {
  const tr = rot ? ` transform="rotate(${rot} ${cx} ${cy})"` : "";
  return `<ellipse cx="${cx}" cy="${cy}" rx="${rx}" ry="${ry}" class="sd-target-oval"${tr}/>`;
}

function arrow(x1, y1, x2, y2) {
  const ang = Math.atan2(y2 - y1, x2 - x1);
  const hl = 5.5;
  const ax1 = (x2 - hl * Math.cos(ang - 0.55)).toFixed(1);
  const ay1 = (y2 - hl * Math.sin(ang - 0.55)).toFixed(1);
  const ax2 = (x2 - hl * Math.cos(ang + 0.55)).toFixed(1);
  const ay2 = (y2 - hl * Math.sin(ang + 0.55)).toFixed(1);
  return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="sd-arrow"/>` +
    `<polyline points="${ax1},${ay1} ${x2},${y2} ${ax2},${ay2}" class="sd-arrow-head"/>`;
}

function arcArrow(x1, y1, cx, cy, x2, y2) {
  const ang = Math.atan2(y2 - cy, x2 - cx);
  const hl = 5.5;
  const ax1 = (x2 - hl * Math.cos(ang - 0.55)).toFixed(1);
  const ay1 = (y2 - hl * Math.sin(ang - 0.55)).toFixed(1);
  const ax2 = (x2 - hl * Math.cos(ang + 0.55)).toFixed(1);
  const ay2 = (y2 - hl * Math.sin(ang + 0.55)).toFixed(1);
  return `<path d="M ${x1} ${y1} Q ${cx} ${cy} ${x2} ${y2}" class="sd-arrow"/>` +
    `<polyline points="${ax1},${ay1} ${x2},${y2} ${ax2},${ay2}" class="sd-arrow-head"/>`;
}

function strap(x1, y1, x2, y2) {
  return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="sd-strap"/>`;
}

// ---------------------------------------------------------------------------
// POST-RUN / DAILY STRETCHES (12 primaries + 12 alternatives = 24 diagrams)
// ---------------------------------------------------------------------------
const POST_RUN_DIAGRAMS = {
  // 1. Bent-Knee Wall Soleus & Achilles Stretch
  soleus_wall: () => [
    floor(), wall(174),
    limb(132, 68, 152, 88, true), limb(152, 88, 148, 112, true), // front leg
    limb(132, 68, 116, 86), limb(116, 86, 102, 112), // back bent knee + grounded heel
    target(113, 92, 104, 111), // lower calf / Achilles
    torso(132, 68, 142, 38), head(145, 27),
    limb(140, 44, 172, 46), limb(140, 44, 172, 54, true), // hands on wall
    arrow(112, 74, 128, 74), // drive knee forward
  ].join(""),

  // 1-alt. Stair-Edge Bent-Knee Soleus Drop
  soleus_wall__alt: () => [
    floor(), box(96, 88, 76, 26),
    limb(116, 62, 132, 86, true), // support leg on step
    limb(116, 62, 104, 78), limb(104, 78, 96, 98), // bent working knee, heel dropped below step
    target(101, 84, 96, 100), // soleus/Achilles
    torso(116, 62, 120, 32), head(122, 21),
    limb(120, 40, 146, 48), // holding rail
    `<line x1="146" y1="30" x2="146" y2="88" class="sd-prop-wall"/>`,
    arrow(86, 88, 86, 106), // heel sinks down
  ].join(""),

  // 2. Straight-Knee Wall Gastrocnemius Stretch
  gastroc_wall: () => [
    floor(), wall(176),
    limb(134, 66, 154, 86, true), limb(154, 86, 152, 112, true), // front bent leg
    limb(134, 66, 84, 112), // straight back leg
    target(108, 89, 92, 104), // upper calf gastroc
    torso(134, 66, 148, 38), head(152, 27),
    limb(146, 44, 174, 44), limb(146, 44, 174, 52, true),
    arrow(132, 50, 152, 44), // lean hips toward wall
  ].join(""),

  // 2-alt. Downward-Dog Single-Leg Calf Pedal
  gastroc_wall__alt: () => [
    floor(), mat(36, 184),
    limb(112, 44, 156, 112), // arms to floor
    torso(112, 44, 134, 74), head(138, 79, 6.5),
    limb(112, 44, 84, 80, true), limb(84, 80, 74, 112, true), // softly bent leg
    limb(112, 44, 56, 112), // straight pressing leg
    target(82, 80, 64, 104), // calf
    arrow(54, 92, 48, 110), // press heel down
  ].join(""),

  // 3. Half-Kneeling Hip Flexor & Quad Reach
  couch_hip_flexor: () => [
    floor(), mat(44, 176),
    limb(112, 80, 144, 80), limb(144, 80, 144, 112), // front 90/90 leg
    limb(112, 80, 102, 112, true), limb(102, 112, 68, 112, true), // rear kneeling leg
    target(110, 82, 104, 104), // hip flexor / quad
    torso(112, 80, 112, 48), head(114, 37),
    limb(112, 54, 118, 22), // overhead reach
    arrow(124, 66, 142, 66), // gentle shift forward
  ].join(""),

  // 3-alt. Standing Split-Stance Runner's Lunge Reach
  couch_hip_flexor__alt: () => [
    floor(),
    limb(114, 68, 144, 84), limb(144, 84, 142, 112), // front leg
    limb(114, 68, 92, 92, true), limb(92, 92, 74, 112, true), // rear softened split stance
    target(110, 72, 96, 90), // hip flexor
    torso(114, 68, 114, 38), head(116, 27),
    limb(114, 44, 122, 16), // overhead reach
    arrow(128, 56, 144, 56),
  ].join(""),

  // 4. Rear-Foot Elevated Quad Stretch (Wall / Couch)
  quad_couch_elevated: () => [
    floor(), box(42, 74, 36, 40), // couch/bench behind
    limb(116, 78, 148, 78), limb(148, 78, 148, 112), // front leg
    limb(116, 78, 96, 112), limb(96, 112, 76, 76), // rear knee down, instep on bench
    target(113, 84, 98, 108), // quad
    torso(116, 78, 118, 46), head(120, 35),
    limb(118, 54, 132, 76), // hands on hips/front thigh
    arrow(128, 62, 142, 62), // stay tall & neutral pelvis
  ].join(""),

  // 4-alt. Side-Lying (or Standing) Quad Heel-to-Glute Pull
  quad_couch_elevated__alt: () => [
    floor(),
    wall(166),
    limb(118, 64, 118, 112, true), // standing support leg
    limb(118, 64, 112, 94), limb(112, 94, 96, 68), // bent leg heel to glute
    target(116, 68, 112, 92), // front quad
    torso(118, 64, 118, 34), head(120, 23),
    limb(118, 42, 96, 68), // hand pulling ankle
    limb(118, 42, 164, 46, true), // hand on wall
    arcArrow(92, 86, 84, 74, 92, 62),
  ].join(""),

  // 5. Supine Figure-4 Glute & Piriformis Stretch
  figure4_glute: () => [
    floor(), mat(36, 184),
    head(56, 104, 7), torso(64, 108, 118, 108), // lying supine
    limb(118, 108, 134, 78), limb(134, 78, 158, 78), // bottom leg drawn toward chest
    limb(118, 108, 144, 92, true), limb(144, 92, 136, 76, true), // crossed ankle on thigh
    targetDot(122, 102, 12, 7, -15), // glute / piriformis
    limb(86, 106, 130, 82), // hands pulling thigh
    arrow(132, 64, 112, 68), // draw gently to chest
  ].join(""),

  // 5-alt. Seated Chair Figure-4 Forward Fold
  figure4_glute__alt: () => [
    floor(), box(72, 76, 40, 38), // chair
    limb(106, 76, 142, 78), limb(142, 78, 142, 112), // planted leg
    limb(106, 76, 136, 68, true), limb(136, 68, 140, 78, true), // crossed ankle
    targetDot(108, 76, 11, 6, 0), // outer hip/glute
    torso(106, 76, 128, 48), head(136, 39), // flat-spine forward hinge
    limb(124, 56, 140, 72),
    arrow(138, 48, 154, 58), // hinge forward
  ].join(""),

  // 6. Supine Active Hamstring Stretch (Strap / Towel)
  hamstring_active_floss: () => [
    floor(), mat(36, 184),
    head(54, 104, 7), torso(62, 108, 116, 108),
    limb(116, 108, 174, 110, true), // resting leg on floor
    limb(116, 108, 126, 48), // raised active leg
    target(118, 94, 124, 62), // hamstring
    limb(86, 106, 102, 78), strap(102, 78, 126, 48), // towel/strap to forefoot
    arcArrow(136, 42, 124, 34, 114, 44), // ankle flex/point floss
  ].join(""),

  // 6-alt. Standing Heel-Elevated Hamstring Hinge
  hamstring_active_floss__alt: () => [
    floor(), box(144, 88, 34, 26), // low curb/step
    limb(94, 64, 92, 112, true), // standing leg
    limb(94, 64, 154, 88), // extended front leg, heel on step
    target(108, 70, 138, 82), // hamstring
    torso(94, 64, 122, 42), head(131, 35), // flat-spine hinge
    limb(114, 50, 124, 74),
    arrow(132, 48, 146, 60),
  ].join(""),

  // 7. Seated 90/90 Hip Internal & External Rotations
  hip_90_90: () => [
    floor(), mat(42, 178),
    limb(108, 106, 136, 92), limb(136, 92, 154, 112), // front 90° leg
    limb(108, 106, 80, 94, true), limb(80, 94, 64, 112, true), // rear 90° leg
    targetDot(108, 100, 14, 7, 0), // hip capsule
    torso(108, 106, 108, 66), head(108, 54),
    limb(108, 76, 92, 106, true), limb(108, 76, 124, 94),
    arcArrow(80, 76, 108, 62, 136, 76), // windshield wiper rotation
  ].join(""),

  // 7-alt. Supine Windshield-Wiper Hip Rotations
  hip_90_90__alt: () => [
    floor(), mat(36, 184),
    head(54, 104, 7), torso(62, 108, 114, 108),
    limb(114, 108, 136, 80), limb(136, 80, 156, 112), // knee dropping side
    limb(114, 108, 146, 92, true), limb(146, 92, 166, 112, true),
    targetDot(122, 98, 12, 7, -20),
    arcArrow(126, 66, 144, 60, 158, 74),
  ].join(""),

  // 8. Knee-to-Wall Ankle Dorsiflexion Mobilization
  ankle_knee_wall: () => [
    floor(), wall(164),
    limb(106, 82, 138, 86), limb(138, 86, 146, 112), // front foot near wall, knee driving forward
    limb(106, 82, 92, 112, true), limb(92, 112, 62, 112, true), // rear half-kneeling leg
    targetDot(144, 106, 9, 6, -20), // ankle/shin
    torso(106, 82, 120, 50), head(124, 39),
    limb(118, 58, 162, 58), // hands on wall
    arrow(136, 74, 158, 78), // knee toward wall
  ].join(""),

  // 8-alt. Half-Kneeling Step-Elevated Ankle Rocks
  ankle_knee_wall__alt: () => [
    floor(), box(128, 92, 46, 22), // low step
    limb(102, 78, 144, 68), limb(144, 68, 144, 92), // front foot on step
    limb(102, 78, 88, 112, true), limb(88, 112, 58, 112, true),
    targetDot(144, 88, 9, 6, -15), // ankle
    torso(102, 78, 112, 46), head(116, 35),
    limb(110, 56, 140, 68), // hand guiding knee
    arrow(144, 56, 164, 58),
  ].join(""),

  // 9. Plantar Fascia & Big-Toe Extension Stretch
  plantar_toe_stretch: () => [
    floor(), mat(48, 172),
    limb(94, 84, 134, 108), limb(134, 108, 92, 112), // kneeling sitting back on heels
    `<line x1="92" y1="112" x2="84" y2="104" class="sd-limb"/>`, // tucked toes
    targetDot(88, 109, 10, 6, 0), // plantar arch / big toe
    torso(94, 84, 98, 48), head(100, 37),
    limb(98, 58, 118, 86), // hands on thighs
    arrow(80, 74, 80, 92), // gentle sit back
  ].join(""),

  // 9-alt. Seated Cross-Legged Plantar & Big-Toe Pull
  plantar_toe_stretch__alt: () => [
    floor(), box(72, 76, 40, 38),
    limb(104, 76, 142, 78, true), limb(142, 78, 142, 112, true), // planted leg
    limb(104, 76, 132, 72), limb(132, 72, 126, 82), // crossed foot
    targetDot(126, 82, 9, 5, 10), // arch & toes
    torso(104, 76, 114, 44), head(118, 33),
    limb(112, 54, 126, 80), // hand pulling toes back
    arcArrow(134, 88, 142, 78, 132, 68),
  ].join(""),

  // 10. Side-Lying Thoracic Open Book
  thoracic_open_book: () => [
    floor(), mat(36, 184),
    head(66, 98, 7), torso(74, 102, 118, 106), // side-lying torso
    limb(118, 106, 148, 94), limb(148, 94, 134, 112), // top bent knee resting forward
    limb(118, 106, 158, 110, true), // bottom leg
    targetDot(94, 100, 14, 8, -10), // thoracic spine/chest
    limb(88, 100, 122, 96, true), // bottom arm forward
    limb(88, 100, 68, 62), // top arm sweeping open
    arcArrow(118, 84, 96, 52, 68, 58), // open-book sweep
  ].join(""),

  // 10-alt. Quadruped Thread-the-Needle Thoracic Twist
  thoracic_open_book__alt: () => [
    floor(), mat(40, 180),
    limb(88, 82, 86, 112), limb(86, 112, 62, 112), // knees on floor
    torso(88, 82, 132, 78), head(144, 74, 7),
    limb(132, 78, 136, 112, true), // planted support hand
    limb(132, 78, 124, 38), // sweeping arm skyward
    targetDot(120, 78, 13, 7, 0), // upper back
    arcArrow(148, 96, 152, 60, 130, 38),
  ].join(""),

  // 11. Quadruped Adductor Rock-Backs
  adductor_rockback: () => [
    floor(), mat(38, 182),
    limb(96, 82, 96, 112, true), limb(96, 112, 72, 112, true), // kneeling leg
    limb(96, 82, 132, 112), // leg extended out to side
    target(102, 88, 124, 106), // inner thigh adductor
    torso(96, 82, 136, 78), head(148, 72, 7),
    limb(134, 78, 140, 112), // hands planted
    arrow(102, 62, 80, 62), // rock hips back
  ].join(""),

  // 11-alt. Standing Wide-Stance Lateral Lunge Hold
  adductor_rockback__alt: () => [
    floor(),
    limb(104, 68, 72, 86), limb(72, 86, 68, 112), // bent loaded leg
    limb(104, 68, 158, 112), // straight extended leg
    target(114, 76, 144, 100), // inner thigh
    torso(104, 68, 96, 38), head(94, 27),
    limb(98, 46, 80, 72), // hands near hips/knee
    arrow(90, 56, 72, 56),
  ].join(""),

  // 12. Legs-Up-the-Wall Parasympathetic Reset
  legs_up_breathing: () => [
    floor(), mat(34, 160), wall(164),
    head(58, 106, 7), torso(66, 109, 146, 109), // supine torso
    limb(146, 109, 158, 32), limb(146, 109, 160, 36, true), // legs straight up wall
    target(150, 88, 156, 44), // venous flush lower chain
    limb(96, 108, 112, 100), // hand on belly
    arrow(144, 42, 140, 74), // downward venous return
  ].join(""),

  // 12-alt. Calves-on-Chair (90/90) Constructive Rest Breathing
  legs_up_breathing__alt: () => [
    floor(), mat(34, 138), box(136, 76, 48, 38), // chair/couch
    head(50, 106, 7), torso(58, 109, 118, 109),
    limb(118, 109, 136, 74), limb(136, 74, 178, 74), // 90/90 calves on chair
    targetDot(94, 104, 15, 7, 0), // belly/breathing calm
    limb(86, 108, 102, 98),
    arcArrow(90, 88, 98, 76, 108, 88), // slow breath wave
  ].join(""),
};

// ---------------------------------------------------------------------------
// PRE-RUN DYNAMIC ACTIVATION (6 primaries + 6 alternatives = 12 diagrams)
// ---------------------------------------------------------------------------
const PRE_RUN_DIAGRAMS = {
  // 13. Forward / Back Leg Swings
  dyn_leg_swings_fb: () => [
    floor(), wall(164),
    limb(116, 66, 116, 112, true), // standing support leg
    limb(116, 66, 76, 86), // forward swing leg
    target(114, 68, 86, 82), // hamstring/hip flexor
    torso(116, 66, 116, 36), head(118, 25),
    limb(116, 44, 162, 46), // light hand on wall
    arcArrow(134, 102, 104, 106, 72, 92), // swing arc
  ].join(""),

  // 13-alt. Walking Hamstring Scoops (Toy Soldiers)
  dyn_leg_swings_fb__alt: () => [
    floor(),
    limb(100, 68, 94, 112, true), // rear bent leg
    limb(100, 68, 146, 112), // extended front heel down, toes up
    target(112, 80, 136, 102), // hamstring
    torso(100, 68, 126, 44), head(134, 36), // slight hinge
    limb(122, 52, 140, 96), // hands sweeping past shin
    arcArrow(126, 98, 146, 100, 158, 76), // upward scoop
  ].join(""),

  // 14. Lateral (Side-to-Side) Leg Swings
  dyn_leg_swings_lat: () => [
    floor(), wall(174),
    limb(110, 66, 110, 112, true), // standing leg
    limb(110, 66, 150, 92), // lateral swing leg out
    target(114, 68, 138, 84), // adductor / glute med
    torso(110, 66, 110, 36), head(110, 25),
    limb(110, 44, 172, 48), // hands facing wall
    arcArrow(80, 98, 112, 108, 152, 96), // side-to-side arc
  ].join(""),

  // 14-alt. Standing Side-to-Side Lateral Lunge Glides
  dyn_leg_swings_lat__alt: () => [
    floor(),
    limb(110, 70, 74, 88), limb(74, 88, 70, 112), // bent left lunge
    limb(110, 70, 156, 112), // straight opposite leg
    target(118, 78, 144, 102), // adductors & outer hips
    torso(110, 70, 104, 40), head(104, 29),
    limb(104, 48, 88, 62), limb(104, 48, 122, 62, true),
    arrow(86, 52, 132, 52), arrow(132, 52, 86, 52), // glide left-right
  ].join(""),

  // 15. Calf Raises & Ankle Mobility Rocks
  dyn_ankle_rocks: () => [
    floor(),
    limb(110, 64, 106, 106), limb(110, 64, 116, 106, true), // rising onto balls of feet
    `<line x1="106" y1="106" x2="112" y2="112" class="sd-limb"/>`, // forefoot push
    target(108, 84, 106, 104), // calves/Achilles
    torso(110, 64, 110, 34), head(110, 23),
    limb(110, 42, 96, 62), limb(110, 42, 124, 62, true),
    arrow(136, 98, 136, 76), arrow(146, 76, 146, 98), // up-down calf raise
  ].join(""),

  // 15-alt. Heel-to-Toe Walks & Light Ankle Pogo Hops
  dyn_ankle_rocks__alt: () => [
    floor(),
    limb(112, 58, 104, 98), limb(112, 58, 122, 98, true), // springy pogo hop off ground
    target(106, 78, 104, 96), // calves/ankles
    torso(112, 58, 114, 28), head(116, 18),
    limb(114, 36, 98, 52), limb(114, 36, 128, 50, true),
    arcArrow(94, 108, 112, 98, 130, 108), // bounce arcs
    arrow(138, 64, 158, 64),
  ].join(""),

  // 16. World's Greatest Lunge + Rotation
  dyn_worlds_greatest: () => [
    floor(), mat(36, 184),
    limb(106, 84, 140, 82), limb(140, 82, 144, 112), // front deep runner lunge
    limb(106, 84, 58, 112, true), // long straight rear leg
    targetDot(112, 84, 14, 7, -10), // hips/thoracic
    torso(106, 84, 132, 66), head(142, 60, 7),
    limb(130, 68, 128, 112, true), // planted opposite hand
    limb(130, 68, 136, 26), // rotating inside arm skyward
    arcArrow(152, 80, 156, 48, 142, 26),
  ].join(""),

  // 16-alt. Standing Reverse Lunge + Overhead Twist
  dyn_worlds_greatest__alt: () => [
    floor(),
    limb(112, 72, 142, 84), limb(142, 84, 142, 112), // front bent leg
    limb(112, 72, 88, 94, true), limb(88, 94, 72, 112, true), // reverse lunge rear leg
    targetDot(112, 66, 12, 8, 0), // hip/torso twist
    torso(112, 72, 114, 42), head(114, 31),
    limb(114, 46, 102, 16), limb(114, 46, 128, 16, true), // both arms overhead
    arcArrow(94, 44, 114, 36, 134, 44), // gentle torso twist
  ].join(""),

  // 17. High-Knee March to Butt-Kick Transition
  dyn_glute_march: () => [
    floor(),
    limb(108, 64, 108, 112, true), // stance leg
    limb(108, 64, 138, 64), limb(138, 64, 138, 92), // high knee drive
    target(110, 64, 134, 64), // hip flexor / glute drive
    torso(108, 64, 110, 34), head(112, 23),
    limb(110, 42, 92, 56), limb(110, 42, 128, 52, true), // runner arms
    arrow(144, 88, 144, 62), // crisp upward drive
  ].join(""),

  // 17-alt. Light A-Skips & Quick-Feet Cadence Taps
  dyn_glute_march__alt: () => [
    floor(),
    limb(104, 58, 98, 102, true), // springy takeoff leg
    limb(104, 58, 136, 54), limb(136, 54, 132, 82), // crisp A-skip knee up, dorsiflexed foot
    target(108, 56, 132, 54),
    torso(104, 58, 108, 28), head(110, 17),
    limb(108, 36, 90, 46), limb(108, 36, 126, 40, true),
    arrow(142, 78, 146, 50), arrow(118, 106, 138, 106),
  ].join(""),

  // 18. Single-Leg Glute Bridge March
  dyn_glute_bridge: () => [
    floor(), mat(36, 184),
    head(56, 104, 7), torso(64, 106, 118, 80), // hips lifted in bridge
    limb(118, 80, 152, 86, true), limb(152, 86, 156, 112, true), // planted bridge foot
    limb(118, 80, 132, 54), limb(132, 54, 152, 60), // lifted marching knee
    targetDot(112, 84, 13, 7, -20), // glutes
    limb(80, 100, 108, 110, true), // arms on mat
    arrow(112, 96, 112, 74), // keep hips level & high
  ].join(""),

  // 18-alt. Standing Wall-Lean Glute Drive March
  dyn_glute_bridge__alt: () => [
    floor(), wall(174),
    limb(112, 64, 84, 112, true), // straight angled standing leg
    limb(112, 64, 140, 68), limb(140, 68, 134, 94), // driven knee up
    target(110, 66, 92, 96), // standing glute drive
    torso(112, 64, 140, 38), head(148, 28), // ~45° lean into wall
    limb(136, 42, 172, 42),
    arrow(144, 84, 148, 62),
  ].join(""),
};

// ---------------------------------------------------------------------------
// STRENGTH & PREHAB EXERCISES (8 exercises)
// ---------------------------------------------------------------------------
const STRENGTH_DIAGRAMS = {
  // 19. Single-Leg Romanian Deadlift
  sl_rdl: () => [
    floor(),
    limb(112, 66, 112, 112), // soft standing leg
    limb(112, 66, 60, 64, true), // extended back balance leg
    target(112, 70, 112, 98), // standing hamstring & glute
    torso(112, 66, 154, 62), head(165, 60, 7), // flat-back hip hinge
    limb(146, 64, 144, 96), // dumbbell/hands hanging straight down
    `<rect x="138" y="95" width="12" height="6" rx="2" class="sd-prop-box"/>`,
    arcArrow(152, 44, 166, 56, 160, 76), // clean hip hinge
  ].join(""),

  // 20. Rear-Foot Elevated (Bulgarian) Split Squat
  split_squat: () => [
    floor(), box(44, 80, 36, 34), // bench behind
    limb(116, 72, 146, 80), limb(146, 80, 146, 112), // front loaded split-squat leg
    limb(116, 72, 98, 96, true), limb(98, 96, 78, 80, true), // rear foot elevated on bench
    target(120, 74, 144, 80), // quad & glute
    torso(116, 72, 120, 40), head(122, 29),
    limb(118, 48, 116, 78),
    arrow(132, 48, 132, 68), // slow 3s eccentric lower
  ].join(""),

  // 21. Seated / Bent-Knee Soleus Calf Raise
  soleus_calf_raise: () => [
    floor(), box(64, 74, 38, 40), // seat/bench
    limb(100, 74, 138, 76), limb(138, 76, 140, 106), // bent knee ~90° heel lifted
    `<line x1="140" y1="106" x2="146" y2="112" class="sd-limb"/>`, // rising onto forefoot
    target(139, 84, 140, 106), // soleus / Achilles
    torso(100, 74, 102, 42), head(104, 31),
    limb(102, 50, 134, 72), // hands/weight on knee
    arrow(156, 106, 156, 82), // raise & slow 3s lower
  ].join(""),

  // 22. Short-Lever Copenhagen Adductor Plank
  copenhagen_adductor: () => [
    floor(), mat(36, 140), box(138, 78, 42, 36), // low bench
    head(58, 76, 7), torso(66, 80, 116, 80), // straight side plank
    limb(74, 80, 72, 112), // bottom forearm support
    limb(116, 80, 156, 78), // top knee resting on bench
    limb(116, 80, 144, 96, true), // bottom leg hovering
    target(118, 82, 144, 80), // inner thigh adductor
    arrow(112, 98, 112, 84), // keep hips lifted
  ].join(""),

  // 23. Wall Tibialis Anterior Raises
  tibialis_raise: () => [
    floor(), wall(76),
    torso(82, 66, 82, 36), head(84, 25), // hips & back leaning on wall
    limb(82, 66, 128, 112), limb(82, 66, 122, 112, true), // heels 30-40cm out
    `<line x1="128" y1="112" x2="136" y2="102" class="sd-limb"/>`, // toes pulled up sharply
    target(110, 92, 126, 108), // anterior shin / tibialis
    limb(82, 44, 94, 66),
    arcArrow(144, 110, 148, 98, 136, 94), // pull toes to shin
  ].join(""),

  // 24. Controlled Eccentric Step-Down
  step_down: () => [
    floor(), box(86, 86, 52, 28), // 15-20cm step
    limb(108, 60, 116, 72), limb(116, 72, 110, 86), // bent stance leg on step
    limb(108, 60, 144, 110, true), // opposite heel tapping floor gently
    target(108, 62, 116, 76), // quad / knee tracking
    torso(108, 60, 112, 30), head(114, 19),
    limb(110, 38, 126, 54),
    arrow(152, 82, 152, 108), // 3s controlled tap
  ].join(""),

  // 25. Supported Single-Leg Hip Hinge & Clamshell Band
  hip_airplane: () => [
    floor(), mat(42, 178),
    head(60, 96, 7), torso(68, 100, 112, 102), // side-lying clamshell/abduction
    limb(112, 102, 144, 108, true), limb(144, 108, 126, 112, true), // bottom bent knee
    limb(112, 102, 142, 78), limb(142, 78, 126, 108), // top knee abducting upward
    strap(134, 86, 136, 108), // mini-band around thighs
    targetDot(112, 98, 13, 7, -15), // glute medius
    arcArrow(152, 104, 158, 88, 148, 72), // controlled abduction
  ].join(""),

  // 26. Slow-Tempo Dead Bug Core Bracing
  dead_bug: () => [
    floor(), mat(34, 186),
    head(56, 104, 7), torso(64, 108, 118, 108), // supine flat lower back
    limb(80, 106, 76, 66, true), // opposite arm up
    limb(80, 106, 44, 96), // extended overhead arm
    limb(118, 108, 122, 78, true), limb(122, 78, 144, 78, true), // bent 90° knee
    limb(118, 108, 174, 98), // opposite leg extending low
    targetDot(94, 106, 16, 6, 0), // braced core
    arrow(156, 86, 176, 92), arrow(56, 84, 38, 90), // opposite reach
  ].join(""),
};

const ALL_DIAGRAMS = {
  ...POST_RUN_DIAGRAMS,
  ...PRE_RUN_DIAGRAMS,
  ...STRENGTH_DIAGRAMS,
};

export function getAvailableDiagramKeys() {
  return Object.keys(ALL_DIAGRAMS);
}

function fallbackDiagram() {
  return [
    floor(),
    limb(110, 66, 98, 112, true),
    limb(110, 66, 124, 112),
    torso(110, 66, 110, 36),
    head(110, 24),
    limb(110, 44, 90, 58),
    limb(110, 44, 130, 58),
  ].join("");
}

export function renderStretchDiagram(id, { isAlt = false, mirror = false, label = "" } = {}) {
  const key = isAlt ? `${id}__alt` : String(id || "");
  const fn = ALL_DIAGRAMS[key] || ALL_DIAGRAMS[id] || fallbackDiagram;
  const inner = fn();
  const body = mirror ? `<g transform="translate(220,0) scale(-1,1)">${inner}</g>` : inner;
  const aria = label ? ` role="img" aria-label="${String(label).replace(/"/g, "&quot;")}"` : ` aria-hidden="true"`;
  return `<svg class="stretch-diagram-svg" viewBox="0 0 220 130" preserveAspectRatio="xMidYMid meet"${aria}>${body}</svg>`;
}
