/**
 * Pose library for AdaptRun's Stretches tab: one diagram per drill (44 total).
 *
 * Each entry is a compact pose spec for the 2D figure engine in ./stretch_figure.js
 * (joint angles in absolute screen degrees: 0 = right, 90 = down, -90 = up; world
 * units with the floor at y = 0 and the figure facing +x). The engine turns a spec
 * into a smooth ink-outlined illustration in a 360×225 viewBox.
 *
 * Conventions: N = near limb (drawn in front), F = far limb (drawn behind, darker).
 * `muscles` paints the target muscle green; `arrows` show the movement cue.
 */
import { renderScene, vec } from "./stretch_figure.js";

const { add } = vec;
const VIEWBOX = "0 0 360 225";

// ---------------------------------------------------------------- post-run / daily
const POST_RUN_POSES = {
  // Bent-Knee Wall Soleus & Achilles Stretch
  soleus_wall: {
    hip: [-4, -80], pelvis: -84, chest: -76, neck: -66, head: -80,
    legN: { ankle: [-34, -6.3], foot: 0 },
    legF: { ankle: [24, -6.3], foot: 0 },
    armN: { palm: [59, -122], hand: -90 },
    armF: { palm: [59, -130], hand: -90 },
    muscles: [{ on: "shinN", side: "p", t: [0.3, 0.95], depth: 0.95 }],
    props: [{ type: "wall", x: 62 }],
    arrows: (J) => [{ from: add(J.kneeN, [7, -3]), to: add(J.kneeN, [30, 3]), bend: 0.12 }],
  },

  // Stair-Edge Bent-Knee Soleus Drop
  soleus_wall__alt: {
    hip: [-8, -102], pelvis: -90, chest: -88, neck: -80, head: -90,
    legN: { ball: [-12, -20], foot: -22 },
    legF: { ankle: [12, -26.3], foot: 0 },
    armN: { palm: [49, -122], hand: 0 },
    armF: { a: [96, 86] },
    muscles: [{ on: "shinN", side: "p", t: [0.35, 0.97], depth: 0.95 }],
    props: [{ type: "box", x: -16, y: -20, w: 62, h: 20 }, { type: "rail", x: 52, h: 128 }],
    arrows: (J) => [{ from: add(J.heelN, [-12, -16]), to: add(J.heelN, [-12, 6]), bend: 0 }],
  },

  // Straight-Knee Wall Gastrocnemius Stretch
  gastroc_wall: {
    hip: [-2, -80], pelvis: -78, chest: -73, neck: -64, head: -78,
    legN: { ankle: [-38, -6.3], foot: 0 },
    legF: { ankle: [26, -6.3], foot: 0 },
    armN: { palm: [59, -124], hand: -90 },
    armF: { palm: [59, -131], hand: -90 },
    muscles: [{ on: "shinN", side: "p", t: [0.04, 0.55], depth: 0.95 }],
    props: [{ type: "wall", x: 62 }],
    arrows: (J) => [{ from: add(J.waist, [-30, 2]), to: add(J.waist, [-12, 2]), bend: 0 }],
  },

  // Downward-Dog Single-Leg Calf Pedal
  gastroc_wall__alt: {
    hip: [-5, -78], pelvis: 42, chest: 43, neck: 50, head: 58,
    legN: { ankle: [-38, -6.3], foot: 0 },
    legF: { ball: [-30, 0], foot: 42 },
    armN: { a: [44, 44], hand: 0 },
    armF: { a: [46, 44], hand: 0 },
    muscles: [{ on: "shinN", side: "p", t: [0.04, 0.6], depth: 0.95 }],
    floor: "mat",
    arrows: (J) => [{ from: add(J.heelN, [-12, -26]), to: add(J.heelN, [-12, -4]), bend: 0 }],
  },

  // Half-Kneeling Hip Flexor & Quad Reach
  couch_hip_flexor: {
    hip: [6, -45], pelvis: -94, chest: -92, neck: -82, head: -92,
    legN: { knee: [-4.7, -5], shin: 180, foot: 180 },
    legF: { ankle: [48, -6.3], foot: 0 },
    armN: { a: [-97, -93], hand: -93 },
    armF: { palm: [38, -52], hand: 10 },
    muscles: [{ on: "thighN", side: "a", t: [0.0, 0.62] }],
    floor: "mat",
    arrows: [{ from: [-30, -54], to: [-8, -54], bend: 0 }],
  },

  // Standing Split-Stance Runner's Lunge Reach
  couch_hip_flexor__alt: {
    hip: [-6, -82], pelvis: -94, chest: -92, neck: -82, head: -92,
    legN: { ball: [-48, 0], foot: 36 },
    legF: { ankle: [30, -6.3], foot: 0 },
    armN: { a: [-97, -93], hand: -93 },
    armF: { palm: [8, -86], hand: 100 },
    muscles: [{ on: "thighN", side: "a", t: [0.0, 0.6] }],
    arrows: [{ from: [-32, -86], to: [-12, -86], bend: 0 }],
  },

  // Rear-Foot Elevated Quad Stretch (kneeling, rear instep on a bench)
  quad_couch_elevated: {
    hip: [-12, -46], pelvis: -93, chest: -91, neck: -82, head: -92,
    legN: { knee: [-18, -5], shin: -132, foot: 180 },
    legF: { ankle: [30, -6.3], foot: 0 },
    armN: { palm: [22, -52], hand: 10 },
    armF: { palm: [24, -56], hand: 10 },
    muscles: [{ on: "thighN", side: "a", t: [0.04, 0.86] }],
    floor: "mat",
    props: [{ type: "bench", x: -80, w: 44, h: 30 }],
    arrows: [{ from: [-40, -54], to: [-22, -54], bend: 0 }],
  },

  // Standing Wall-Assisted Quad Heel-to-Glute Pull
  quad_couch_elevated__alt: {
    hip: [-2, -86], pelvis: -91, chest: -89, neck: -80, head: -90,
    legN: { a: [94, -100] },
    legF: { ankle: [2, -6.3], foot: 0 },
    armN: { palm: [-14, -80], hand: 92 },
    armF: { palm: [37, -128], hand: -90 },
    muscles: [{ on: "thighN", side: "a", t: [0.05, 0.9] }],
    props: [{ type: "wall", x: 40 }],
    arrows: (J) => [{ from: add(J.kneeN, [-16, -2]), to: add(J.ankleN, [-16, 6]), bend: -0.25 }],
  },

  // Supine Figure-4 Glute & Piriformis
  figure4_glute: {
    hip: [30, -12.5], pelvis: 180, chest: 176, neck: 178, head: 182,
    legF: { a: [-76, 2] },
    // crossed leg: knee falls out to the side, shin lies across the support thigh, foot past it
    legN: { ankle: [28, -46], bend: -1, foot: -130 },
    armN: { tip: [46, -27], hand: -15 },
    armF: { tip: [49, -31], hand: -15 },
    order: ["armF", "legF", "torso", "armN", "legN"],
    muscles: [{ on: "pelvis", side: "p", t: [-0.45, 0.5] }, { on: "thighN", side: "p", t: [0.0, 0.4] }],
    floor: "mat",
    arrows: (J) => [{ from: add(J.kneeF, [34, -6]), to: add(J.kneeF, [-6, -20]), bend: 0.3 }],
  },

  // Side-Lying Thoracic Open Book (top-down view: chest rotates open to face the ceiling)
  thoracic_open_book: {
    hip: [40, 0], pelvis: 180, chest: 182, neck: 184, head: 186,
    twist: { pelvis: 0, chest: 0.75, head: 0.7 },
    legN: { a: [-88, 2], foot: -86 }, legF: { a: [-96, -4], foot: -92 },
    armF: { a: [-86, -88] },
    armN: { a: [96, 98] },
    order: ["legF", "armF", "torso", "legN", "armN"],
    muscles: [{ on: "chest", side: "c", t: [0.3, 0.9] }],
    floor: false, matTop: true,
    arrows: (J) => [{ from: add(J.shoulderN, [-30, -40]), to: add(J.shoulderN, [-30, 38]), bend: 0.32 }],
  },

  // Knee-to-Wall Ankle Dorsiflexion Mobilization
  ankle_knee_wall: {
    hip: [8, -67], pelvis: -86, chest: -84, neck: -76, head: -88,
    legN: { knee: [43, -45], shin: 113.7, foot: 0 },
    legF: { ball: [-50, 0], foot: 30 },
    armN: { palm: [47, -114], hand: -90 },
    armF: { palm: [47, -121], hand: -90 },
    muscles: [{ on: "shinN", side: "p", t: [0.45, 0.98], depth: 0.95 }],
    props: [{ type: "wall", x: 50 }],
    arrows: (J) => [{ from: add(J.kneeN, [-26, -12]), to: add(J.kneeN, [-6, -9]), bend: 0 }],
  },

  // Half-Kneeling Step-Elevated Ankle Rocks
  ankle_knee_wall__alt: {
    hip: [-16, -46], pelvis: -89, chest: -86, neck: -78, head: -88,
    legN: { ankle: [26, -14.3], foot: 0 },
    legF: { knee: [-24, -5], shin: 180, foot: 180 },
    armN: { palm: [26, -52], hand: 10 },
    armF: { palm: [28, -56], hand: 10 },
    muscles: [{ on: "shinN", side: "p", t: [0.45, 0.98], depth: 0.95 }],
    floor: "mat",
    props: [{ type: "box", x: 14, y: -8, w: 36, h: 8 }],
    arrows: (J) => [{ from: add(J.kneeN, [-2, -16]), to: add(J.kneeN, [20, -12]), bend: 0 }],
  },

  // Standing Heel-Elevated Hamstring Hinge
  hamstring_active_floss__alt: {
    hip: [-22, -80], pelvis: -52, chest: -46, neck: -40, head: -56,
    legN: { heel: [36, -22], foot: -55 },
    legF: { ankle: [-12, -6.3], foot: 0 },
    armN: { palm: [18, -58], hand: 40 },
    armF: { palm: [15, -62], hand: 40 },
    muscles: [{ on: "thighN", side: "p", t: [0.15, 0.85] }],
    props: [{ type: "box", x: 22, y: -22, w: 40, h: 22 }],
    arrows: (J) => [{ from: add(J.hip, [-10, -14]), to: add(J.hip, [-32, -14]), bend: 0 }],
  },

  // Seated Chair Figure-4 Forward Fold
  figure4_glute__alt: {
    hip: [-10, -50], pelvis: -60, chest: -48, neck: -40, head: -52,
    legF: { ankle: [34, -6.3], foot: 0 },
    legN: { a: [-25, 4], foot: -40 }, fs: { thighN: 0.62, shinN: 0.7 },
    armN: { palm: [36, -64], hand: 20 },
    armF: { palm: [32, -62], hand: 20 },
    muscles: [{ on: "pelvis", side: "p", t: [-0.4, 0.5] }, { on: "thighN", side: "p", t: [0.0, 0.45] }],
    props: [{ type: "chair", x: -36, w: 44, h: 40, back: "l" }],
    arrows: (J) => [{ from: add(J.neckBase, [-26, -26]), to: add(J.neckBase, [6, -18]), bend: 0.25 }],
  },

  // Supine Active Hamstring Stretch (strap around the forefoot)
  hamstring_active_floss: {
    hip: [30, -12.5], pelvis: 180, chest: 177, neck: 178, head: 182,
    legN: { a: [-80, -84], foot: -168 },
    legF: { a: [6, 2], foot: -86 },
    armN: { tip: [10, -58], hand: -60 },
    armF: { tip: [13, -54], hand: -60 },
    muscles: [{ on: "thighN", side: "p", t: [0.1, 0.88] }],
    floor: "mat",
    front: (J) => [{ type: "strap", pts: [J.tipF, J.ballN, J.tipN] }],
    arrows: (J) => [{ from: add(J.ankleN, [-22, 8]), to: add(J.ankleN, [-30, -14]), bend: 0.3 }],
  },

  // Seated 90/90 Hip Rotations (front view)
  hip_90_90: {
    hip: [0, -15], pelvis: -90, chest: -90, neck: -90, head: -90,
    twist: { pelvis: 1, chest: 1, head: 1 },
    sym: { legN: true, legF: true, armN: true, armF: true },
    legN: { a: [158, 2], foot: 0 }, legF: { a: [4, -98], shoe: "front", foot: 180 },
    fs: { thighN: 0.6, shinN: 0.95, thighF: 0.92, shinF: 0.32 },
    armN: { a: [116, 104], hand: 100 },
    armF: { a: [64, 76], hand: 80 },
    order: ["legF", "armF", "armN", "torso", "legN"],
    muscles: [{ on: "thighN", side: "c", t: [0.0, 0.7] }, { on: "thighF", side: "c", t: [0.0, 0.5] }],
    floor: "mat",
    arrows: (J) => [{ from: add(J.kneeN, [-2, -26]), to: add(J.kneeF, [2, -26]), bend: 0.22 }],
  },

  // Supine Windshield-Wiper Hip Rotations (top-down view)
  hip_90_90__alt: {
    hip: [40, 0], pelvis: 180, chest: 180, neck: 180, head: 180,
    twist: { pelvis: 1, chest: 1, head: 1 },
    sym: { legN: true, legF: true, armN: true, armF: true },
    legN: { a: [45, -32], foot: 0 }, legF: { a: [39, -46], foot: 0 },
    fs: { thighN: 0.89, shinN: 0.74, thighF: 0.86, shinF: 0.94 },
    armN: { a: [100, 96] },
    armF: { a: [-100, -96] },
    order: ["armF", "armN", "torso", "legF", "legN"],
    muscles: [{ on: "thighN", side: "c", t: [0.0, 0.6] }, { on: "thighF", side: "c", t: [0.0, 0.6] }],
    floor: false, matTop: true,
    arrows: (J) => [{ from: add(J.kneeF, [16, -30]), to: add(J.kneeN, [18, 14]), bend: -0.3 }],
  },

  // Kneeling Plantar Fascia & Big-Toe Extension (toes tucked, sitting back on heels)
  plantar_toe_stretch: {
    hip: [-7, -24], pelvis: -88, chest: -88, neck: -80, head: -90,
    legN: { knee: [30, -5], shin: -170, foot: 100 },
    legF: { knee: [26, -5], shin: -170, foot: 100 },
    armN: { palm: [18, -30], hand: 10 },
    armF: { palm: [15, -32], hand: 10 },
    muscles: [{ on: "footN" }],
    floor: "mat",
    arrows: (J) => [{ from: add(J.hip, [-24, -24]), to: add(J.hip, [-24, -4]), bend: 0 }],
  },

  // Seated Cross-Legged Plantar & Big-Toe Pull
  plantar_toe_stretch__alt: {
    hip: [-10, -50], pelvis: -90, chest: -86, neck: -76, head: -64,
    legF: { ankle: [34, -6.3], foot: 0 },
    legN: { a: [-25, 4], foot: -60 }, fs: { thighN: 0.62, shinN: 0.7 },
    armN: { tip: [57, -73], hand: -30 },
    armF: { palm: [40, -63], hand: 10 },
    muscles: [{ on: "footN" }],
    props: [{ type: "chair", x: -36, w: 44, h: 40, back: "l" }],
    arrows: (J) => [{ from: add(J.toeN, [12, 6]), to: add(J.toeN, [-2, -14]), bend: 0.35 }],
  },

  // Quadruped Thread-the-Needle Thoracic Twist (open position)
  thoracic_open_book__alt: {
    hip: [-22, -47], pelvis: -10, chest: -16, neck: -40, head: -70,
    twist: { chest: 0.8, head: 0.7 },
    legN: { knee: [-22, -5], shin: 180, foot: 180 },
    legF: { knee: [-26, -5], shin: 180, foot: 180 },
    armF: { palm: [30, -3], hand: 0 },
    armN: { a: [-92, -92], hand: -92 },
    order: ["legF", "armF", "torso", "legN", "armN"],
    muscles: [{ on: "chest", side: "c", t: [0.3, 0.9] }],
    floor: "mat",
    arrows: (J) => [{ from: add(J.shoulderN, [32, 4]), to: add(J.shoulderN, [18, -50]), bend: -0.3 }],
  },

  // Quadruped Adductor Rock-Backs (top-down view: hips rocked back, leg out to the side)
  adductor_rockback: {
    hip: [30, 0], pelvis: 180, chest: 180, neck: 180, head: 180,
    twist: { pelvis: -1, chest: -1, head: -1 },
    sym: { legN: true, legF: true, armN: true, armF: true },
    legN: { a: [200, -4], foot: -4 }, legF: { a: [90, 90], foot: 180 },
    fs: { thighN: 0.5, upperN: 0.7, foreN: 0.75, upperF: 0.7, foreF: 0.75 },
    armN: { a: [186, 182] },
    armF: { a: [174, 178] },
    order: ["armF", "armN", "legN", "torso", "legF"],
    muscles: [{ on: "thighF", side: "c", t: [0.0, 0.85] }],
    floor: false, matTop: true,
    arrows: (J) => [{ from: add(J.hip, [-6, -32]), to: add(J.hip, [26, -32]), bend: 0 }],
  },

  // Standing Wide-Stance Lateral Lunge Hold (front view)
  adductor_rockback__alt: {
    hip: [-14, -56], pelvis: -90, chest: -88, neck: -90, head: -90,
    twist: { pelvis: 1, chest: 1, head: 1 },
    sym: { legN: true, legF: true, armN: true, armF: true },
    legN: { a: [138.4, 93], shoe: "front" },
    legF: { ankle: [54, -6.3], shoe: "front", bend: -1 },
    fs: { thighN: 0.43, shinN: 0.91, chest: 0.94 },
    armN: { palm: [-30, -64], hand: 60, bend: -1 },
    armF: { palm: [2, -64], hand: 120, bend: 1 },
    muscles: [{ on: "thighF", side: "c", t: [0.02, 0.6] }],
    arrows: (J) => [{ from: add(J.hip, [14, 22]), to: add(J.hip, [-10, 22]), bend: 0 }],
  },

  // Legs-Up-the-Wall Parasympathetic Reset
  legs_up_breathing: {
    hip: [20, -12.5], pelvis: 180, chest: 177, neck: 178, head: 182,
    legN: { a: [-90, -90], foot: -160 },
    legF: { a: [-93, -93], foot: -162 },
    armN: { palm: [6, -25], hand: 0 },
    armF: { palm: [0, -24], hand: 0 },
    muscles: [{ on: "thighN", side: "p", t: [0.12, 0.9] }, { on: "shinN", side: "p", t: [0.08, 0.7] }],
    floor: "mat",
    props: [{ type: "wall", x: 29 }],
    arrows: (J) => [{ from: add(J.waist, [2, -16]), to: add(J.waist, [2, -36]), bend: 0 }],
  },

  // Calves-on-Chair (90/90) Constructive Rest Breathing
  legs_up_breathing__alt: {
    hip: [20, -12.5], pelvis: 180, chest: 177, neck: 178, head: 182,
    legN: { a: [-90, 0] },
    legF: { a: [-92, -2] },
    armN: { palm: [6, -25], hand: 0 },
    armF: { palm: [0, -24], hand: 0 },
    muscles: [{ on: "thighN", side: "p", t: [0.12, 0.85] }],
    floor: "mat",
    props: [{ type: "chair", x: 26, w: 46, h: 47.5, back: "r" }],
    arrows: (J) => [{ from: add(J.waist, [2, -16]), to: add(J.waist, [2, -36]), bend: 0 }],
  },
};

// ---------------------------------------------------------------- pre-run dynamic
const PRE_RUN_POSES = {
  // Forward / Back Leg Swings (holding a post)
  dyn_leg_swings_fb: {
    hip: [-4, -88], pelvis: -90, chest: -88, neck: -80, head: -90,
    legN: { a: [-30, -18], foot: -100 },
    legF: { ankle: [-2, -6.3], foot: 0 },
    armN: { a: [104, 80] },
    armF: { palm: [26, -112], hand: 0 },
    muscles: [{ on: "thighN", side: "p", t: [0.1, 0.85] }],
    props: [{ type: "rail", x: 30, h: 128 }],
    arrows: (J) => [{ from: add(J.hip, [-46, 72]), to: add(J.ankleN, [10, 18]), bend: 0.32 }],
  },

  // Walking Hamstring Scoops (Toy Soldiers)
  dyn_leg_swings_fb__alt: {
    hip: [-6, -87], pelvis: -84, chest: -76, neck: -68, head: -80,
    legN: { a: [-12, -12], foot: -100 },
    legF: { ankle: [-6, -6.3], foot: 0 },
    armN: { a: [114, 104] },
    armF: { a: [-4, -6], hand: -6 },
    muscles: [{ on: "thighN", side: "p", t: [0.1, 0.88] }],
    arrows: (J) => [{ from: add(J.kneeN, [6, 40]), to: add(J.ankleN, [6, 14]), bend: 0.3 }],
  },

  // Lateral Leg Swings (back view, hands on the wall)
  dyn_leg_swings_lat: {
    hip: [0, -88], pelvis: -90, chest: -90, neck: -90, head: -90,
    twist: { pelvis: -1, chest: -1, head: -1 },
    sym: { legN: true, legF: true, armN: true, armF: true },
    legN: { a: [56, 56], shoe: "front", foot: -34 },
    legF: { ankle: [-8, -6.3], shoe: "front" },
    fs: { upperN: 0.6, foreN: 0.62, upperF: 0.6, foreF: 0.62 },
    armN: { a: [-62, -84], hand: -88 },
    armF: { a: [-118, -96], hand: -92 },
    muscles: [{ on: "thighN", side: "c", t: [0.02, 0.6] }],
    props: [{ type: "wallBack", x0: -80, x1: 80, y: -170 }],
    arrows: (J) => [{ from: add(J.ankleN, [-74, 4]), to: add(J.ankleN, [10, 18]), bend: -0.28 }],
  },

  // Standing Side-to-Side Lateral Lunge Glides (front view)
  dyn_leg_swings_lat__alt: {
    hip: [14, -58], pelvis: -90, chest: -90, neck: -90, head: -90,
    twist: { pelvis: 1, chest: 1, head: 1 },
    sym: { legN: true, legF: true, armN: true, armF: true },
    legN: { ankle: [-46, -6.3], shoe: "front", bend: 1 },
    legF: { a: [41.6, 87], shoe: "front" },
    fs: { thighF: 0.43, shinF: 0.91, chest: 0.94 },
    armN: { palm: [-2, -66], hand: 60, bend: -1 },
    armF: { palm: [30, -66], hand: 120, bend: 1 },
    muscles: [{ on: "thighN", side: "c", t: [0.02, 0.6] }, { on: "thighF", side: "c", t: [0.02, 0.6] }],
    arrows: (J) => [
      { from: add(J.hip, [-8, 24]), to: add(J.hip, [-40, 24]), bend: 0 },
      { from: add(J.hip, [8, 24]), to: add(J.hip, [40, 24]), bend: 0 },
    ],
  },

  // Calf Raises & Ankle Mobility Rocks
  dyn_ankle_rocks: {
    hip: [-2, -95], pelvis: -90, chest: -89, neck: -80, head: -90,
    legN: { ball: [6, 0], foot: 35 },
    legF: { ball: [2, 0], foot: 35 },
    armN: { a: [94, 88] },
    armF: { a: [88, 92] },
    muscles: [{ on: "shinN", side: "p", t: [0.05, 0.85] }],
    arrows: (J) => [{ from: add(J.heelN, [-16, 6]), to: add(J.heelN, [-16, -18]), bend: 0 }],
  },

  // Heel-to-Toe Walks & Light Ankle Pogo Hops (heel-walk step)
  dyn_ankle_rocks__alt: {
    hip: [2, -86], pelvis: -88, chest: -86, neck: -78, head: -88,
    legN: { heel: [24, 0], foot: -32 },
    legF: { heel: [-18, 0], foot: -26 },
    armN: { a: [112, 40] },
    armF: { a: [66, -24] },
    muscles: [{ on: "shinN", side: "a", t: [0.1, 0.8] }],
    arrows: (J) => [{ from: add(J.toeN, [8, 12]), to: add(J.toeN, [8, -12]), bend: 0 }],
  },

  // World's Greatest Lunge + Rotation

  dyn_worlds_greatest: {
    hip: [-4, -42], pelvis: -38, chest: -22, neck: -32, head: -48,
    twist: { chest: 0.8, head: 0.7 },
    legN: { ankle: [42, -6.3], foot: 0 },
    legF: { ball: [-76, 0], foot: 32 },
    armF: { palm: [30, -3], hand: 0 },
    armN: { a: [-98, -98], hand: -98 },
    muscles: [{ on: "thighF", side: "a", t: [0.0, 0.5] }, { on: "thighN", side: "p", t: [0.15, 0.85] }],
    order: ["legF", "armF", "torso", "legN", "armN"],
    floor: "mat",
    arrows: (J) => [{ from: add(J.shoulderN, [26, -6]), to: add(J.shoulderN, [18, -54]), bend: -0.25 }],
  },

  // Standing Reverse Lunge + Overhead Twist
  dyn_worlds_greatest__alt: {
    hip: [-6, -46], pelvis: -92, chest: -90, neck: -82, head: -90,
    twist: { chest: 0.35 },
    legN: { ankle: [32, -6.3], foot: 0 },
    legF: { ball: [-52, 0], foot: 55 },
    armN: { a: [-100, -96], hand: -96 },
    armF: { a: [-82, -86], hand: -86 },
    muscles: [{ on: "thighF", side: "a", t: [0.0, 0.6] }, { on: "chest", side: "c", t: [0.15, 0.7] }],
    floor: "mat",
    arrows: (J) => [{ from: add(J.waist, [-30, -6]), to: add(J.waist, [26, -14]), bend: 0.28 }],
  },

  // High-Knee March to Butt-Kick Transition
  dyn_glute_march: {
    hip: [0, -90], pelvis: -90, chest: -88, neck: -80, head: -90,
    legN: { a: [-6, 88] },
    legF: { ankle: [-2, -6.3], foot: 0 },
    armN: { a: [118, 36] },
    armF: { a: [62, -34] },
    muscles: [{ on: "pelvis", side: "p", t: [-0.4, 0.45] }, { on: "thighN", side: "a", t: [0.05, 0.7] }],
    arrows: (J) => [{ from: add(J.kneeN, [14, 22]), to: add(J.kneeN, [14, -4]), bend: 0 }],
  },

  // Light A-Skips & Quick-Feet Cadence Taps
  dyn_glute_march__alt: {
    hip: [0, -98], pelvis: -88, chest: -86, neck: -78, head: -88,
    legN: { a: [-12, 80], foot: -12 },
    legF: { ball: [0, 0], foot: 30 },
    armN: { a: [124, 30] },
    armF: { a: [56, -40] },
    muscles: [{ on: "pelvis", side: "p", t: [-0.4, 0.45] }, { on: "thighN", side: "a", t: [0.05, 0.7] }],
    arrows: (J) => [{ from: add(J.ankleN, [16, -18]), to: add(J.ankleN, [16, 14]), bend: 0 }],
  },

  // Single-Leg Glute Bridge March
  dyn_glute_bridge: {
    hip: [10, -40], pelvis: 152, chest: 154, neck: 166, head: 174,
    legF: { ankle: [50, -6.3], foot: 0 },
    legN: { a: [-56, 14] },
    armN: { a: [8, 4], hand: 4 },
    armF: { a: [6, 2], hand: 2 },
    order: ["armF", "legF", "torso", "legN", "armN"],
    muscles: [{ on: "pelvis", side: "p", t: [-0.45, 0.5] }, { on: "thighF", side: "p", t: [0.0, 0.45] }],
    floor: "mat",
    arrows: (J) => [{ from: add(J.kneeN, [4, -12]), to: add(J.kneeN, [4, -34]), bend: 0 }],
  },

  // Standing Wall-Lean Glute Drive March
  dyn_glute_bridge__alt: {
    hip: [-5.8, -75.2], pelvis: -48, chest: -48, neck: -44, head: -56,
    legF: { ball: [-55, 0], foot: 40 },
    legN: { a: [-22, 66] },
    armN: { palm: [77, -112], hand: -90 },
    armF: { palm: [77, -119], hand: -90 },
    muscles: [{ on: "pelvis", side: "p", t: [-0.45, 0.5] }, { on: "thighF", side: "p", t: [0.0, 0.4] }],
    props: [{ type: "wall", x: 80 }],
    arrows: (J) => [{ from: add(J.kneeN, [10, 18]), to: add(J.kneeN, [10, -8]), bend: 0 }],
  },
};

// ---------------------------------------------------------------- strength & prehab
const STRENGTH_POSES = {
  // Single-Leg Romanian Deadlift
  sl_rdl: {
    hip: [-6, -84], pelvis: -8, chest: -12, neck: -8, head: -6,
    legN: { ankle: [2, -6.3], foot: 0 },
    legF: { a: [168, 168] },
    armN: { a: [92, 90], hand: 90 },
    armF: { a: [97, 93], hand: 93 },
    muscles: [{ on: "thighN", side: "p", t: [0.08, 0.85] }, { on: "pelvis", side: "p", t: [-0.4, 0.45] }],
    front: (J) => [{ type: "dumbbell", at: add(J.wristN, [0, 7]), ang: 0 }],
    arrows: [{ from: [46, -104], to: [10, -124], bend: 0.22 }],
  },

  // Rear-Foot Elevated (Bulgarian) Split Squat
  split_squat: {
    hip: [-10, -52], pelvis: -88, chest: -84, neck: -76, head: -88,
    legN: { ankle: [28, -6.3], foot: 0 },
    legF: { ankle: [-54, -44], foot: 180 },
    armN: { a: [93, 90], hand: 90 },
    armF: { a: [88, 90], hand: 90 },
    muscles: [{ on: "thighN", side: "a", t: [0.1, 0.85] }, { on: "pelvis", side: "p", t: [-0.4, 0.45] }],
    props: [{ type: "bench", x: -92, w: 44, h: 40 }],
    front: (J) => [{ type: "dumbbell", at: add(J.wristN, [0, 7]), ang: 0 }],
    arrows: (J) => [{ from: add(J.hip, [-30, -18]), to: add(J.hip, [-30, 6]), bend: 0 }],
  },

  // Seated / Bent-Knee Soleus Calf Raise
  soleus_calf_raise: {
    hip: [-14, -52], pelvis: -88, chest: -84, neck: -76, head: -86,
    legN: { ball: [32, 0], foot: 40 },
    legF: { ball: [28, 0], foot: 40 },
    armN: { palm: [22, -66], hand: 10 },
    armF: { palm: [20, -68], hand: 10 },
    muscles: [{ on: "shinN", side: "p", t: [0.35, 0.95], depth: 0.95 }],
    props: [{ type: "bench", x: -42, w: 50, h: 42 }],
    front: (J) => [{ type: "dumbbell", at: add(J.kneeN, [-2, -9]), ang: 0 }],
    arrows: (J) => [{ from: add(J.heelN, [-12, 8]), to: add(J.heelN, [-12, -16]), bend: 0 }],
  },

  // Short-Lever Copenhagen Adductor Plank (front view, top knee on a low bench)
  copenhagen_adductor: {
    hip: [20, -36], pelvis: -164, chest: -164, neck: -160, head: -152,
    twist: { pelvis: 1, chest: 1, head: 1 },
    sym: { legN: true, legF: true, armN: true, armF: true },
    legF: { a: [16, 16], shoe: "front", foot: -74 },
    legN: { a: [36, 166], shoe: "front", foot: 76 },
    fs: { thighN: 0.66, shinN: 0.62, foreN: 0.75 },
    armN: { a: [90, 178], hand: 178 },
    armF: { palm: [14, -54], hand: 30 },
    order: ["legN", "armN", "torso", "legF", "armF"],
    muscles: [{ on: "thighF", side: "c", t: [0.02, 0.9] }],
    floor: "mat",
    props: [{ type: "bench", x: 46, w: 34, h: 30 }],
    arrows: (J) => [{ from: add(J.hip, [0, 30]), to: add(J.hip, [0, 8]), bend: 0 }],
  },

  // Wall Tibialis Anterior Raises (leaning back on a wall, toes pulled up)
  tibialis_raise: {
    hip: [-17.6, -79], pelvis: -96, chest: -99, neck: -90, head: -96,
    legN: { heel: [18, 0], foot: -35 },
    legF: { heel: [14, 0], foot: -35 },
    armN: { a: [96, 92] },
    armF: { a: [92, 92] },
    muscles: [{ on: "shinN", side: "a", t: [0.1, 0.8] }],
    props: [{ type: "wall", x: -30, side: "l" }],
    arrows: (J) => [{ from: add(J.toeN, [10, 10]), to: add(J.toeN, [10, -14]), bend: 0 }],
  },

  // Controlled Eccentric Step-Down
  step_down: {
    hip: [-10, -72], pelvis: -82, chest: -78, neck: -70, head: -84,
    legN: { ankle: [-6, -26.3], foot: 0 },
    legF: { heel: [30, 0], foot: -12 },
    armN: { a: [8, 2], hand: 2 },
    armF: { a: [4, 0], hand: 0 },
    muscles: [{ on: "thighN", side: "a", t: [0.1, 0.85] }],
    props: [{ type: "box", x: -32, y: -20, w: 46, h: 20 }],
    arrows: (J) => [{ from: add(J.heelF, [16, -28]), to: add(J.heelF, [16, -6]), bend: 0 }],
  },

  // Side-Lying Clamshell with Mini-Band (front view)
  hip_airplane: {
    hip: [40, -15], pelvis: 180, chest: 180, neck: 182, head: 186,
    twist: { pelvis: 1, chest: 1, head: 1 },
    sym: { legN: true, legF: true, armN: true, armF: true },
    legN: { a: [4, 0], shoe: "front", foot: -90 },
    legF: { a: [-32.4, 39.5], shoe: "front", foot: -90 },
    fs: { thighN: 0.75, shinN: 0.75, thighF: 0.74 },
    armN: { a: [181, 180], hand: 180 },
    armF: { palm: [26, -40], hand: 60 },
    order: ["armN", "legN", "torso", "legF", "armF"],
    muscles: [{ on: "pelvis", side: "a", t: [-0.4, 0.5] }],
    floor: "mat",
    front: (J) => [{ type: "band", at: vec.lerp2(J.kneeN, J.kneeF, 0.5, [-7, 0]), rx: 5, ry: 22, ang: 8 }],
    arrows: (J) => [{ from: add(J.kneeF, [14, 12]), to: add(J.kneeF, [14, -14]), bend: -0.3 }],
  },

  // Slow-Tempo Dead Bug Core Bracing
  dead_bug: {
    hip: [20, -12.5], pelvis: 180, chest: 177, neck: 178, head: 182,
    armN: { a: [-172, -174], hand: -174 },
    armF: { a: [-90, -90], hand: -90 },
    legN: { a: [-90, 0] },
    legF: { a: [-12, -8] },
    muscles: [{ on: "chest", side: "a", t: [0.0, 0.5] }, { on: "pelvis", side: "a", t: [0.2, 1.0] }],
    floor: "mat",
    arrows: (J) => [{ from: add(J.kneeF, [-6, -16]), to: add(J.ankleF, [6, -16]), bend: 0 }],
  },
};

/** Exposed for tooling (contact sheets / tests). */
export const POSES = { ...POST_RUN_POSES, ...PRE_RUN_POSES, ...STRENGTH_POSES };

const FALLBACK_POSE = {
  hip: [0, -88], pelvis: -90, chest: -90, neck: -80, head: -90,
  legN: { ankle: [6, -6.3], foot: 0 },
  legF: { ankle: [-6, -6.3], foot: 0 },
  armN: { a: [96, 84] },
  armF: { a: [84, 96] },
};

export function getAvailableDiagramKeys() {
  return Object.keys(POSES);
}

const cache = new Map();

function innerFor(key) {
  if (!cache.has(key)) cache.set(key, renderScene(POSES[key] || FALLBACK_POSE));
  return cache.get(key);
}

export function renderStretchDiagram(id, { isAlt = false, mirror = false, label = "" } = {}) {
  const altKey = `${id}__alt`;
  const key = isAlt && POSES[altKey] ? altKey : POSES[String(id || "")] ? String(id) : "__fallback";
  const inner = innerFor(key);
  const body = mirror ? `<g transform="translate(360,0) scale(-1,1)">${inner}</g>` : inner;
  const aria = label ? ` role="img" aria-label="${String(label).replace(/"/g, "&quot;")}"` : ` aria-hidden="true"`;
  return `<svg class="stretch-diagram-svg" viewBox="${VIEWBOX}" preserveAspectRatio="xMidYMid meet"${aria}>${body}</svg>`;
}
