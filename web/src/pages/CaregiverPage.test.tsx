import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { CaregiverMemberRow, CaregiverOverview } from "@/lib/types";
import { CaregiverPage } from "./CaregiverPage";

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "family-1" } }),
}));

vi.mock("@/lib/api", () => ({
  api: { caregiverOverview: vi.fn() },
}));

describe("CaregiverPage person links", () => {
  beforeEach(() => {
    vi.mocked(api.caregiverOverview).mockResolvedValue({
      generated_on: "2026-09-09",
      adherence_window_days: 14,
      members: [
        {
          member_id: "person-2",
          member_name: "Alex",
          is_self: false,
          overdue_reminders: 2,
          upcoming_events: 1,
          abnormal_labs_recent: 0,
          critical_labs_recent: 0,
          supplement_adherence: 0.5,
          supplements_behind: 1,
          supplements_tracked: 2,
          supplements_assessed: 2,
          supplements_unassessed: 0,
          labs_recent: 1,
          appointments_tracked: 1,
        },
      ],
    });
  });

  it("keeps the selected relative on calendar and regimen cards", async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <CaregiverPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(
      (await screen.findByRole("link", { name: /2 overdue appointments/i })).getAttribute("href"),
    ).toBe("/calendar?member=person-2");
    expect(screen.getByRole("link", { name: /1 upcoming next 14 days/i }).getAttribute("href")).toBe(
      "/calendar?member=person-2",
    );
    expect(screen.getByRole("link", { name: /50% adherence/i }).getAttribute("href")).toBe(
      "/medications/person-2",
    );
  });
});

// A person with nothing recorded and nothing flagged; each case overrides what it tests.
const row = (over: Partial<CaregiverMemberRow> = {}): CaregiverMemberRow => ({
  member_id: "person-3",
  member_name: "Robin",
  is_self: false,
  overdue_reminders: 0,
  upcoming_events: 0,
  abnormal_labs_recent: 0,
  critical_labs_recent: 0,
  supplement_adherence: null,
  supplements_behind: 0,
  supplements_tracked: 0,
  supplements_assessed: 0,
  supplements_unassessed: 0,
  labs_recent: 0,
  appointments_tracked: 0,
  ...over,
});

function renderPage(queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <CaregiverPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const overviewOf = (...members: CaregiverMemberRow[]) =>
  vi.mocked(api.caregiverOverview).mockResolvedValue({
    generated_on: "2026-09-09",
    adherence_window_days: 14,
    members,
  });

// The lab tile links to the person, so its accessible name carries its value, label and hint.
const labTile = () => screen.getByRole("link", { name: /abnormal labs/i });

describe("CaregiverPage status", () => {
  beforeEach(() => vi.mocked(api.caregiverOverview).mockReset());

  it("says there is not enough logged for a person with nothing on record", async () => {
    overviewOf(row());
    renderPage();

    expect(await screen.findByText("Not enough logged")).not.toBeNull();
    expect(screen.getByText("No appointments, recent lab results or regimen on record yet.")).not.toBeNull();
    expect(screen.queryByText("On track")).toBeNull();
    expect(screen.queryByText("No flagged issues")).toBeNull();
    // No labs is not "0 abnormal": the tile says nothing was there to check.
    expect(labTile().textContent).toContain("—");
    expect(labTile().textContent).toContain("none in last 90 days");
  });

  it("says no flagged issues when results are on record and none are flagged", async () => {
    overviewOf(row({ labs_recent: 3 }));
    renderPage();

    expect(await screen.findByText("No flagged issues")).not.toBeNull();
    // Results checked and none abnormal is a real 0 — only "nothing to check" is "—".
    expect(within(labTile()).getByText("0")).not.toBeNull();
    expect(labTile().textContent).not.toContain("—");
    expect(labTile().textContent).toContain("3 results · last 90 days");
    expect(screen.queryByText("No appointments, recent lab results or regimen on record yet.")).toBeNull();
  });

  it("counts a single result in the singular", async () => {
    overviewOf(row({ labs_recent: 1 }));
    renderPage();

    await screen.findByText("No flagged issues");
    expect(labTile().textContent).toContain("1 result · last 90 days");
  });

  it("never summarises abnormal non-critical results as no flagged issues", async () => {
    overviewOf(row({ labs_recent: 3, abnormal_labs_recent: 2 }));
    renderPage();

    const pill = await screen.findByText("Results to review");
    // Ochre like the abnormal-labs tile it summarises — never the sage of "nothing flagged".
    expect(pill.className).toContain("text-ochre");
    expect(pill.className).not.toContain("text-sage");
    expect(screen.queryByText("No flagged issues")).toBeNull();
    expect(screen.queryByText("On track")).toBeNull();
    expect(labTile().textContent).toContain("3 results · last 90 days");
  });

  // Guard: the attention pill was already right — the new statuses must not take it over.
  it("flags an overdue appointment as needing attention", async () => {
    overviewOf(row({ overdue_reminders: 1, appointments_tracked: 1 }));
    renderPage();

    expect(await screen.findByText("Needs attention")).not.toBeNull();
  });

  it("describes only the signals the overview checks", async () => {
    overviewOf(row());
    renderPage();

    await screen.findByText("Robin");
    expect(
      screen.getByText(
        /^Appointments, recent lab results and regimen adherence for everyone you look after — who['’]s overdue for a visit, whose lab results came back outside range, and who['’]s falling behind on their regimen\.$/,
      ),
    ).not.toBeNull();
    expect(screen.queryByText(/readings look off/i)).toBeNull();
  });
});

describe("CaregiverPage unavailable", () => {
  beforeEach(() => vi.mocked(api.caregiverOverview).mockReset());

  it("says the overview couldn't load instead of claiming there is nobody to summarise", async () => {
    vi.mocked(api.caregiverOverview).mockRejectedValueOnce(new Error("Internal detail must not show"));
    renderPage();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load the caregiver overview/);
    expect(alert.textContent).toMatch(/We couldn['’]t fetch this summary just now\./);
    expect(screen.queryByText(/No people to summarise/)).toBeNull();
    expect(screen.queryByText(/Internal detail must not show/)).toBeNull();
  });

  it("tries the overview again from the error panel", async () => {
    vi.mocked(api.caregiverOverview)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({
        generated_on: "2026-09-09",
        adherence_window_days: 14,
        members: [row({ labs_recent: 2 })],
      });
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "Try again" }));

    expect(await screen.findByText("No flagged issues")).not.toBeNull();
    expect(api.caregiverOverview).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  // A refresh that fails after rows had loaded keeps its cached data, so the panel stays up while
  // the retry runs (a first-load retry shows the loading screen instead). The button is busy until
  // the answer comes back, so it can't be pressed again.
  it("keeps Try again busy while a retry after a failed refresh is in flight", async () => {
    let answerRetry!: (overview: CaregiverOverview) => void;
    vi.mocked(api.caregiverOverview)
      .mockResolvedValueOnce({
        generated_on: "2026-09-09",
        adherence_window_days: 14,
        members: [row({ labs_recent: 2 })],
      })
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(new Promise((resolve) => (answerRetry = resolve)));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const user = userEvent.setup();
    renderPage(queryClient);
    await screen.findByText("No flagged issues");
    await act(() => queryClient.refetchQueries({ queryKey: ["caregiver-overview"] }));

    await user.click(await screen.findByRole("button", { name: "Try again" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Try again/ }).hasAttribute("disabled")).toBe(true),
    );

    await act(async () =>
      answerRetry({
        generated_on: "2026-09-09",
        adherence_window_days: 14,
        members: [row({ labs_recent: 2 })],
      }),
    );
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(api.caregiverOverview).toHaveBeenCalledTimes(3);
  });
});

it("names each person once, not again on the avatar beside the name", async () => {
  vi.mocked(api.caregiverOverview).mockResolvedValue({
    generated_on: "2026-09-09",
    adherence_window_days: 14,
    members: [row({ member_name: "Alex" })],
  });
  renderPage(new QueryClient({ defaultOptions: { queries: { retry: false } } }));
  expect(await screen.findByRole("link", { name: "Alex" })).toBeTruthy();
  expect(screen.queryByRole("img", { name: "Alex" })).toBeNull();
});
