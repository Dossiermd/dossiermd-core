// WCAG contrast checker for the theme palettes.
//
// Parses the HSL design tokens from src/index.css (`:root`, `.dark`, `.high-contrast`,
// `.high-contrast.dark`, and the `[data-accent=...]` blocks), resolves each theme's effective
// values, and reports the contrast ratio for the key foreground/background pairs against
// WCAG AA (4.5 normal text / 3.0 large+UI) and AAA (7.0). Run: `node scripts/check-contrast.mjs`.
//
// This is a guard, not a gate — it surfaces low-contrast pairs to fix; it can't judge real
// reading flow (do a manual screen-reader/zoom pass too).

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "../src/index.css"), "utf8");

// selector → { token: "H S% L%" } for HSL-triple custom properties only.
function parseBlocks(textRaw) {
  const text = textRaw.replace(/\/\*[\s\S]*?\*\//g, ""); // strip comments so selector keys are clean
  const blocks = {};
  const re = /([^{}]+)\{([^{}]*)\}/g;
  let m;
  while ((m = re.exec(text))) {
    const sel = m[1].trim();
    const body = m[2];
    const toks = {};
    const tre = /--([\w-]+):\s*(\d+(?:\.\d+)?\s+\d+(?:\.\d+)?%\s+\d+(?:\.\d+)?%)\s*;/g;
    let t;
    while ((t = tre.exec(body))) toks[t[1]] = t[2];
    if (Object.keys(toks).length) blocks[sel] = { ...(blocks[sel] || {}), ...toks };
  }
  return blocks;
}

function hslToRgb(triple) {
  const [h, s, l] = triple.replace(/%/g, "").split(/\s+/).map(Number);
  const sN = s / 100;
  const lN = l / 100;
  const c = (1 - Math.abs(2 * lN - 1)) * sN;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const mm = lN - c / 2;
  const [r, g, b] = (
    h < 60 ? [c, x, 0]
    : h < 120 ? [x, c, 0]
    : h < 180 ? [0, c, x]
    : h < 240 ? [0, x, c]
    : h < 300 ? [x, 0, c]
    : [c, 0, x]
  ).map((v) => v + mm);
  return [r, g, b];
}

function luminance(triple) {
  const lin = hslToRgb(triple).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
}

function ratio(fg, bg) {
  const a = luminance(fg) + 0.05;
  const b = luminance(bg) + 0.05;
  return (Math.max(a, b) / Math.min(a, b)).toFixed(2);
}

const B = parseBlocks(css);
const root = B[":root"] || {};
const dark = { ...root, ...(B[".dark"] || {}) };
const hcLight = { ...root, ...(B[".high-contrast"] || {}) };
const hcDark = { ...dark, ...(B[".high-contrast.dark"] || {}) };

// (label, fgToken, bgToken, minimum) — UI text + chrome pairs that matter for legibility.
const PAIRS = [
  ["body text", "foreground", "background", 4.5],
  ["muted text", "muted-foreground", "background", 4.5],
  ["primary button", "primary-foreground", "primary", 4.5],
  ["accent chip", "accent-foreground", "accent", 4.5],
  ["card text", "card-foreground", "card", 4.5],
  // The sidebar and the mobile Navigation drawer sit on --sidebar, a few steps darker than the page.
  ["sidebar label", "muted-foreground", "sidebar", 4.5],
  ["sidebar active", "primary", "accent", 4.5],
];

let failures = 0;
function report(name, theme) {
  console.log(`\n${name}`);
  for (const [label, fg, bg, min] of PAIRS) {
    if (!theme[fg] || !theme[bg]) continue;
    const r = Number(ratio(theme[fg], theme[bg]));
    const aa = r >= min ? "AA✓" : "AA✗";
    const aaa = r >= 7 ? "AAA✓" : "   ";
    if (r < min) failures++;
    console.log(`  ${label.padEnd(16)} ${String(r).padStart(6)}  ${aa} ${aaa}`);
  }
}

report("Light", root);
report("Dark", dark);
report("High contrast (light)", hcLight);
report("High contrast (dark)", hcDark);

// Accent palettes: primary button text + the accent ring/link against the page background.
for (const sel of Object.keys(B)) {
  const am = sel.match(/^(\.dark)?\[data-accent="(\w+)"\]$/);
  if (!am) continue;
  const isDark = !!am[1];
  const base = isDark ? dark : root;
  const theme = { ...base, ...B[sel] };
  const label = `Accent ${am[2]}${isDark ? " (dark)" : ""}`;
  const pairs = [];
  if (theme["primary-foreground"] && theme.primary)
    pairs.push(["primary button", Number(ratio(theme["primary-foreground"], theme.primary)), 4.5]);
  if (theme.primary && theme.background)
    pairs.push(["accent on bg", Number(ratio(theme.primary, theme.background)), 3.0]);
  console.log(`\n${label}`);
  for (const [l, r, min] of pairs) {
    if (r < min) failures++;
    console.log(`  ${l.padEnd(16)} ${String(r).padStart(6)}  ${r >= min ? "✓" : "✗ (min " + min + ")"}`);
  }
}

console.log(`\n${failures === 0 ? "All checked pairs pass." : failures + " pair(s) below minimum — review above."}`);
process.exit(failures === 0 ? 0 : 1);
