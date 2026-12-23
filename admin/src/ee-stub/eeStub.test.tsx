import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, relative, resolve, sep } from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { App } from "@/App";

// The console without an extension: with the stub in place of `#extension/admin` the navigation lists only
// the public pages.

const mocks = vi.hoisted(() => ({ auth: vi.fn() }));
vi.mock("#extension/admin", async () => await import("./index"));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: mocks.auth,
  useRoleAtLeast: () => true,
}));
vi.mock("@/lib/secopsApi", () => ({
  secopsApi: { health: () => new Promise(() => {}), alerts: () => new Promise(() => {}) },
}));
vi.mock("@/pages/DashboardPage", () => ({ DashboardPage: () => "Dashboard body" }));

beforeEach(() => {
  mocks.auth.mockReturnValue({
    admin: { role: "super_admin", display_name: "Sam" },
    loading: false,
    sessionUnverified: false,
    sessionMessage: null,
    identity: "operator-1",
    refreshMe: vi.fn(),
    logout: vi.fn(),
  });
});
afterEach(cleanup);

it("the navigation lists only the public pages", () => {
  render(
    <MemoryRouter>
      <App />
    </MemoryRouter>,
  );
  const links = within(screen.getAllByRole("navigation")[0]).getAllByRole("link");
  expect(links.map((link) => link.textContent)).toEqual([
    "Dashboard",
    "Security",
    "Observability",
    "Email in",
    "Patient users",
    "Erasures",
    "Feature flags",
    "Integrations",
    "Audit log",
    "Data sources",
    "Admins",
    "Your account",
  ]);
});

// The edition lint rule, as a test: only `#extension/admin` reaches the extension, never a path.
// Every relative import must stay inside the public tree's own folders.
it("no file under admin/src imports a file outside the public tree by path", () => {
  const src = join(import.meta.dirname, "..");
  const repo = join(src, "..", "..");
  const publicTops = new Set(["admin", "web", "shared", "tests", "app"]);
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
