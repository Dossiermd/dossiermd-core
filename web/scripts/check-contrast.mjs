// WCAG contrast checker for the theme palettes.
//
// Parses the HSL design tokens from src/index.css (`:root`, `.dark`, `.high-contrast`,
// `.high-contrast.dark`, and the `[data-accent=...]` blocks), resolves the effective values for
// every accent in light, dark and both high-contrast modes, and reports the contrast ratio for
// the key foreground/background pairs against WCAG AA (4.5 for normal text) and AAA (7.0). The
// operator console's own palette (admin/src/index.css) is measured the same way.
// Run: `node scripts/check-contrast.mjs`.
//
// This is a gate: a pair below its minimum fails `npm run build` and src/index.test.ts. It
// can't judge real reading flow (do a manual screen-reader/zoom pass too).

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const read = (path) => readFileSync(join(here, path), "utf8");

// selector → { token: "H S% L%" or "--other-token" } for HSL-triple and var() custom properties only.
function parseBlocks(textRaw) {
  const text = textRaw.replace(/\/\*[\s\S]*?\*\//g, ""); // strip comments so selector keys are clean
  const blocks = {};
  const re = /([^{}]+)\{([^{}]*)\}/g;
  let m;
  while ((m = re.exec(text))) {
    const sel = m[1].trim();
    const body = m[2];
    const toks = {};
    const tre = /--([\w-]+):\s*(?:(\d+(?:\.\d+)?\s+\d+(?:\.\d+)?%\s+\d+(?:\.\d+)?%)|var\((--[\w-]+)\))\s*;/g;
    let t;
    while ((t = tre.exec(body))) toks[t[1]] = t[2] ?? t[3];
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

function luminance(rgb) {
  const lin = rgb.map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
}

function ratio(fg, bg) {
  const a = luminance(fg) + 0.05;
  const b = luminance(bg) + 0.05;
  return Math.max(a, b) / Math.min(a, b);
}

const B = parseBlocks(read("../src/index.css"));
// Later blocks win, as they do in the cascade (see index.css).
const theme = (selectors, blocks = B) => {
  const merged = Object.assign({}, ...selectors.map((sel) => blocks[sel]));
  const resolve = (v) => (v?.startsWith("--") ? resolve(merged[v.slice(2)]) : v);
  return Object.fromEntries(Object.keys(merged).map((name) => [name, resolve(merged[name])]));
};

// (label, fgToken, bgToken, minimum): UI text + chrome pairs that matter for legibility.
// `[token, alpha, under]` is a translucent `bg-token/NN` wash over an opaque surface.
const PAIRS = [
  ["body text", "foreground", "background", 4.5],
  ["card text", "card-foreground", "card", 4.5],
  ["muted text", "muted-foreground", "background", 4.5],
  ["muted text on chip", "muted-foreground", "muted", 4.5],
  ["tertiary label", "ink-3", "background", 4.5],
  ["tertiary on card", "ink-3", "card", 4.5],
  ["tertiary on chip", "ink-3", "muted", 4.5],
  ["primary button", "primary-foreground", "primary", 4.5],
  ["success fill", "success-foreground", "success", 4.5],
  ["accent chip", "accent-foreground", "accent", 4.5],
  ["link", "primary", "background", 4.5],
  ["link on card", "primary", "card", 4.5],
  ["link on chip", "primary", "muted", 4.5],
  ["soft chip", "primary", ["primary", 0.1, "background"], 4.5],
  ["soft chip on card", "primary", ["primary", 0.15, "card"], 4.5],
  // The sidebar and the mobile Navigation drawer sit on --sidebar, a few steps darker than the page.
  ["sidebar label", "muted-foreground", "sidebar", 4.5],
  ["sidebar tertiary", "ink-3", "sidebar", 4.5],
  ["sidebar link", "primary", "sidebar", 4.5],
  ["sidebar active", "primary", "accent", 4.5],
  // Status inks: verdicts, badges and error lines on every surface they sit on.
  ...["sage", "clay", "ochre", "plum", "steel"].flatMap((ink) => [
    [ink, ink, "background", 4.5],
    [`${ink} on card`, ink, "card", 4.5],
    [`${ink} on chip`, ink, "muted", 4.5],
    [`${ink} on its tint`, ink, `${ink}-tint`, 4.5],
  ]),
  // Warning notes write ordinary text and links on the ochre tint.
  ["text on ochre tint", "foreground", "ochre-tint", 4.5],
  ["muted on ochre tint", "muted-foreground", "ochre-tint", 4.5],
  ["link on ochre tint", "primary", "ochre-tint", 4.5],
  ["success", "success", "background", 4.5],
  ["success on card", "success", "card", 4.5],
  ["success on chip", "success", "muted", 4.5],
  ["error", "destructive", "background", 4.5],
  ["error on card", "destructive", "card", 4.5],
  ["error on chip", "destructive", "muted", 4.5],
  ["error wash", "destructive", ["destructive", 0.1, "background"], 4.5],
  ["error wash on card", "destructive", ["destructive", 0.1, "card"], 4.5],
  ["destructive button", "destructive-foreground", "destructive", 4.5],
  // Solid ticks and count pills.
  ...["sage", "clay", "ochre"].map((fill) => [`${fill} fill`, "background", fill, 4.5]),
];
// The dark theme's selected row is `dark:bg-primary/20`. High contrast replaces it with --accent.
const DARK_PAIRS = [["sidebar active wash", "primary", ["primary", 0.2, "sidebar"], 4.5]];

// The near-black panel behind PageVerdict and TrainingHero, the same in every theme.
const BAND = "38 22% 11%";
const BAND_PAIRS = [
  ...["sage", "clay", "ochre"].map((ink) => [ink, ink, BAND, 4.5]),
  // Never text here: the verdict rail, the ring and the gauge marker.
  ...["steel", "destructive", "teal-bright"].map((ink) => [ink, ink, BAND, 3]),
];

// The operator console has its own palette, light and dark.
const CONSOLE_PAIRS = [
  ["body text", "foreground", "background", 4.5],
  ["card text", "card-foreground", "card", 4.5],
  ["muted text", "muted-foreground", "background", 4.5],
  ["muted text on card", "muted-foreground", "card", 4.5],
  ["muted text on chip", "muted-foreground", "muted", 4.5],
  ...["primary", "destructive", "success"].flatMap((ink) => [
    [ink, ink, "background", 4.5],
    [`${ink} on card`, ink, "card", 4.5],
    [`${ink} on chip`, ink, "muted", 4.5],
    [`${ink} wash`, ink, [ink, 0.1, "background"], 4.5],
    [`${ink} badge`, ink, [ink, 0.15, "card"], 4.5],
    [`${ink} fill`, `${ink}-foreground`, ink, 4.5],
  ]),
];

let failures = 0;
function report(name, tokens, pairs) {
  const color = (token) => {
    if (token === BAND) return hslToRgb(BAND);
    if (!tokens[token]) throw new Error(`${name}: --${token} is not an HSL colour`);
    return hslToRgb(tokens[token]);
  };
  const paint = (bg) => {
    if (typeof bg === "string") return color(bg);
    const [token, alpha, under] = bg;
    return color(token).map((v, i) => v * alpha + color(under)[i] * (1 - alpha));
  };
  console.log(`\n${name}`);
  for (const [label, fg, bg, min] of pairs) {
    const r = ratio(color(fg), paint(bg));
    if (r < min) failures++;
    // Floor, so a failing 4.497 never prints as a passing 4.50.
    const shown = (Math.floor(r * 100) / 100).toFixed(2);
    console.log(`  ${label.padEnd(22)} ${shown.padStart(6)}  ${r >= min ? "AA✓" : "AA✗"} ${r >= 7 ? "AAA✓" : ""}`.trimEnd());
  }
}

const accents = ["teal", ...Object.keys(B).flatMap((sel) => sel.match(/^:root\[data-accent="(\w+)"\]$/)?.[1] ?? [])];
for (const accent of accents) {
  const light = [":root", `:root[data-accent="${accent}"]`];
  const dark = [":root", ".dark", ".dark, .ink-band", `.dark[data-accent="${accent}"]`];
  report(`Accent ${accent}`, theme(light), PAIRS);
  report(`Accent ${accent} (dark)`, theme(dark), [...PAIRS, ...DARK_PAIRS]);
  report(`Accent ${accent} (high contrast)`, theme([...light, ".high-contrast"]), PAIRS);
  report(`Accent ${accent} (dark, high contrast)`, theme([...dark, ".high-contrast.dark"]), PAIRS);
}

report("Dark band", theme([":root", ".dark, .ink-band"]), BAND_PAIRS);

const consoleBlocks = parseBlocks(read("../../admin/src/index.css"));
report("Operator console", theme([":root"], consoleBlocks), CONSOLE_PAIRS);
report("Operator console (dark)", theme([":root", ".dark"], consoleBlocks), CONSOLE_PAIRS);

console.log(`\n${failures === 0 ? "All checked pairs pass." : failures + " pair(s) below minimum — review above."}`);
// Not process.exit(): it can drop output a reading process has not received yet.
process.exitCode = failures === 0 ? 0 : 1;
