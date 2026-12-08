/**
 * Contact sheet + joint inspector for AdaptRun stretch diagrams.
 *
 * Usage (from repo root):
 *   node .agents/skills/stretch-pose-diagrams/scripts/contact_sheet.mjs <out.html> [key,key,...]
 *   node .agents/skills/stretch-pose-diagrams/scripts/contact_sheet.mjs --joints <key>
 *
 * The sheet shows each pose at fullscreen size (240px), card size (140px) and the
 * library thumbnail size (82px, mirrored for the Right side), styled with the real
 * `.sf-*` rules from frontend/styles.css. Open it with html_preview (or any browser).
 * `--joints` prints the solved world-space joint positions for one pose, which is
 * the quickest way to place props, hands and arrows precisely.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");
const imp = (rel) => import(pathToFileURL(path.join(root, rel)).href);
const { POSES, renderStretchDiagram } = await imp("frontend/js/stretch_diagrams.js");
const { buildFigure } = await imp("frontend/js/stretch_figure.js");

const args = process.argv.slice(2);
if (args[0] === "--joints") {
  const spec = POSES[args[1]];
  if (!spec) throw new Error(`Unknown pose key: ${args[1]}`);
  const { J } = buildFigure(spec);
  for (const [k, v] of Object.entries(J)) console.log(k.padEnd(10), v.map((n) => n.toFixed(1)).join(", "));
  process.exit(0);
}

const [outPath, only] = args;
if (!outPath) throw new Error("Usage: contact_sheet.mjs <out.html> [key,key,...] | --joints <key>");
const keys = only ? only.split(",") : Object.keys(POSES);
const styles = fs.readFileSync(path.join(root, "frontend/styles.css"), "utf8");
const sfCss = styles.match(/\/\* Pose figure[\s\S]*?\.sf-arrow-head[^}]*}/)?.[0] ?? "";

const svg = (k, mirror) => {
  const alt = k.endsWith("__alt");
  return renderStretchDiagram(alt ? k.slice(0, -5) : k, { isAlt: alt, mirror });
};
const frame = (k, h, mirror = false) => `<div class="fr" style="height:${h}px;width:${Math.round(h * 1.6)}px">${svg(k, mirror)}</div>`;

let cells = "";
for (const k of keys) {
  if (!POSES[k]) throw new Error(`Unknown pose key: ${k}`);
  cells += `<section><h3>${k}</h3><div class="row">${frame(k, 240)}<div class="col">${frame(k, 140)}${frame(k, 82, true)}</div></div></section>`;
}

fs.writeFileSync(outPath, `<!doctype html><html><head><meta charset="utf-8"><style>
:root { --amber: #d4a359; }
body { background: #1b2113; color: #d8dcc8; font: 12px system-ui, sans-serif; margin: 0; padding: 10px; }
section { background: #20271a; border-radius: 8px; padding: 8px; margin-bottom: 10px; }
h3 { margin: 0 0 6px; font-size: 12px; }
.row { display: flex; gap: 8px; align-items: flex-start; } .col { display: flex; flex-direction: column; gap: 8px; }
.fr { background: radial-gradient(ellipse 85% 85% at 50% 48%, #3c482c 0%, #262f1a 72%, #1d2414 100%);
  border: 1px solid rgba(92, 108, 66, 0.55); border-radius: 10px; overflow: hidden; }
.stretch-diagram-svg { width: 100%; height: 100%; display: block; }
${sfCss}
</style></head><body>${cells}</body></html>`);
console.log(`Wrote ${outPath} (${keys.length} poses)`);
