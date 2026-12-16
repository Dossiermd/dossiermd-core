import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, relative, resolve, sep } from "node:path";
import { matchRoutes } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { APP_ROUTES } from "@/App";

// The web app without an extension: `#extension/web` resolves to this stub, which registers no route and
// fills no slot.

vi.mock("#extension/web", async () => await import("./index"));

it("the stub registers nothing", async () => {
  const { eeWeb } = await import("./index");
  expect(eeWeb.publicRoutes).toEqual([]);
  expect(eeWeb.shellRoutes).toEqual([]);
  for (const [key, value] of Object.entries(eeWeb)) {
    if (typeof value !== "function" || key.startsWith("use")) continue;
    expect(value, key).toBeNull();
  }
});

it("the core routes are still there", () => {
  for (const path of ["/login", "/settings", "/report"]) {
    const matched = matchRoutes(APP_ROUTES, path)!;
    expect(matched[matched.length - 1].route.path).not.toBe("*");
  }
});

// The edition lint rule, as a test: only `#extension/web` reaches the extension, never a path.
// Every relative import must stay inside the public tree's own folders.
it("no file under web/src imports a file outside the public tree by path", () => {
  const src = join(import.meta.dirname, "..");
  const repo = join(src, "..", "..");
  const publicTops = new Set(["web", "admin", "shared", "tests", "app"]);
  const offenders: string[] = [];
  const walk = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const path = join(dir, name);
      if (statSync(path).isDirectory()) walk(path);
      else if (/\.(ts|tsx|js|jsx|mjs)$/.test(name)) {
        const text = readFileSync(path, "utf8").replace(/^\s*\/\/.*$/gm, "");
        for (const [, spec] of text.matchAll(/(?:\bfrom|\bimport|\bmock|\bglob)\s*\(?\s*["'](\.{1,2}\/[^"'\n]*)["']/g)) {
          if (!publicTops.has(relative(repo, resolve(dirname(path), spec)).split(sep)[0])) offenders.push(relative(src, path));
        }
      }
    }
  };
  walk(src);
  expect(offenders).toEqual([]);
});
