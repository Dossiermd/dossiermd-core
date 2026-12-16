import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { YearReviewPage } from "./YearReviewPage";
import { api } from "@/lib/api";
import { historyPageOf } from "@/lib/historyPage";

/**
 * "Year in review shows six zeros and says there isn't enough data, while Data quality says I
 * have 735 measurements".
 *
 * `loading` covered four of the six queries and a REJECTED query is not loading at all, so a
 * failed read fell through to `(query.data ?? [])` and the year was typeset as 0 Workouts ·
 * 0 Episodes · 0 Attended · 0 Nights logged · 0 Assessments. A year summarised as nothing is the
 * most demoralising thing this page can say and it must never be said on a guess.
 */
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", role: "viewer" } }),
}));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1" }) }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listMembers: vi.fn(),
      listWorkouts: vi.fn(),
      listEpisodes: vi.fn(),
      listEvents: vi.fn(),
      listSleep: vi.fn(),
      listAssessments: vi.fn(),
      listSupplements: vi.fn(),
    },
  };
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const person = { id: "m1", display_name: "Robert", is_self: true };

function allEmpty() {
  vi.mocked(api.listMembers).mockResolvedValue([person] as Awaited<
    ReturnType<typeof api.listMembers>
  >);
  for (const fn of [
    api.listWorkouts,
    api.listEpisodes,
    api.listEvents,
    api.listSleep,
    api.listAssessments,
    api.listSupplements,
  ]) {
    // Every list resolves, and resolves EMPTY: the distinction under test is "we could not read
    // your year" versus "your year is genuinely empty".
    vi.mocked(fn).mockResolvedValue([] as never);
  }
  // The two history reads answer pages.
  vi.mocked(api.listWorkouts).mockResolvedValue(historyPageOf([]));
  vi.mocked(api.listEpisodes).mockResolvedValue(historyPageOf([]));
}

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <YearReviewPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("a year that could not be read", () => {
  it("is not summarised as six zeros when one read failed", async () => {
    allEmpty();
    vi.mocked(api.listSleep).mockRejectedValue(new Error("network unavailable"));
    page();
    expect((await screen.findByRole("alert")).textContent).toContain(
      "We can't summarise this year yet",
    );
    expect(screen.queryByText("Workouts")).toBeNull();
    expect(screen.queryByText(/Not enough logged in the last year/)).toBeNull();
  });

  it("waits for the two reads the old gate ignored", async () => {
    allEmpty();
    // assessments and supplements were outside the loading gate entirely, so the page stated its
    // totals while they were still in flight.
    let landAssessments: ((rows: never[]) => void) | undefined;
    vi.mocked(api.listAssessments).mockImplementation(
      () => new Promise((resolve) => { landAssessments = resolve as (rows: never[]) => void; }),
    );
    page();
    await waitFor(() => expect(api.listSupplements).toHaveBeenCalled());
    // Let the five reads that DID resolve commit; the old gate drew the tiles at this point.
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(screen.queryByText("Workouts")).toBeNull();
    expect(screen.queryByText(/Not enough logged in the last year/)).toBeNull();
    landAssessments!([]);
    expect(await screen.findByText("Workouts")).not.toBeNull();
  });

  it("re-reads when the failure is retried", async () => {
    allEmpty();
    vi.mocked(api.listSleep)
      .mockRejectedValueOnce(new Error("network unavailable"))
      .mockResolvedValue([] as never);
    page();
    await screen.findByRole("alert");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/Not enough logged in the last year/)).not.toBeNull();
  });

  it("still lets a genuinely empty year say so", async () => {
    allEmpty();
    page();
    expect(await screen.findByText(/Not enough logged in the last year/)).not.toBeNull();
    expect(screen.getByText("Workouts")).not.toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
