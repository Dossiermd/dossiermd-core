import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { demoMe, demoUnit } from "../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { SessionCard } from "@/pages/ExercisePage";
import type { RoutePoint, WorkoutSession } from "@/lib/types";
import type { RouteSplit } from "@/lib/workouts";
import { ElevationProfile, RouteMap, SplitsTable } from "./RouteMap";

afterEach(cleanup);

describe("SessionCard and its canonical RouteCard timing", () => {
  it.each([
    { duration: 32.5, moving: 1950, label: "Moving", value: "32m 30s" },
    { duration: 30, moving: 1800, label: "Moving", value: "30m" },
    { duration: null, moving: 1800, label: "Moving (estimated)", value: "30m" },
    { duration: null, moving: 0, label: "Moving (estimated)", value: "0s" },
    { duration: 0, moving: 0, label: "Moving", value: "0s" },
    { duration: null, moving: null, label: "Duration", value: "1h 0m" },
  ])("associates $label ($value) with elapsed time", ({ duration, moving, label, value }) => {
    const session: WorkoutSession = {
      id: "ride", member_id: "mem_self", performed_on: "2026-10-05",
      source: "strava", activity_type: "cycling", status: "completed", position: 0,
      title: "Morning ride", notes: null, exercises: [], has_route: true,
      started_at: "2026-10-05T10:00:00Z", ended_at: "2026-10-05T11:00:00Z",
      duration_min: duration, moving_seconds: moving, total_distance_m: 5200,
    };
    renderSession(session);
    const meta = screen.getByText(/Elapsed: 1h 0m/);
    if (moving != null) expect(meta.textContent).toContain(`${label}: ${value}`);
    else expect(meta.textContent).not.toContain("Moving:");
    if (moving === 1950) expect(screen.getByText("6:15 /km")).toBeTruthy();
    const stat = screen.getByText(label).parentElement!;
    expect(within(stat).getByText(value)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Edit workout" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Delete workout" })).toBeTruthy();
  });

  it.each([1950, 1950.25])("shows a route-less manual clock session (%s seconds)", (seconds) => {
    renderSession({ id: "manual", member_id: "mem_self", performed_on: "2026-10-05",
      source: "manual", activity_type: "running", status: "completed", position: 0,
      title: "Manual run", notes: null, exercises: [], has_route: false,
      started_at: "2026-10-05T10:00:00Z", ended_at: seconds === 1950 ? "2026-10-05T10:32:30Z" : "2026-10-05T10:32:30.250Z",
      duration_min: null, total_distance_m: 5200 });
    expect(screen.getByText(/Duration: 32m 30s/)).toBeTruthy();
  });
});

function renderSession(session: WorkoutSession) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["workout-route", "fam_demo", "ride"], { points: [] });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false,
          login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {},
          logout: () => {}, refreshUser: async () => {} }}>
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
            <SessionCard s={session} familyId="fam_demo" memberId="mem_self" priorSessions={[]} onDelete={() => {}} />
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/**
 * Security review: a large or degenerate GPS track must not crash the Exercise page.
 * The renderers must never spread a big array into Math.min(...) (RangeError), and must
 * tolerate empty / single-point / non-finite input.
 */
describe("RouteMap", () => {
  it("renders a very large track without throwing (no spread stack-overflow)", () => {
    const points: RoutePoint[] = Array.from({ length: 120_000 }, (_, i) => ({
      lat: 51.5 + i * 1e-6,
      lng: -0.1 + Math.sin(i / 500) * 1e-3,
      ele: 10 + (i % 50),
    }));
    expect(() => render(<RouteMap points={points} distanceM={12000} />)).not.toThrow();
    expect(() => render(<ElevationProfile points={points} />)).not.toThrow();
  });

  it("tolerates empty / single-point / non-finite input", () => {
    expect(() => render(<RouteMap points={[]} />)).not.toThrow();
    expect(() => render(<RouteMap points={[{ lat: 51.5, lng: -0.1 }]} />)).not.toThrow();
    expect(() =>
      render(<RouteMap points={[{ lat: NaN, lng: -0.1 }, { lat: 51.5, lng: Infinity }]} />),
    ).not.toThrow();
  });
});

// A 131 km ride is 131 splits. Timed splits carry real seconds; a bare GPX with no <time>
// gives routeSplits() `seconds: 0` and pace "—" on every one of them.
const splitsOf = (n: number, timed: boolean): RouteSplit[] =>
  Array.from({ length: n }, (_, i) => ({
    km: i + 1,
    distanceM: 1000,
    seconds: timed ? 300 + (i % 30) : 0,
    pace: timed ? "5:00 /km" : "—",
  }));

/** Tailwind `max-h-<n>` on the 4px spacing scale → CSS pixels. */
function maxHeightPx(el: Element): number | null {
  const m = /(?:^|\s)max-h-(\d+)(?:\s|$)/.exec(el.className);
  return m ? Number(m[1]) * 4 : null;
}

/**
 * One 131 km ride once produced an 11,361px page: 131 uncapped rows, every pace/time cell an
 * em-dash because the GPX carried no timestamps. Both halves of that are pinned here.
 */
describe("SplitsTable", () => {
  it("caps a 131 km ride inside a scroll container with a sticky header", () => {
    const { container } = render(<SplitsTable splits={splitsOf(131, true)} />);

    // Every split is still in the DOM — the cap is the viewport, not the data.
    expect(container.querySelectorAll("tbody tr")).toHaveLength(131);

    // …but the table lives in a box that scrolls instead of growing the page.
    const box = screen.getByRole("group", { name: /splits/i });
    expect(box.querySelector("table")).not.toBeNull();
    expect(box.className).toContain("overflow-y-auto");
    // Bounded at BOTH ends: the spec's acceptance cap is 320px, but a zero/tiny max-height would
    // satisfy a cap-only assertion while leaving a 32px window over 131 rows.
    const px = maxHeightPx(box);
    expect(px).not.toBeNull();
    expect(px as number).toBeLessThanOrEqual(320);
    expect(px as number).toBeGreaterThanOrEqual(240);

    // A scrollable region holding nothing focusable must still be reachable by keyboard.
    expect(box.getAttribute("tabindex")).toBe("0");

    // The Km/Pace/Time headers survive the scroll, over an opaque background. Both halves are
    // asserted: an opacity-free `bg-*` must be PRESENT (no background at all is just as
    // see-through), and no translucent `bg-*/<n>` may be.
    const thead = container.querySelector("thead") as HTMLElement;
    expect(thead.className).toContain("sticky");
    // `sticky` alone does nothing without an offset — top-0 is the essential half.
    expect(thead.className).toContain("top-0");
    expect(thead.className).toMatch(/(?:^|\s)bg-\w[\w-]*(?:\s|$)/);
    expect(thead.className).not.toMatch(/bg-\w[\w-]*\/\d+/);
  });

  it("renders no table at all when the track carried no timestamps", () => {
    const { container } = render(<SplitsTable splits={splitsOf(131, false)} />);
    expect(container.querySelector("table")).toBeNull();
    expect(container.innerHTML).toBe("");
  });

  it("renders when only some splits are timed, and never for a lone split", () => {
    const mixed = splitsOf(4, false);
    mixed[2] = { km: 3, distanceM: 1000, seconds: 312, pace: "5:12 /km" };
    const { container, rerender } = render(<SplitsTable splits={mixed} />);
    expect(container.querySelectorAll("tbody tr")).toHaveLength(4);
    expect(screen.getByText("5:12 /km")).toBeTruthy();

    rerender(<SplitsTable splits={splitsOf(1, true)} />);
    expect(container.querySelector("table")).toBeNull();
  });
});
