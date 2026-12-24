import { spawnSync } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import colors from "tailwindcss/colors";
import { afterEach, describe, expect, it } from "vitest";
import { buttonVariants } from "@/components/ui/button";
import { severityBadgeClass } from "@/lib/questionnaires";
import { ACCENTS } from "@/providers/ThemeProvider";
import { accents, contrast, hexContrast, declarations, luminance, modes, paintedContrast, stylesheet, tokens } from "./test/themeContrast";

afterEach(() => {
  document.documentElement.className = "";
  document.documentElement.removeAttribute("data-accent");
  document.body.replaceChildren();
});

describe("theme contrast", () => {
  it("clears AA for every text pair in every theme", () => {
    const { status, stdout, stderr } = spawnSync(process.execPath, ["scripts/check-contrast.mjs"], { encoding: "utf8" });
    expect(status, `${stdout}${stderr}`).toBe(0);
    const checked = stdout.match(/^Accent .+$/gm);
    expect(checked).toEqual(accents.flatMap((accent) =>
      ["", " (dark)", " (high contrast)", " (dark, high contrast)"].map((mode) => `Accent ${accent}${mode}`)));
    expect(stdout.match(/^(Dark|Operator) .+$/gm)).toEqual(["Dark band", "Operator console", "Operator console (dark)"]);
  });

  // check-contrast.mjs only measures the theme's tokens, so status text may not use a raw Tailwind
  // colour (text-amber-600 read 3.1:1 on a card).
  it("writes status text in the theme's colours only", () => {
    const measuredElsewhere = [
      "src/lib/questionnaires.ts", // the five severity badges, measured below
      "src/pages/EmergencyCardPage.tsx", // always a white card, measured below
    ];
    const raw = /\btext-(?:red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}\b/g;
    const found = ["src", "../viewer/src", "../shared/src"].flatMap((root) =>
      (readdirSync(root, { recursive: true }) as string[])
        .filter((file) => /\.(tsx?|css)$/.test(file) && !/\.test\.tsx?$/.test(file))
        .map((file) => `${root}/${file}`))
      .filter((file) => !measuredElsewhere.includes(file))
      .flatMap((file) => (readFileSync(file, "utf8").match(raw) ?? []).map((name) => `${file}: ${name}`));
    expect(found, "use text-ochre, text-destructive, text-success or text-steel").toEqual([]);
  });

  it("keeps the severity badges and the emergency card's warning label readable", () => {
    const shade = (classes: string, prefix: string) => {
      const [, hue, step] = classes.match(new RegExp(`(?:^| )${prefix}-([a-z]+)-(\\d+)`))!;
      return (colors as unknown as Record<string, Record<string, string>>)[hue][step];
    };
    for (const severity of ["none", "low", "moderate", "high", "severe"]) {
      const badge = severityBadgeClass(severity);
      for (const theme of ["", "dark:"]) {
        expect(hexContrast(shade(badge, `${theme}text`), shade(badge, `${theme}bg`)), `${theme}${severity}`)
          .toBeGreaterThanOrEqual(4.5);
      }
    }
    const card = readFileSync("src/pages/EmergencyCardPage.tsx", "utf8");
    expect(card.match(/\btext-red-\d+/g)).toEqual(["text-red-700"]);
    expect(card).toContain("bg-red-600/10");
    expect(hexContrast(colors.red[700], "#ffffff", colors.red[600], 0.1)).toBeGreaterThanOrEqual(4.5);
  });

  it("prints readable text on white paper from every theme", () => {
    const printed = stylesheet.clone();
    printed.walkAtRules("media", (rule) => { if (rule.params === "print") rule.replaceWith(rule.nodes!); });
    for (const accent of accents) for (const dark of [false, true]) for (const highContrast of [false, true]) {
      const theme = tokens(dark, highContrast, accent, printed);
      for (const [ink, paper] of [
        ["foreground", "card"], ["muted-foreground", "card"], ["ink-3", "card"], ["success", "card"],
        ["destructive", "card"], ["destructive-foreground", "destructive"],
        ...["sage", "clay", "ochre", "plum", "steel"].flatMap((status) => [[status, "card"], [status, `${status}-tint`]]),
        ["primary", "card"], ["primary", "accent"], ["primary-foreground", "primary"],
      ]) {
        expect(contrast(theme[ink], theme[paper]), `${ink} on ${paper}: ${accent}, dark ${dark}, high contrast ${highContrast}`)
          .toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it("shows each accent's real colour in the picker", () => {
    for (const { value, swatch } of ACCENTS.filter(({ value }) => value !== "teal")) {
      expect(swatch, value).toBe(`hsl(${tokens(false, false, value).primary})`);
    }
  });
});

describe("high-contrast theme", () => {
  it("gives every high-contrast override an explicit dark counterpart", () => {
    const properties = (selector: string) => {
      const names: string[] = [];
      stylesheet.walkRules((rule) => {
        if (rule.selectors.includes(selector)) rule.walkDecls(/^--/, ({ prop }) => { names.push(prop); });
      });
      return names.sort();
    };
    expect(properties(".high-contrast.dark")).toEqual(properties(".high-contrast"));
  });

  for (const mode of modes) {
    it.each(accents)(`keeps ${mode.dark ? "dark" : "light"} high-contrast %s surfaces and text readable`, (accent) => {
      const theme = tokens(mode.dark, mode.highContrast, accent);
      for (const background of ["background", "card", "popover", "muted", "sidebar"]) {
        expect(luminance(theme[background]), background)[mode.dark ? "toBeLessThan" : "toBeGreaterThan"](0.5);
        for (const foreground of ["foreground", "muted-foreground", "ink-3"]) {
          expect(contrast(theme[foreground], theme[background]), `${foreground} on ${background}`)
            .toBeGreaterThanOrEqual(7);
        }
      }
      expect(luminance(theme["calendar-outside"]))[mode.dark ? "toBeLessThan" : "toBeGreaterThan"](0.5);
      for (const [foreground, background] of [
        ["card-foreground", "card"], ["popover-foreground", "popover"],
        ["secondary-foreground", "secondary"], ["accent-foreground", "accent"],
      ]) {
        expect(contrast(theme[foreground], theme[background]), `${foreground} on ${background}`).toBeGreaterThanOrEqual(4.5);
      }
      for (const background of ["background", "card", "popover", "muted", "sidebar"]) {
        for (const edge of ["border", "input"]) {
          expect(contrast(theme[edge], theme[background]), `${edge} on ${background}`).toBeGreaterThanOrEqual(3);
        }
        expect(contrast(theme.ring, theme[background]), `focus ring on ${background}`).toBeGreaterThanOrEqual(7);
      }
      expect(theme["shadow-card"]).toBe("none");
    });

    it.each(accents)(`keeps the default/primary button readable in ${mode.dark ? "dark" : "light"} high contrast for %s`, (accent) => {
      const theme = tokens(mode.dark, true, accent);
      const button = document.createElement("button");
      button.className = buttonVariants();
      document.body.append(button);
      expect(paintedContrast(button, theme)).toBeGreaterThanOrEqual(4.5);
    });

    it.each(accents.flatMap((accent) => [["nav-row", accent], ["nav-tab", accent]] as const))(`uses readable text on the selected ${mode.dark ? "dark" : "light"} high-contrast %s for %s`, (kind, accent) => {
      const theme = tokens(mode.dark, true, accent);
      const row = document.createElement("a");
      row.className = `${kind} text-primary`;
      row.setAttribute("aria-current", "page");
      document.body.append(row);
      const selected = declarations(row);
      const resolve = (value: string) => theme[value.match(/var\(--([\w-]+)\)/)![1]];
      expect(selected.color).toBeDefined();
      expect(selected["background-color"]).toBeDefined();
      expect(contrast(resolve(selected.color), resolve(selected["background-color"]))).toBeGreaterThanOrEqual(4.5);
      row.removeAttribute("aria-current");
      expect(declarations(row)["background-color"]).toBeUndefined();
      expect(declarations(row).color).toBeDefined();
      expect(contrast(resolve(declarations(row).color), theme.sidebar)).toBeGreaterThanOrEqual(4.5);
      tokens(mode.dark, false, accent);
      expect(declarations(row).color).toBeUndefined();
      expect(declarations(row)["background-color"]).toBeUndefined();
    });
  }

  // A new user saw a near-white side menu with dark mode AND high contrast both on: the
  // `.high-contrast` block's white `--sidebar` outranked `.dark`. `.high-contrast.dark` now
  // restores the dark surface; this pins all four light/dark x normal/high-contrast pairings
  // (the drawer uses the same `bg-sidebar` token) for every accent.
  for (const dark of [false, true]) {
    for (const highContrast of [false, true]) {
      it.each(accents)(`paints a ${dark ? "dark" : "light"} sidebar with AA text (${highContrast ? "high" : "normal"} contrast, %s)`, (accent) => {
        const theme = tokens(dark, highContrast, accent);
        expect(luminance(theme.sidebar)).toSatisfy((l: number) => (dark ? l < 0.5 : l > 0.5));
        for (const ink of ["foreground", "muted-foreground", "ink-3", "primary"]) {
          expect(contrast(theme[ink], theme.sidebar), `${ink} on sidebar`).toBeGreaterThanOrEqual(4.5);
        }
      });
    }
  }

  it("retains stronger focus outlines and reduced-motion protection", () => {
    let focus = "";
    stylesheet.walkRules(".high-contrast :focus-visible", (rule) => { focus = rule.toString(); });
    expect(focus).toContain("ring-[3px]");
    const motion: Record<string, string> = {};
    stylesheet.walkAtRules("media", (rule) => {
      if (rule.params === "(prefers-reduced-motion: reduce)") {
        rule.walkDecls(({ prop, value, important }) => { motion[prop] = `${value}${important ? " !important" : ""}`; });
      }
    });
    expect(motion["animation-duration"]).toBe("0.01ms !important");
    expect(motion["transition-duration"]).toBe("0.01ms !important");
  });
});
