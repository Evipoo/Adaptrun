/**
 * 2D posable runner figure for AdaptRun stretch / drill diagrams.
 *
 * Every body part is a smooth silhouette generated from an anatomical width
 * profile (calf belly, quad sweep, glutes, chest) laid along a bone, so edges are
 * clean at any size. Poses are short joint-angle / end-target specs, solved with
 * two-bone IK so knees and elbows always bend the anatomical way.
 *
 * World units: stature ~168, floor at y = 0, +y down, the figure faces +x.
 * Angles are absolute screen degrees: 0 = right, 90 = down, -90 = up, 180 = left.
 *
 * Draw order is per limb "chain" (far arm, far leg, torso, near leg, near arm by
 * default). Each chain is outlined as one union: all ink strokes first, then all
 * fills on top, so joints inside a chain never show seams while limbs in front of
 * the torso keep a crisp contour.
 */

export const VIEW_W = 360;
export const VIEW_H = 225;

export const BODY = {
  thigh: 41.5,
  shin: 41.5,
  ankleH: 6.3,
  upperArm: 30.5,
  forearm: 25,
  hand: 16.5,
  pelvis: 16,
  chest: 39,
  neck: 8.5,
  shoulderT: 0.84,
  shoulderHalf: 15.5,
  hipHalf: 8.5,
};

// ---------------------------------------------------------------- vectors
const D2R = Math.PI / 180;
const add = (a, b) => [a[0] + b[0], a[1] + b[1]];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1]];
const mul = (a, k) => [a[0] * k, a[1] * k];
const vlen = (a) => Math.hypot(a[0], a[1]);
const norm = (a) => {
  const l = vlen(a);
  return l > 1e-9 ? [a[0] / l, a[1] / l] : [1, 0];
};
const dir = (deg) => [Math.cos(deg * D2R), Math.sin(deg * D2R)];
const angOf = (a) => Math.atan2(a[1], a[0]) / D2R;
const lerp = (a, b, t) => a + (b - a) * t;
const perp = (d) => [d[1], -d[0]];
const rot = (p, deg) => {
  const c = Math.cos(deg * D2R);
  const s = Math.sin(deg * D2R);
  return [p[0] * c - p[1] * s, p[0] * s + p[1] * c];
};
/** Anterior direction for an "up-pointing" segment (torso, neck, head). */
const antUp = (d) => [-d[1], d[0]];

/** Point between a and b at t, plus an optional offset. */
const lerp2 = (a, b, t, off = [0, 0]) => [a[0] + (b[0] - a[0]) * t + off[0], a[1] + (b[1] - a[1]) * t + off[1]];

export const vec = { add, sub, mul, len: vlen, norm, dir, ang: angOf, rot, lerp2 };

// ---------------------------------------------------------------- anatomy profiles
// [t along bone, anterior half-width, posterior half-width]
// Limbs: anterior = knee-cap / biceps side. Torso: anterior = chest / belly side.
const PROF = {
  thigh: [[0, 6.2, 7.2], [0.14, 8.4, 8.9], [0.42, 8.2, 7.7], [0.74, 6.6, 6.0], [0.93, 5.5, 5.1], [1, 5.3, 5.0]],
  shin: [[0, 5.2, 5.0], [0.1, 4.7, 5.9], [0.3, 4.2, 7.0], [0.56, 3.6, 5.0], [0.84, 2.9, 3.1], [1, 3.0, 3.2]],
  upperArm: [[0, 5.5, 5.9], [0.2, 4.9, 5.2], [0.5, 4.7, 4.5], [0.86, 3.7, 3.8], [1, 3.5, 3.7]],
  forearm: [[0, 3.5, 3.8], [0.24, 4.0, 4.2], [0.7, 3.0, 3.0], [1, 2.5, 2.6]],
  hand: [[0, 2.4, 2.5], [0.32, 3.2, 2.9], [0.72, 2.9, 2.6], [1, 2.2, 1.9]],
  pelvis: [[-0.55, 5.0, 5.4], [-0.26, 8.2, 11.0], [0.1, 9.0, 12.4], [0.5, 9.2, 10.4], [1, 9.0, 8.6]],
  chest: [[0, 9.0, 8.4], [0.3, 9.8, 9.2], [0.58, 11.2, 10.0], [0.8, 10.4, 9.8], [0.93, 7.6, 8.6], [1, 5.6, 6.4]],
  neck: [[0, 5.0, 5.4], [0.5, 4.4, 4.3], [1, 4.3, 4.2]],
  // front-view (symmetric) torso widths, blended in by twist
  pelvisFront: [[-0.55, 8.5, 8.5], [-0.26, 14.0, 14.0], [0.1, 15.2, 15.2], [0.5, 13.8, 13.8], [1, 12.8, 12.8]],
  chestFront: [[0, 13.0, 13.0], [0.3, 13.8, 13.8], [0.6, 15.2, 15.2], [0.8, 17.0, 17.0], [0.92, 16.6, 16.6], [1, 8.6, 8.6]],
};

function profAt(prof, t) {
  if (t <= prof[0][0]) return [prof[0][1], prof[0][2]];
  for (let i = 1; i < prof.length; i++) {
    if (t <= prof[i][0]) {
      const k = (t - prof[i - 1][0]) / (prof[i][0] - prof[i - 1][0]);
      return [lerp(prof[i - 1][1], prof[i][1], k), lerp(prof[i - 1][2], prof[i][2], k)];
    }
  }
  const last = prof[prof.length - 1];
  return [last[1], last[2]];
}

function blendProf(side, front, k) {
  if (k <= 0) return side;
  return side.map((r, i) => {
    const t = r[0];
    const f = profAt(front, t);
    return [t, lerp(r[1], f[0], k), lerp(r[2], f[1], k)];
  }).concat(front.filter((r) => !side.some((s) => Math.abs(s[0] - r[0]) < 1e-6)).map((r) => {
    const s = profAt(side, r[0]);
    return [r[0], lerp(s[0], r[1], k), lerp(s[1], r[2], k)];
  })).sort((a, b) => a[0] - b[0]);
}

// ---------------------------------------------------------------- shapes
/**
 * Closed silhouette for one bone segment.
 * Returns { pts, corner:Set, hide:boolean[] } — hide marks the proximal cap
 * (used to suppress the cap's ink line where it tucks into the torso).
 */
function segShape(A, B, prof, sign, o = {}) {
  const t0 = o.t0 ?? prof[0][0];
  const t1 = o.t1 ?? prof[prof.length - 1][0];
  const inflate = o.inflate ?? 0;
  const sym = o.sym ?? false;
  const capA = o.capA ?? true;
  const capB = o.capB ?? true;
  const d = sub(B, A);
  const L = vlen(d);
  const u = L > 1e-6 ? mul(d, 1 / L) : norm(o.fallbackDir || [0, 1]);
  const n = mul(perp(u), sign);
  const W = (t) => {
    let [a, p] = profAt(prof, t);
    if (sym) a = p = (a + p) / 2;
    return [a + inflate, p + inflate];
  };
  const base = (t) => add(A, mul(d, t));
  const ts = [t0];
  for (const r of prof) if (r[0] > t0 + 1e-3 && r[0] < t1 - 1e-3) ts.push(r[0]);
  ts.push(t1);

  const pts = [];
  const corner = new Set();
  const hide = [];
  const push = (p, { c = false, h = false } = {}) => {
    if (c) corner.add(pts.length);
    hide.push(h);
    pts.push(p);
  };
  const hideT = o.hideT ?? 0.16;

  ts.forEach((t, i) => {
    const [a] = W(t);
    push(add(base(t), mul(n, a)), { c: (!capA && i === 0) || (!capB && i === ts.length - 1), h: t - t0 < hideT });
  });
  const arc = (t, from, to, h) => {
    const [a, p] = W(t);
    const r = (a + p) / 2;
    const c = add(base(t), mul(n, (a - p) / 2));
    const steps = 6;
    for (let k = 1; k < steps; k++) {
      const phi = lerp(from, to, k / steps);
      push(add(c, add(mul(n, Math.cos(phi) * r), mul(u, Math.sin(phi) * r))), { h });
    }
  };
  if (capB) arc(t1, 0, Math.PI, false);
  for (let i = ts.length - 1; i >= 0; i--) {
    const t = ts[i];
    const [, p] = W(t);
    push(sub(base(t), mul(n, p)), { c: (!capA && i === 0) || (!capB && i === ts.length - 1), h: t - t0 < hideT });
  }
  if (capA) arc(t0, Math.PI, 2 * Math.PI, true);
  if (!o.hideCapA) hide.fill(false);
  return { pts, corner, hide };
}

/** Lens-shaped highlight hugging one side of a segment (muscle belly). */
function muscleShape(A, B, prof, sign, side, t0, t1, depth = 1.0, sym = false) {
  const d = sub(B, A);
  const L = vlen(d);
  const u = L > 1e-6 ? mul(d, 1 / L) : [0, 1];
  const n = mul(perp(u), sign);
  const steps = 7;
  const outer = [];
  const inner = [];
  for (let k = 0; k <= steps; k++) {
    const s = k / steps;
    const t = lerp(t0, t1, s);
    let [a, p] = profAt(prof, t);
    if (sym) a = p = (a + p) / 2;
    const b = add(A, mul(d, t));
    const bulge = Math.pow(Math.sin(Math.PI * s), 0.6);
    if (side === 'c') {
      outer.push(add(b, mul(n, a * 0.62 * bulge)));
      inner.push(sub(b, mul(n, p * 0.62 * bulge)));
    } else if (side === 'full') {
      outer.push(add(b, mul(n, a)));
      inner.push(sub(b, mul(n, p)));
    } else {
      const w = side === 'a' ? a : p;
      const sg = side === 'a' ? 1 : -1;
      outer.push(add(b, mul(n, sg * w)));
      inner.push(add(b, mul(n, sg * w * (1 - depth * bulge))));
    }
  }
  const pts = outer.concat(inner.reverse());
  const corner = side === 'full' ? new Set([0, steps, steps + 1, pts.length - 1]) : new Set([0, steps]);
  return { pts, corner };
}

function localShape(origin, angle, local, corners = [], scale = 1) {
  const pts = local.map((p) => add(origin, rot(mul(p, scale), angle)));
  return { pts, corner: new Set(corners) };
}

// head (local: +x = face forward, +y = down, origin = top of neck)
const HEAD_SIDE = [
  [-7.8, -2.6], [-9.6, -8.2], [-8.6, -14.6], [-4.4, -19.4], [1.6, -20.6],
  [6.8, -18.3], [9.4, -13.6], [10.0, -10.2], [10.2, -8.6], [11.3, -6.0], [10.0, -4.4],
  [9.9, -2.2], [9.2, 0.6], [7.2, 2.4], [4.6, 4.8], [-4.4, 4.4],
];
const HAIR_SIDE = [
  [8.9, -14.9], [6.9, -18.9], [1.6, -21.4], [-4.9, -20.1], [-9.3, -15.0], [-10.3, -8.4],
  [-8.6, -3.2], [-6.2, -3.8], [-4.3, -7.0], [-2.4, -11.2], [3.0, -12.6], [6.8, -14.0],
];
const HAIR_SIDE_CORNERS = [0, 6];
const EAR_SIDE = [[-0.7, -9.9], [-2.6, -9.3], [-2.9, -7.0], [-1.9, -5.1], [-0.6, -5.7], [-0.3, -7.8]];
const HEAD_FRONT = [
  [0, -20.8], [6.4, -18.9], [8.7, -12.6], [8.4, -7.0], [7.0, -2.2], [4.0, 1.1], [0, 2.0],
  [-4.0, 1.1], [-7.0, -2.2], [-8.4, -7.0], [-8.7, -12.6], [-6.4, -18.9],
];
const HAIR_FRONT = [
  [-9.1, -10.4], [-8.9, -14.0], [-6.6, -19.4], [0, -21.5], [6.6, -19.4], [8.9, -14.0], [9.1, -10.4],
  [7.6, -13.4], [3.4, -15.2], [-3.4, -15.2], [-7.6, -13.4],
];
const HAIR_BACK = [
  [-9.0, -4.0], [-9.0, -12.6], [-6.6, -19.4], [0, -21.5], [6.6, -19.4], [9.0, -12.6], [9.0, -4.0],
  [6.0, -2.4], [0, -1.6], [-6.0, -2.4],
];

// shoe (local: +x = toe direction, +y = toward sole, origin = ankle joint)
const SHOE = [
  [-3.5, -4.3], [-5.7, -0.6], [-6.5, 3.6], [-5.5, 7.0], [2.0, 7.3], [12.0, 7.2], [18.6, 6.8],
  [21.4, 5.2], [20.6, 2.6], [15.4, 0.3], [8.4, -1.9], [3.3, -4.5],
];
const SHOE_CORNERS = [0, 11];
const SOLE_LINE = [[-6.0, 4.7], [6.0, 4.9], [21.0, 4.4]];
// shoe seen from the front or back (local: +x lateral, +y toward sole)
const SHOE_FRONT = [[-3.6, -3.8], [-5.0, 0.4], [-5.6, 4.6], [-4.6, 6.9], [0, 7.4], [4.6, 6.9], [5.6, 4.6], [5.0, 0.4], [3.6, -3.8]];
const SHOE_FRONT_CORNERS = [0, 8];
const SOLE_LINE_FRONT = [[-5.4, 5.0], [0, 5.7], [5.4, 5.0]];
// arch highlight for plantar-fascia drills
const ARCH = [[-3.5, 6.9], [4, 7.25], [12.5, 7.0], [11.5, 4.6], [4, 4.0], [-2.5, 4.9]];
const SHOE_SCALE = 0.9;
const BALL = [15 * SHOE_SCALE, 7 * SHOE_SCALE];
const HEEL = [-4.5 * SHOE_SCALE, 7 * SHOE_SCALE];
const TOE = [21 * SHOE_SCALE, 5.5 * SHOE_SCALE];

// ---------------------------------------------------------------- kinematics
function ik2(root, target, L1, L2, side) {
  const d = sub(target, root);
  let dist = vlen(d);
  const u = norm(d);
  dist = Math.max(Math.abs(L1 - L2) + 0.05, Math.min(L1 + L2 - 0.05, dist));
  const a = (L1 * L1 - L2 * L2 + dist * dist) / (2 * dist);
  const h = Math.sqrt(Math.max(0, L1 * L1 - a * a));
  const joint = add(add(root, mul(u, a)), mul(perp(u), h * side));
  const end = add(root, mul(u, dist));
  return [joint, end];
}

function solveLeg(hip, s, L1, L2) {
  let knee;
  let ankle;
  if (s.a) {
    knee = add(hip, mul(dir(s.a[0]), L1));
    ankle = add(knee, mul(dir(s.a[1]), L2));
  } else if (s.knee && s.shin !== undefined) {
    knee = s.knee;
    ankle = add(knee, mul(dir(s.shin), L2));
  } else {
    let target = s.ankle;
    if (s.ball) target = sub(s.ball, rot(BALL, s.foot ?? 0));
    if (s.heel) target = sub(s.heel, rot(HEEL, s.foot ?? 0));
    if (s.toe) target = sub(s.toe, rot(TOE, s.foot ?? 0));
    [knee, ankle] = ik2(hip, target, L1, L2, s.bend ?? 1);
  }
  const shinAng = angOf(sub(ankle, knee));
  const foot = s.foot ?? (s.shoe === 'front' ? 0 : shinAng - 90 + (s.ankleFlex ?? 0));
  return { hip, knee, ankle, foot, front: s.shoe === 'front' };
}

function solveArm(shoulder, s, L1, L2) {
  let elbow;
  let wrist;
  if (s.a) {
    elbow = add(shoulder, mul(dir(s.a[0]), L1));
    wrist = add(elbow, mul(dir(s.a[1]), L2));
  } else {
    let target = s.wrist;
    const handLen = BODY.hand * (s.handFs ?? 1);
    if (s.palm) target = sub(s.palm, mul(dir(s.hand ?? 0), handLen * 0.42));
    if (s.tip) target = sub(s.tip, mul(dir(s.hand ?? 0), handLen));
    [elbow, wrist] = ik2(shoulder, target, L1, L2, s.bend ?? -1);
  }
  const hand = s.hand ?? angOf(sub(wrist, elbow));
  return { shoulder, elbow, wrist, hand };
}

// ---------------------------------------------------------------- figure builder
function emptyChain(name, far) {
  return { name, far, items: [], lines: [] };
}

/** Force clockwise winding so overlapping same-colour shapes never cancel under nonzero fill. */
function orient(shape) {
  const { pts } = shape;
  let area = 0;
  for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) area += (pts[j][0] - pts[i][0]) * (pts[j][1] + pts[i][1]);
  if (area <= 0) return shape;
  const n = pts.length;
  return {
    ...shape,
    pts: pts.slice().reverse(),
    hide: shape.hide ? shape.hide.slice().reverse() : undefined,
    corner: new Set([...shape.corner].map((i) => n - 1 - i)),
  };
}

function addShape(chain, shape, cls, opts = {}) {
  chain.items.push({ ...orient(shape), cls, outline: opts.outline ?? true, hideIn: opts.hideIn ?? false });
}

function addLine(chain, pts, cls = 'sf-ln') {
  chain.lines.push({ pts, cls });
}

function hemLine(A, B, prof, sign, t, inflate, sym = false) {
  const d = sub(B, A);
  const u = norm(d);
  const n = mul(perp(u), sign);
  let [a, p] = profAt(prof, t);
  if (sym) a = p = (a + p) / 2;
  const b = add(A, mul(d, t));
  const pa = add(b, mul(n, a + inflate));
  const pp = sub(b, mul(n, p + inflate));
  const mid = add(mul(add(pa, pp), 0.5), mul(u, 0.9));
  return [pa, mid, pp];
}

/**
 * Build the posed figure.
 * spec: {
 *   hip:[x,y], pelvis, chest, neck, head  (absolute degrees)
 *   twist: { pelvis, chest, head }  (-1 back … 0 profile … 1 facing viewer)
 *   legN, legF, armN, armF  (limb specs, see solveLeg / solveArm)
 *   fs: { thighN, shinN, thighF, shinF, upperN, foreN, upperF, foreF, handN, handF }
 *   sym: { legN, legF, armN, armF }  front-view (symmetric) limb silhouettes
 *   muscles: [{ on:'shinN', side:'a'|'p'|'c'|'full', t:[t0,t1], depth }]
 *   order: chain draw order
 *   shirt: 'tee' | 'tank'
 * }
 */
export function buildFigure(spec) {
  const tw = { pelvis: 0, chest: 0, head: 0, ...(spec.twist || {}) };
  const fs = spec.fs || {};
  const sym = spec.sym || {};
  const pelvisAng = spec.pelvis ?? -90;
  const chestAng = spec.chest ?? pelvisAng;
  const neckAng = spec.neck ?? chestAng + 12;
  const headAng = spec.head ?? neckAng - 10;

  const hip = spec.hip;
  const dP = dir(pelvisAng);
  const dC = dir(chestAng);
  const waist = add(hip, mul(dP, BODY.pelvis * (fs.pelvis ?? 1)));
  const neckBase = add(waist, mul(dC, BODY.chest * (fs.chest ?? 1)));
  const atlas = add(neckBase, mul(dir(neckAng), BODY.neck));
  const antP = antUp(dP);
  const antC = antUp(dC);
  const kC = Math.abs(tw.chest);
  const kP = Math.abs(tw.pelvis);
  const shBase = add(add(waist, mul(dC, BODY.chest * (fs.chest ?? 1) * BODY.shoulderT)), mul(antC, 1.2 * (1 - kC)));
  const shoulderN = sub(shBase, mul(antC, BODY.shoulderHalf * tw.chest));
  const shoulderF = add(shBase, mul(antC, BODY.shoulderHalf * tw.chest));
  const hipN = sub(hip, mul(antP, BODY.hipHalf * tw.pelvis));
  const hipF = add(hip, mul(antP, BODY.hipHalf * tw.pelvis));

  const legN = solveLeg(hipN, spec.legN, BODY.thigh * (fs.thighN ?? 1), BODY.shin * (fs.shinN ?? 1));
  const legF = solveLeg(hipF, spec.legF, BODY.thigh * (fs.thighF ?? 1), BODY.shin * (fs.shinF ?? 1));
  const armN = solveArm(shoulderN, spec.armN, BODY.upperArm * (fs.upperN ?? 1), BODY.forearm * (fs.foreN ?? 1));
  const armF = solveArm(shoulderF, spec.armF, BODY.upperArm * (fs.upperF ?? 1), BODY.forearm * (fs.foreF ?? 1));

  const handTip = (arm, f) => add(arm.wrist, mul(dir(arm.hand), BODY.hand * (f ?? 1)));
  const J = {
    hip, waist, neckBase, atlas, hipN, hipF, shoulderN, shoulderF,
    kneeN: legN.knee, ankleN: legN.ankle, kneeF: legF.knee, ankleF: legF.ankle,
    elbowN: armN.elbow, wristN: armN.wrist, elbowF: armF.elbow, wristF: armF.wrist,
    tipN: handTip(armN, fs.handN), tipF: handTip(armF, fs.handF),
    toeN: add(legN.ankle, rot(TOE, legN.foot)), toeF: add(legF.ankle, rot(TOE, legF.foot)),
    heelN: add(legN.ankle, rot(HEEL, legN.foot)), heelF: add(legF.ankle, rot(HEEL, legF.foot)),
    ballN: add(legN.ankle, rot(BALL, legN.foot)), ballF: add(legF.ankle, rot(BALL, legF.foot)),
    head: add(atlas, rot([1, -9.5], headAng + 90)),
    crown: add(atlas, rot([1, -21], headAng + 90)),
  };

  const P = {
    pelvis: blendProf(PROF.pelvis, PROF.pelvisFront, kP),
    chest: blendProf(PROF.chest, PROF.chestFront, kC),
  };
  const segs = {
    pelvis: [hip, waist, P.pelvis, -1, false],
    chest: [waist, neckBase, P.chest, -1, false],
    thighN: [legN.hip, legN.knee, PROF.thigh, 1, !!sym.legN],
    shinN: [legN.knee, legN.ankle, PROF.shin, 1, !!sym.legN],
    thighF: [legF.hip, legF.knee, PROF.thigh, 1, !!sym.legF],
    shinF: [legF.knee, legF.ankle, PROF.shin, 1, !!sym.legF],
    upperN: [armN.shoulder, armN.elbow, PROF.upperArm, 1, !!sym.armN],
    foreN: [armN.elbow, armN.wrist, PROF.forearm, 1, !!sym.armN],
    upperF: [armF.shoulder, armF.elbow, PROF.upperArm, 1, !!sym.armF],
    foreF: [armF.elbow, armF.wrist, PROF.forearm, 1, !!sym.armF],
  };
  const chainOf = { pelvis: 'torso', chest: 'torso', thighN: 'legN', shinN: 'legN', thighF: 'legF', shinF: 'legF', upperN: 'armN', foreN: 'armN', upperF: 'armF', foreF: 'armF' };

  const chains = {
    torso: emptyChain('torso', false),
    legN: emptyChain('legN', false),
    legF: emptyChain('legF', true),
    armN: emptyChain('armN', false),
    armF: emptyChain('armF', true),
  };
  for (const [k, v] of Object.entries(spec.far || {})) if (chains[k]) chains[k].far = v;

  // torso: neck + head skin, shorts, shirt, hair
  const T = chains.torso;
  addShape(T, segShape(neckBase, atlas, PROF.neck, -1), 'sf-skin');
  const headLocal = Math.abs(tw.head) < 0.5 ? HEAD_SIDE : HEAD_FRONT;
  addShape(T, localShape(atlas, headAng + 90, headLocal), 'sf-skin');
  addShape(T, segShape(hip, waist, P.pelvis, -1, { inflate: 0.4, t1: 0.96, capB: false }), 'sf-shorts');
  addShape(T, segShape(waist, neckBase, P.chest, -1, { inflate: 0.7 }), 'sf-top');
  addShape(T, segShape(hip, waist, P.pelvis, -1, { inflate: 0.9, t0: 0.42, capA: false, capB: false }), 'sf-top');
  if (Math.abs(tw.head) < 0.5) {
    addShape(T, localShape(atlas, headAng + 90, HAIR_SIDE, HAIR_SIDE_CORNERS), 'sf-hair');
    T.extras = [{ ...localShape(atlas, headAng + 90, EAR_SIDE), cls: 'sf-skin' }];
  } else if (tw.head > 0) {
    addShape(T, localShape(atlas, headAng + 90, HAIR_FRONT, [0, 6]), 'sf-hair');
  } else {
    addShape(T, localShape(atlas, headAng + 90, HAIR_BACK, [0, 6]), 'sf-hair');
  }
  addLine(T, hemLine(hip, waist, P.pelvis, -1, 0.42, 0.9));

  // legs
  for (const side of ['N', 'F']) {
    const C = chains[`leg${side}`];
    const leg = side === 'N' ? legN : legF;
    const sy = !!sym[`leg${side}`];
    const near = side === 'N';
    addShape(C, segShape(leg.hip, leg.knee, PROF.thigh, 1, { sym: sy, hideCapA: true }), 'sf-skin', { hideIn: near });
    addShape(C, segShape(leg.knee, leg.ankle, PROF.shin, 1, { sym: sy }), 'sf-skin');
    if (leg.front) addShape(C, localShape(leg.ankle, leg.foot, SHOE_FRONT, SHOE_FRONT_CORNERS, SHOE_SCALE), 'sf-shoe');
    else addShape(C, localShape(leg.ankle, leg.foot, SHOE, SHOE_CORNERS, SHOE_SCALE), 'sf-shoe');
    addShape(C, segShape(leg.hip, leg.knee, PROF.thigh, 1, { sym: sy, inflate: 1.0, t1: 0.36, capB: false, hideCapA: true }), 'sf-shorts', { hideIn: near });
    addLine(C, hemLine(leg.hip, leg.knee, PROF.thigh, 1, 0.36, 1.0, sy));
    addLine(C, localShape(leg.ankle, leg.foot, leg.front ? SOLE_LINE_FRONT : SOLE_LINE, [], SHOE_SCALE).pts, 'sf-sole');
  }
  // arms
  for (const side of ['N', 'F']) {
    const C = chains[`arm${side}`];
    const arm = side === 'N' ? armN : armF;
    const sy = !!sym[`arm${side}`];
    const near = side === 'N';
    const tip = side === 'N' ? J.tipN : J.tipF;
    addShape(C, segShape(arm.shoulder, arm.elbow, PROF.upperArm, 1, { sym: sy, hideCapA: true, hideT: 0.36 }), 'sf-skin', { hideIn: near });
    addShape(C, segShape(arm.elbow, arm.wrist, PROF.forearm, 1, { sym: sy }), 'sf-skin');
    addShape(C, segShape(arm.wrist, tip, PROF.hand, 1, { sym: sy, fallbackDir: dir(arm.hand) }), 'sf-skin');
    if (spec.shirt !== 'tank') {
      addShape(C, segShape(arm.shoulder, arm.elbow, PROF.upperArm, 1, { sym: sy, inflate: 1.0, t1: 0.4, capB: false, hideCapA: true, hideT: 0.36 }), 'sf-top', { hideIn: near });
      addLine(C, hemLine(arm.shoulder, arm.elbow, PROF.upperArm, 1, 0.4, 1.0, sy));
    }
  }

  // target-muscle highlights (drawn on top of clothing, inside the silhouette)
  for (const m of spec.muscles || []) {
    if (m.on === 'footN' || m.on === 'footF') {
      const leg = m.on === 'footN' ? legN : legF;
      const C = chains[m.on === 'footN' ? 'legN' : 'legF'];
      C.items.push({ ...orient(localShape(leg.ankle, leg.foot, ARCH, [], SHOE_SCALE)), cls: 'sf-muscle', outline: false });
      continue;
    }
    const sg = segs[m.on];
    if (!sg) continue;
    const [A, B, prof, sign, sy] = sg;
    const shape = muscleShape(A, B, prof, sign, m.side || 'c', m.t[0], m.t[1], m.depth ?? 1.0, sy);
    chains[chainOf[m.on]].items.push({ ...orient(shape), cls: 'sf-muscle', outline: false });
  }

  return { J, chains, order: spec.order || ['armF', 'legF', 'torso', 'legN', 'armN'] };
}

// ---------------------------------------------------------------- SVG emission
const f1 = (v) => (Math.round(v * 10) / 10).toString();
const fp = (p) => `${f1(p[0])} ${f1(p[1])}`;

function tangents(pts, corner, closed = true) {
  const n = pts.length;
  return pts.map((p, i) => {
    if (corner.has(i)) return [0, 0];
    if (!closed && (i === 0 || i === n - 1)) {
      const q = i === 0 ? pts[1] : pts[n - 2];
      return i === 0 ? norm(sub(q, p)) : norm(sub(p, q));
    }
    return norm(sub(pts[(i + 1) % n], pts[(i - 1 + n) % n]));
  });
}

function bezSeg(p, q, tp, tq) {
  const l = vlen(sub(q, p)) / 3;
  return `C${fp(add(p, mul(tp, l)))} ${fp(sub(q, mul(tq, l)))} ${fp(q)}`;
}

function closedPath(pts, corner) {
  const T = tangents(pts, corner, true);
  let d = `M${fp(pts[0])}`;
  for (let i = 0; i < pts.length; i++) {
    const j = (i + 1) % pts.length;
    d += bezSeg(pts[i], pts[j], T[i], T[j]);
  }
  return `${d}Z`;
}

function openPath(pts) {
  if (pts.length === 2) return `M${fp(pts[0])}L${fp(pts[1])}`;
  const T = tangents(pts, new Set(), false);
  let d = `M${fp(pts[0])}`;
  for (let i = 0; i < pts.length - 1; i++) d += bezSeg(pts[i], pts[i + 1], T[i], T[i + 1]);
  return d;
}

/** Outline path for a shape, skipping segments where both ends are hidden. */
function outlinePath(item, hiddenMask) {
  const { pts, corner } = item;
  if (!hiddenMask || !hiddenMask.some(Boolean)) return closedPath(pts, corner);
  const T = tangents(pts, corner, true);
  const n = pts.length;
  let d = '';
  let pen = false;
  // start at a visible point so runs are contiguous
  let start = hiddenMask.findIndex((h) => !h);
  if (start < 0) return '';
  for (let k = 0; k < n; k++) {
    const i = (start + k) % n;
    const j = (i + 1) % n;
    if (hiddenMask[i] && hiddenMask[j]) {
      pen = false;
      continue;
    }
    if (!pen) {
      d += `M${fp(pts[i])}`;
      pen = true;
    }
    d += bezSeg(pts[i], pts[j], T[i], T[j]);
  }
  return d;
}

function pointInPoly(p, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const a = poly[i];
    const b = poly[j];
    if ((a[1] > p[1]) !== (b[1] > p[1]) && p[0] < ((b[0] - a[0]) * (p[1] - a[1])) / (b[1] - a[1]) + a[0]) inside = !inside;
  }
  return inside;
}

function renderChain(chain, torsoPolys) {
  const ol = [];
  for (const it of chain.items) {
    if (!it.outline) continue;
    let mask = null;
    if (it.hideIn && it.hide && torsoPolys.length) {
      mask = it.pts.map((p, i) => it.hide[i] && torsoPolys.some((poly) => pointInPoly(p, poly)));
    }
    ol.push(outlinePath(it, mask));
  }
  let out = `<g class="sf-c${chain.far ? ' sf-far' : ''}"><path class="sf-ol" d="${ol.join('')}"/>`;
  let curCls = null;
  let buf = '';
  const flush = () => {
    if (buf) out += `<path class="${curCls}" d="${buf}"/>`;
    buf = '';
  };
  for (const it of chain.items) {
    if (it.cls !== curCls) {
      flush();
      curCls = it.cls;
    }
    buf += closedPath(it.pts, it.corner);
  }
  flush();
  for (const ex of chain.extras || []) {
    out += `<path class="${ex.cls} sf-detail" d="${closedPath(ex.pts, ex.corner)}"/>`;
  }
  const byCls = {};
  for (const ln of chain.lines) (byCls[ln.cls] ||= []).push(openPath(ln.pts));
  for (const [cls, ds] of Object.entries(byCls)) out += `<path class="${cls}" d="${ds.join('')}"/>`;
  return `${out}</g>`;
}

// ---------------------------------------------------------------- props & arrows
/**
 * Props are world-space descriptors:
 *   { type:'floor' }  { type:'mat', x0, x1 }  { type:'wall', x, side:'r'|'l' }
 *   { type:'box', x, y, w, h }  (y = top)   { type:'bench', x, w, h }
 *   { type:'chair', x, w, h, back:'l'|'r' }  { type:'rail', x, h }
 *   { type:'strap', pts:[...] }  { type:'dumbbell', at, ang }  { type:'band', at, rx, ry, ang }
 *   { type:'roller', at, r }
 */
function propBounds(p) {
  switch (p.type) {
    case 'mat': return [[p.x0, 0], [p.x1, 4]];
    case 'matTop': return [[p.x0, p.y0], [p.x1, p.y1]];
    case 'wallBack': return [];
    case 'box': return [[p.x, p.y], [p.x + p.w, p.y + p.h]];
    case 'bench': return [[p.x, -p.h], [p.x + p.w, 0]];
    case 'chair': return [[p.x, -p.h - (p.backH ?? 40)], [p.x + p.w, 0]];
    case 'rail': return [[p.x - 3, -p.h], [p.x + 3, 0]];
    case 'strap': return p.pts;
    case 'dumbbell': return [add(p.at, [-9, -9]), add(p.at, [9, 9])];
    case 'roller': return [add(p.at, [-p.r, -p.r]), add(p.at, [p.r, p.r])];
    case 'wall': return [[p.x, 0], [p.x + (p.side === 'l' ? -12 : 12), 0]];
    default: return [];
  }
}

function renderProp(p, X, s, floorY) {
  const pt = (q) => fp(X(q));
  switch (p.type) {
    case 'floor':
      return `<line x1="10" y1="${f1(floorY)}" x2="350" y2="${f1(floorY)}" class="sf-floor"/>`;
    case 'mat': {
      const a = X([p.x0, 0]);
      const b = X([p.x1, 4]);
      const x = Math.min(a[0], b[0]);
      return `<rect x="${f1(x)}" y="${f1(a[1])}" width="${f1(Math.abs(b[0] - a[0]))}" height="${f1(b[1] - a[1])}" rx="${f1(2 * s)}" class="sf-mat"/>`;
    }
    case 'matTop': {
      const a = X([p.x0, p.y0]);
      const b = X([p.x1, p.y1]);
      const x = Math.min(a[0], b[0]);
      return `<rect x="${f1(x)}" y="${f1(a[1])}" width="${f1(Math.abs(b[0] - a[0]))}" height="${f1(b[1] - a[1])}" rx="${f1(6 * s)}" class="sf-mat"/>`;
    }
    case 'wallBack': {
      const a = X([p.x0, p.y]);
      const b = X([p.x1, 0]);
      const x = Math.min(a[0], b[0]);
      return `<rect x="${f1(x)}" y="${f1(Math.max(6, a[1]))}" width="${f1(Math.abs(b[0] - a[0]))}" height="${f1(floorY - Math.max(6, a[1]))}" class="sf-wall"/><line x1="${f1(x)}" y1="${f1(floorY)}" x2="${f1(x + Math.abs(b[0] - a[0]))}" y2="${f1(floorY)}" class="sf-wall-edge"/>`;
    }
    case 'wall': {
      const a = X([p.x, 0]);
      const w = 12 * s;
      const left = p.side === 'l';
      const x = left ? a[0] - w : a[0];
      const xe = a[0];
      return `<rect x="${f1(x)}" y="6" width="${f1(w)}" height="${f1(floorY - 6)}" class="sf-wall"/><line x1="${f1(xe)}" y1="6" x2="${f1(xe)}" y2="${f1(floorY)}" class="sf-wall-edge"/>`;
    }
    case 'box': {
      const a = X([p.x, p.y]);
      const b = X([p.x + p.w, p.y + p.h]);
      const x = Math.min(a[0], b[0]);
      return `<rect x="${f1(x)}" y="${f1(a[1])}" width="${f1(Math.abs(b[0] - a[0]))}" height="${f1(b[1] - a[1])}" rx="${f1(1.6 * s)}" class="sf-prop"/>`;
    }
    case 'bench': {
      const th = 6;
      const top = renderProp({ type: 'box', x: p.x, y: -p.h, w: p.w, h: th }, X, s, floorY);
      const legW = 4;
      const l1 = renderProp({ type: 'box', x: p.x + 5, y: -p.h + th, w: legW, h: p.h - th }, X, s, floorY);
      const l2 = renderProp({ type: 'box', x: p.x + p.w - 5 - legW, y: -p.h + th, w: legW, h: p.h - th }, X, s, floorY);
      return l1 + l2 + top;
    }
    case 'chair': {
      const backH = p.backH ?? 40;
      const bx = p.back === 'r' ? p.x + p.w - 4 : p.x;
      const back = renderProp({ type: 'box', x: bx, y: -p.h - backH, w: 4, h: backH + 6 }, X, s, floorY);
      return back + renderProp({ type: 'bench', x: p.x, w: p.w, h: p.h }, X, s, floorY);
    }
    case 'rail': {
      const a = X([p.x, -p.h]);
      const b = X([p.x, 0]);
      return `<line x1="${f1(a[0])}" y1="${f1(a[1])}" x2="${f1(b[0])}" y2="${f1(b[1])}" class="sf-rail"/>`;
    }
    case 'strap':
      return `<path d="M${p.pts.map(pt).join('L')}" class="sf-strap"/>`;
    case 'dumbbell': {
      const c = X(p.at);
      const ang = (p.ang ?? 0);
      const plate = (x) => `<rect x="${f1(-2.2 + x)}" y="-6.5" width="4.4" height="13" rx="1.2"/>`;
      return `<g class="sf-dumbbell" transform="translate(${fp(c)}) rotate(${f1(ang)}) scale(${f1(s)})"><rect x="-8" y="-1.3" width="16" height="2.6" rx="1"/>${plate(-7.5)}${plate(7.5)}</g>`;
    }
    case 'band': {
      const c = X(p.at);
      return `<ellipse cx="${f1(c[0])}" cy="${f1(c[1])}" rx="${f1(p.rx * s)}" ry="${f1(p.ry * s)}" transform="rotate(${f1(p.ang ?? 0)} ${fp(c)})" class="sf-band"/>`;
    }
    case 'roller': {
      const c = X(p.at);
      return `<circle cx="${f1(c[0])}" cy="${f1(c[1])}" r="${f1(p.r * s)}" class="sf-prop"/>`;
    }
    default:
      return '';
  }
}

/** Arrow: { from, to, bend } in world units; bend bows the shaft (+ = left of travel). */
function renderArrow(a, X) {
  const p0 = X(a.from);
  const p2 = X(a.to);
  const mid = mul(add(p0, p2), 0.5);
  const d = sub(p2, p0);
  const L = vlen(d);
  const c = add(mid, mul(perp(norm(d)), -(a.bend ?? 0) * L));
  // tangent at end of quadratic
  const tEnd = norm(sub(p2, c));
  const head = a.head ?? 11;
  const base = sub(p2, mul(tEnd, head * 0.82));
  const n = perp(tEnd);
  const hw = 6.6;
  const shaftEnd = sub(p2, mul(tEnd, head * 0.7));
  // shift control so the shaft stops under the head
  const shaft = `M${fp(p0)}Q${fp(c)} ${fp(shaftEnd)}`;
  const tri = `${fp(p2)} ${fp(add(sub(base, mul(tEnd, head * 0.18)), mul(n, hw)))} ${fp(sub(sub(base, mul(tEnd, head * 0.18)), mul(n, hw)))}`;
  return `<path d="${shaft}" class="sf-arrow-ol"/><path d="${shaft}" class="sf-arrow"/><polygon points="${tri}" class="sf-arrow-head"/>`;
}

// ---------------------------------------------------------------- scene
function chainPoints(chain) {
  const pts = [];
  for (const it of chain.items) pts.push(...it.pts);
  return pts;
}

/**
 * Render a full pose scene to inner-SVG markup for a 360×225 viewBox.
 * scene = figure spec + { props, front, arrows, floor:'floor'|'mat'|false, mat:[x0,x1], wall, flip, fit }
 * props / front / arrows may be functions of the solved joints J.
 */
export function renderScene(scene, debug = null) {
  const fig = buildFigure(scene);
  const { J } = fig;
  const resolve = (v) => (typeof v === 'function' ? v(J) : v) || [];
  const back = resolve(scene.props);
  const front = resolve(scene.front);
  const arrows = resolve(scene.arrows);
  const floorMode = scene.floor ?? 'floor';
  if (floorMode === 'mat' || scene.matTop) {
    let lo = Infinity;
    let hi = -Infinity;
    let top = Infinity;
    let bot = -Infinity;
    for (const k of Object.keys(fig.chains)) {
      for (const p of chainPoints(fig.chains[k])) {
        lo = Math.min(lo, p[0]);
        hi = Math.max(hi, p[0]);
        top = Math.min(top, p[1]);
        bot = Math.max(bot, p[1]);
      }
    }
    if (floorMode === 'mat') back.unshift({ type: 'mat', x0: scene.mat?.[0] ?? lo - 10, x1: scene.mat?.[1] ?? hi + 10 });
    else back.unshift({ type: 'matTop', x0: lo - 12, x1: hi + 12, y0: top - 10, y1: bot + 10 });
  }

  // bounds (world)
  const bpts = [];
  for (const k of Object.keys(fig.chains)) bpts.push(...chainPoints(fig.chains[k]));
  for (const p of back.concat(front)) bpts.push(...propBounds(p));
  for (const a of arrows) bpts.push(a.from, a.to);
  if (floorMode) bpts.push([J.hip[0], floorMode === 'mat' ? 4 : 0]);
  const flip = scene.flip ? -1 : 1;
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const p of bpts) {
    const x = p[0] * flip;
    minX = Math.min(minX, x);
    maxX = Math.max(maxX, x);
    minY = Math.min(minY, p[1]);
    maxY = Math.max(maxY, p[1]);
  }
  const box = { x0: 18, y0: 12, x1: 342, y1: 214, ...(scene.fit?.box || {}) };
  const smax = scene.fit?.smax ?? 1.4;
  const s = Math.min((box.x1 - box.x0) / (maxX - minX), (box.y1 - box.y0) / (maxY - minY), smax);
  const tx = (box.x0 + box.x1) / 2 - (s * (minX + maxX)) / 2 + (scene.fit?.dx ?? 0);
  const ty = (box.y0 + box.y1) / 2 - (s * (minY + maxY)) / 2 + (scene.fit?.dy ?? 0);
  const X = (p) => [tx + s * flip * p[0], ty + s * p[1]];
  const floorY = ty + s * (floorMode === 'mat' ? 4 : 0);
  if (debug) for (const [k, v] of Object.entries(J)) debug[k] = X(v);

  // map every chain point to screen space
  for (const ch of Object.values(fig.chains)) {
    for (const it of ch.items) it.pts = it.pts.map(X);
    for (const ln of ch.lines) ln.pts = ln.pts.map(X);
    for (const ex of ch.extras || []) ex.pts = ex.pts.map(X);
  }
  const torsoPolys = fig.chains.torso.items.filter((it) => it.cls === 'sf-top' || it.cls === 'sf-shorts').map((it) => it.pts);

  let out = '';
  if (floorMode) out += renderProp({ type: 'floor' }, X, s, floorY);
  for (const p of back) out += renderProp(p, X, s, floorY);
  for (const name of fig.order) out += renderChain(fig.chains[name], torsoPolys);
  for (const p of front) out += renderProp(p, X, s, floorY);
  for (const a of arrows) out += renderArrow(a, X);
  return out;
}
