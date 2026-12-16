import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { HubShare, HubSharePreview } from "@/lib/hubTypes";
import { formatDate, setUserTimeZone } from "@/lib/utils";
import { HubShareBlock, LeftOutNote } from "./HubShareBlock";

afterEach(() => {
  cleanup();
  setUserTimeZone(undefined);
});

const WINDOW = { start: "2026-06-30T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "90d" };
const share = {
  title: "Diabetes",
  unavailable: false,
  tiles: [{ id: "t1", kind: "note", width: "half", height: "short", title: "Plan", window: null, text: "Walk after dinner." }],
  data: {
    window: WINDOW,
    tz: "UTC",
    generated_at: WINDOW.end,
    tiles: [{ tile_id: "t1", kind: "note", status: "ok", window: WINDOW }],
  },
} as unknown as HubShare;

describe("HubShareBlock (the clinician's view: egress data, no live fetch)", () => {
  it("renders the shared tiles and never says anything was left out", () => {
    render(<HubShareBlock hub={share} />);
    expect(screen.getByRole("heading", { name: "Diabetes" })).toBeTruthy();
    expect(screen.getByText("Walk after dinner.")).toBeTruthy();
    // Telling a clinician "a private item was left out" discloses that it exists.
    expect(screen.queryByText("Left out of the shared view")).toBeNull();
    expect(screen.queryByText(/Marked private|never shared/)).toBeNull();
  });

  it("says a deleted hub is no longer available", () => {
    render(<HubShareBlock hub={{ ...share, data: null, unavailable: true } as HubShare} />);
    expect(screen.getByText("This hub is no longer available.")).toBeTruthy();
  });

  it.each([
    ["Europe/Zurich", "2025-12-31T23:00:00Z", "2026-01-31T22:59:59.999999Z", "2026-01"],
    ["America/New_York", "2026-03-01T05:00:00Z", "2026-04-01T03:59:59.999999Z", "2026-03"],
    ["Pacific/Kiritimati", "2025-12-31T10:00:00Z", "2026-01-31T09:59:59.999999Z", "2026-01"],
  ])("keeps %s calendar dates for adherence, report headers and comparisons", (tz, start, end, month) => {
    // The reader's zone can differ from the patient's resolved window (also true offline).
    setUserTimeZone("UTC");
    const window = { start, end, preset: null };
    render(<HubShareBlock hub={{
      ...share,
      tiles: [
        { id: "t1", kind: "adherence", title: "Adherence", width: "half", height: "short" },
        { id: "t2", kind: "compare", title: "Comparison", width: "half", height: "short" },
      ],
      data: {
        window, tz, generated_at: end,
        tiles: [
          {
            tile_id: "t1", kind: "adherence", status: "ok", window,
            supplements: [{ id: "s1", name: "Metformin", frequency: "daily", started_on: "2025-01-01", ended_on: null }],
            intakes: Array.from({ length: 31 }, (_, i) => ({
              id: `i${i}`, supplement_id: "s1", taken_on: `${month}-${String(i + 1).padStart(2, "0")}`,
            })),
          },
          {
            tile_id: "t2", kind: "compare", status: "ok", window,
            compare: { stat: "mean", window_a: window, window_b: window, rows: [] },
          },
        ],
      },
    } as unknown as HubShare} />);
    expect(screen.getByRole("img", {
      name: "Metformin: 100% of the doses expected over 31 days were logged",
    })).toBeTruthy();
    const label = `${formatDate(`${month}-01`)} – ${formatDate(`${month}-31`)}`;
    expect(screen.getByText(`${label} · as of`, { exact: false })).toBeTruthy();
    expect(screen.getByText(`Before: ${label} · After: ${label}`)).toBeTruthy();
  });
});

describe("LeftOutNote (the OWNER's share preview only)", () => {
  it("names each dropped item by its tile title or series label", () => {
    render(
      <LeftOutNote
        dropped={[
          { tile_id: "t2", tile_title: "Mood", series_label: null, reason: "journal" },
          { tile_id: "t3", tile_title: "Adherence", series_label: "Birth control", reason: "private_item" },
          { tile_id: "t4", tile_title: null, series_label: null, reason: "journal" },
        ] as HubSharePreview["dropped"]}
        labelFor={(id) => (id === "t4" ? "Journal mood" : null)}
      />,
    );
    expect(screen.getByText("Mood — Journals are never shared")).toBeTruthy();
    expect(screen.getByText("Birth control — Marked private")).toBeTruthy();
    // No tile_title from the server → the owner's own tile heading.
    expect(screen.getByText("Journal mood — Journals are never shared")).toBeTruthy();
  });
});
