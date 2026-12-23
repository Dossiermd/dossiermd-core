import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { CaregiverMemberRow, CaregiverOverview, UnitUsage } from "@/lib/types";
import { CaregiverPage } from "./CaregiverPage";

const account = vi.hoisted(() => ({ familyId: "family-1", canEdit: true, demo: false, offline: false }));

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: account.familyId } }),
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { is_demo: account.demo } }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: account.canEdit }) }));
vi.mock("@/lib/offlineState", () => ({ useOffline: () => account.offline }));

vi.mock("@/lib/api", () => ({
  api: { caregiverOverview: vi.fn(), unitUsage: vi.fn() },
}));

beforeEach(() => {
  Object.assign(account, { familyId: "family-1", canEdit: true, demo: false, offline: false });
});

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

  it("lists people with nothing on record together, by name, with no grid", async () => {
    overviewOf(
      row({ member_id: "p-1", member_name: "Alex", labs_recent: 1 }),
      row({ member_id: "p-3", member_name: "Robin", last_lab_on: "2025-05-03" }),
      row({ member_id: "p-2", member_name: "Sam" }),
    );
    renderPage();

    const heading = await screen.findByText("No tracking data yet");
    const group = within(screen.getByRole("list"));
    expect(group.getAllByRole("link").map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
      ["Robin", "/people/p-3"],
      ["Sam", "/people/p-2"],
    ]);
    expect(group.getByText(/^Last lab result .*2025/)).not.toBeNull();
    expect(screen.getByText("No appointments, recent lab results or scheduled regimen on record yet.")).not.toBeNull();
    // One grid, Alex's; the group comes after it.
    expect(screen.getAllByText("Overdue")).toHaveLength(1);
    expect(screen.getByText("Alex").compareDocumentPosition(heading)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(screen.queryByText("On track")).toBeNull();
  });

  it("shows no lab figure when there are no recent results", async () => {
    overviewOf(row({ appointments_tracked: 1 }));
    renderPage();
    await screen.findByText("No flagged issues");
    // No labs is not "0 abnormal": the tile says nothing was there to check.
    expect(labTile().textContent).toContain("—");
    expect(labTile().textContent).toContain("none in last 90 days");
  });

  it("never hides a flagged count behind a missing total", async () => {
    overviewOf(row({ abnormal_labs_recent: 4, critical_labs_recent: 1 }));
    renderPage();
    await screen.findByText("Needs attention");
    expect(labTile().textContent).toContain("4");
    expect(labTile().textContent).not.toContain("none in last 90 days");
  });

  it("says what the adherence figure covers", async () => {
    overviewOf(row({
      supplements_tracked: 7, supplements_assessed: 4, supplements_unassessed: 3, supplements_behind: 2,
      supplement_adherence: 0.4, supplement_adherence_window_days: 14,
      last_lab_on: "2026-05-03", last_appointment_on: "2026-04-01",
    }));
    renderPage();
    expect(await screen.findByText("2 of 7 items behind; 3 not yet assessed")).not.toBeNull();
    const tile = screen.getByRole("link", { name: /40% adherence/i });
    expect(tile.getAttribute("href")).toBe("/medications/person-3");
    expect(tile.textContent).toContain("Lowest assessed item");
    expect(tile.textContent).toContain("Over the last 14 days");
    expect(screen.getByText(/^Last lab result .* · Last appointment /)).not.toBeNull();
  });

  it("names the wider window a sparse regimen was scored over", async () => {
    overviewOf(row({
      supplements_tracked: 1, supplements_assessed: 1, supplement_adherence: 1, supplement_adherence_window_days: 28,
    }));
    renderPage();
    expect(await screen.findByText(/Over the last 28 days/)).not.toBeNull();
  });

  it("shows no figure and no reassurance when nothing is assessed yet", async () => {
    overviewOf(row({ supplements_tracked: 7, supplements_unassessed: 7 }));
    renderPage();
    expect((await screen.findByText("Assessment incomplete")).className).not.toContain("text-sage");
    expect(screen.getByText("7 items tracked; none assessed yet")).not.toBeNull();
    expect(screen.getByRole("link", { name: /— adherence/i }).querySelector(".text-sage")).toBeNull();
  });

  it("says no flagged issues when results are on record and none are flagged", async () => {
    overviewOf(row({ labs_recent: 3 }));
    renderPage();

    expect(await screen.findByText("No flagged issues")).not.toBeNull();
    // Results checked and none abnormal is a real 0 — only "nothing to check" is "—".
    expect(within(labTile()).getByText("0")).not.toBeNull();
    expect(labTile().textContent).not.toContain("—");
    expect(labTile().textContent).toContain("3 results · last 90 days");
    expect(screen.queryByText("No appointments, recent lab results or scheduled regimen on record yet.")).toBeNull();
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

describe("CaregiverPage with nobody else to look after", () => {
  const usage = (member_seats: number | null) =>
    vi.mocked(api.unitUsage).mockResolvedValue({ member_seats, members_used: 1 } as UnitUsage);
  const add = () => screen.queryByRole("link", { name: "Add a person" });

  beforeEach(() => {
    vi.mocked(api.unitUsage).mockReset();
    overviewOf(row({ member_id: "me", is_self: true, labs_recent: 1 }));
  });

  it("explains the page and offers the way to add someone", async () => {
    usage(5);
    renderPage();
    expect(
      await screen.findByText("Caregiver overview brings together the people you help care for."),
    ).not.toBeNull();
    // The missed-dose notification opens this page, so their own figures stay.
    expect(screen.getByText("No flagged issues")).not.toBeNull();
    expect(screen.getByRole("link", { name: "View my health" }).getAttribute("href")).toBe("/people/me");
    await waitFor(() => expect(add()?.getAttribute("href")).toBe("/people?do=add-person"));
  });

  it.each([
    ["a full family", () => usage(1)],
    ["a viewer", () => { usage(5); account.canEdit = false; }],
    ["the demo", () => { usage(5); account.demo = true; }],
    ["no connection", () => { usage(5); account.offline = true; }],
    ["a failed usage read", () => { vi.mocked(api.unitUsage).mockRejectedValue(new Error("down")); }],
  ])("offers no Add for %s", async (_name, arrange) => {
    arrange();
    renderPage();
    await screen.findByRole("link", { name: "View my health" });
    await waitFor(() => expect(api.unitUsage).toHaveBeenCalled());
    await act(async () => {});
    expect(add()).toBeNull();
  });
});

it("never shows the previous family's people after a switch", async () => {
  let answerOld!: (overview: CaregiverOverview) => void;
  const overview = (name: string): CaregiverOverview => ({
    generated_on: "2026-09-09", adherence_window_days: 14,
    members: [row({ member_name: name, labs_recent: 1 })],
  });
  vi.mocked(api.caregiverOverview).mockReset().mockImplementation((familyId) =>
    familyId === "family-1" ? new Promise((resolve) => (answerOld = resolve)) : Promise.resolve(overview("New person")));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const page = <QueryClientProvider client={client}><MemoryRouter><CaregiverPage /></MemoryRouter></QueryClientProvider>;
  const { rerender } = render(page);
  account.familyId = "family-2";
  rerender(<QueryClientProvider client={client}><MemoryRouter><CaregiverPage /></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText("New person")).not.toBeNull();
  await act(async () => answerOld(overview("Old person")));
  expect(screen.queryByText("Old person")).toBeNull();
});
