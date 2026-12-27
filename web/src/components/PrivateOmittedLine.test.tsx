import { readFileSync } from "node:fs";
import { act, cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { clearPrivateOmitted, notePrivateOmitted, PRIVATE_OMITTED_MESSAGE } from "@/lib/privateOmitted";
import { PagePrivateOmittedLine, PAGES_WITH_PRIVATE_ENTRIES } from "./PrivateOmittedLine";

const ana = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
const ben = "bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee";
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({ members: [{ id: ana }, { id: ben }], activeMemberId: ana }),
}));

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "11111111-2222-3333-4444-555555555555" } }),
}));

const family = "/families/11111111-2222-3333-4444-555555555555";

/** Signed-in pages that show no list that can hold private entries. */
const NOTHING_PRIVATE = [
  "dashboard", "digest", "reports", "episodes", "insurance", "newborn", "data-quality",
  "assistant", "growth", "immunizations", "travel", "integrations", "import-data", "your-data",
  "inbox", "connections", "users", "sharing", "settings", "plan", "security", "developer", "ai-assistants", "audit",
];

const at = (path: string) => render(<MemoryRouter initialEntries={[path]}><PagePrivateOmittedLine /></MemoryRouter>);

afterEach(() => {
  cleanup();
  clearPrivateOmitted();
});

describe("PagePrivateOmittedLine", () => {
  it("shows only on the page, and for the person, whose list left something out", () => {
    notePrivateOmitted(`${family}/lab-panels?member_id=${ana}`, true);
    at("/labs");
    expect(screen.getByRole("status").textContent).toBe(PRIVATE_OMITTED_MESSAGE);
    cleanup();
    at(`/labs/${ben}`);
    expect(screen.queryByRole("status")).toBeNull();
    cleanup();
    at("/genetics");
    expect(screen.queryByRole("status")).toBeNull();
    cleanup();
    at("/settings");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows on the full timeline for a private lab result, and not for another family", () => {
    notePrivateOmitted(`${family}/lab-panels?member_id=${ana}`, true);
    at("/history");
    expect(screen.getByRole("status")).toBeTruthy();
    cleanup();
    notePrivateOmitted("/families/22222222-2222-3333-4444-555555555555/events", true);
    at("/calendar");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("follows the answers while the page is open", () => {
    at("/calendar");
    expect(screen.queryByRole("status")).toBeNull();
    act(() => notePrivateOmitted(`${family}/events`, true));
    expect(screen.getByRole("status")).toBeTruthy();
    act(() => notePrivateOmitted(`${family}/events`, false));
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows on the one condition page whose tiles left something out", () => {
    notePrivateOmitted(`${family}/members/${ana}/hub-data`, true, "hub-1");
    at("/hubs/hub-1");
    expect(screen.getByRole("status")).toBeTruthy();
    cleanup();
    at("/hubs/hub-2");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows on Home for lab results its check of the whole family read", () => {
    notePrivateOmitted(`${family}/lab-panels`, true);
    at("/");
    expect(screen.getByRole("status")).toBeTruthy();
  });

  it("shows on Assessments, whose reminders are events", () => {
    notePrivateOmitted(`${family}/events?member_id=${ana}`, true);
    at("/assessments");
    expect(screen.getByRole("status")).toBeTruthy();
  });

  it("covers every signed-in page", () => {
    const app = readFileSync("src/App.tsx", "utf8");
    const shell = app.slice(app.indexOf("<AppShell />"));
    const pages = new Set([...shell.matchAll(/\bpath="([a-z][^/"]*)/g)].map((m) => m[1]));
    expect(pages.size).toBeGreaterThan(40);
    const known = [...Object.keys(PAGES_WITH_PRIVATE_ENTRIES), ...NOTHING_PRIVATE];
    expect([...pages].filter((p) => !known.includes(p))).toEqual([]);
  });
});
