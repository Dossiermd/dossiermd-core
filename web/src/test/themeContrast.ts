import { readFileSync } from "node:fs";
import postcss from "postcss";
import tailwindcss from "tailwindcss";

export const stylesheet = postcss.parse(readFileSync("src/index.css", "utf8"));
export const accents = ["teal", "green", "blue", "violet", "rose", "orange"];
export const modes = [
  { dark: false, highContrast: true },
  { dark: true, highContrast: true },
];

// Resolve the actual cascade, including accent specificity and BOTH high-contrast blocks.
// jsdom does not resolve custom properties, and print overrides must not enter this palette.
export function declarations(element: Element, rules = stylesheet) {
  const values: Record<string, string> = {};
  const priorities: Record<string, number> = {};
  rules.walkRules((rule) => {
    for (let parent: postcss.AnyNode | undefined = rule.parent; parent; parent = parent.parent) {
      if (parent.type === "atrule" && (parent.name === "media" || parent.name.endsWith("keyframes"))) return;
    }
    const matches = rule.selectors.filter((selector) =>
      !/:-moz-|:-webkit-|::/.test(selector) && element.matches(selector),
    );
    if (!matches.length) return;
    const priority = Math.max(...matches.map((selector) =>
      (selector.replace(/\\./g, "").replace(/:(?:is|not|has)\(/g, "(").match(/\.[\w-]+|\[[^\]]+\]|:[\w-]+/g) ?? []).length,
    ));
    rule.walkDecls(({ prop, value }) => {
      if (priority >= (priorities[prop] ?? -1)) {
        values[prop] = value;
        priorities[prop] = priority;
      }
    });
  });
  return values;
}

export function tokens(dark: boolean, highContrast: boolean, accent = "teal", rules = stylesheet) {
  document.documentElement.className = [dark && "dark", highContrast && "high-contrast"].filter(Boolean).join(" ");
  if (accent === "teal") document.documentElement.removeAttribute("data-accent");
  else document.documentElement.setAttribute("data-accent", accent);
  const values = Object.fromEntries(Object.entries(declarations(document.documentElement, rules))
    .filter(([prop]) => prop.startsWith("--")).map(([prop, value]) => [prop.slice(2), value]));
  const resolve = (value: string): string => value.replace(/var\(--([\w-]+)\)/g, (_, name) => resolve(values[name]));
  return Object.fromEntries(Object.entries(values).map(([name, value]) => [name, resolve(value)]));
}

function rgb(triple: string) {
  const [h, s, l] = triple.replace(/%/g, "").split(/\s+/).map(Number);
  const c = (1 - Math.abs(2 * l / 100 - 1)) * s / 100;
  const x = c * (1 - Math.abs((h / 60) % 2 - 1));
  const m = l / 100 - c / 2;
  const rgb = h < 60 ? [c, x, 0] : h < 120 ? [x, c, 0] : h < 180 ? [0, c, x]
    : h < 240 ? [0, x, c] : h < 300 ? [x, 0, c] : [c, 0, x];
  return rgb.map((v) => v + m);
}

function rgbLuminance(rgb: number[]) {
  const linear = rgb.map((v) => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return linear[0] * 0.2126 + linear[1] * 0.7152 + linear[2] * 0.0722;
}

export function luminance(triple: string) { return rgbLuminance(rgb(triple)); }

export function contrast(foreground: string, background: string) {
  const a = luminance(foreground) + 0.05;
  const b = luminance(background) + 0.05;
  return Math.max(a, b) / Math.min(a, b);
}

/** Text on a surface, both Tailwind palette colours, with an optional translucent wash between. */
export function hexContrast(ink: string, surface: string, wash = surface, alpha = 0) {
  const channels = (hex: string) => [1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16) / 255);
  const under = channels(surface);
  const a = rgbLuminance(channels(ink)) + 0.05;
  const b = rgbLuminance(channels(wash).map((v, i) => v * alpha + under[i] * (1 - alpha))) + 0.05;
  return Math.max(a, b) / Math.min(a, b);
}

// Compile the real utility classes too, so rendered shell/buttons test their actual pairs.
const compiled = (await postcss([tailwindcss("./tailwind.config.js")])
  .process(stylesheet.toString(), { from: "src/index.css" })).root;

export function paintedContrast(element: Element, theme: Record<string, string>) {
  const color = (value: string, under: number[], local: Record<string, string>) => {
    const resolved = value.replace(/var\(--([\w-]+)\)/g, (_, name) => local[`--${name}`] ?? theme[name]);
    const [triple, opacity = "1"] = resolved.replace(/^hsl\(|\)$/g, "").split("/");
    return rgb(triple.trim()).map((channel, i) => channel * Number(opacity) + under[i] * (1 - Number(opacity)));
  };
  const background = (node: Element | null): number[] => {
    if (!node) return rgb(theme.background);
    const under = background(node.parentElement);
    const style = declarations(node, compiled);
    const value = style["background-color"];
    return !value || value === "transparent" || value.startsWith("rgb(0 0 0") ? under : color(value, under, style);
  };
  let ink = element;
  while (!declarations(ink, compiled).color || declarations(ink, compiled).color === "inherit") {
    ink = ink.parentElement!;
  }
  const bg = background(element);
  const style = declarations(ink, compiled);
  const fg = color(style.color, bg, style);
  const a = rgbLuminance(fg) + 0.05;
  const b = rgbLuminance(bg) + 0.05;
  return Math.max(a, b) / Math.min(a, b);
}
