import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { HereditaryRiskItem, Member } from "@/lib/types";
import { ScreeningPage } from "./ScreeningPage";

/**
 * states-07 on web (Android `ScreeningScreen` was fixed first). `hereditary.data ?? []` fed a
 * FAILED family-history read into `screeningPlan` as "no family history", silently downgrading a
 * first-degree history to the ordinary-population advice — and stating it as a recommendation.
 * A failed read withholds the plan and says so, with a retry; it never renders a plan.
 */
vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "f1", name: "Doe", role: "owner" } }),
}));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({
    activeMemberId: "m1",
    adoptMember: () => {},
    setPageNavigator: () => {},
  }),
}));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, listMembers: vi.fn(), listEvents: vi.fn(), hereditaryRisk: vi.fn() },
  };
});

const jane = {
  id: "m1",
  display_name: "Jane Doe",
  is_self: true,
  sex: "female",
  birth_year: new Date().getFullYear() - 52,
  birth_date: null,
} as unknown as Member;
const motherBreastCancer: HereditaryRiskItem = {
  title: "Breast cancer",
  relative_id: "m9",
  relative_name: "Mum",
  relation: "mother",
  degree: 1,
  inheritance_pattern: null,
  occurred_on: null,
};
const FIRST_DEGREE = /first-degree relative has a related condition/;
const WITHHELD = /Couldn't load this person's family history/;

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}><ResolvedFlagFixture familyId="f1" userId="user-a">
      <MemoryRouter>
        <ScreeningPage />
      </MemoryRouter>
    </ResolvedFlagFixture></QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("ScreeningPage over a failed family-history read", () => {
  it("withholds the plan rather than showing ordinary-risk advice, and retries", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
    vi.mocked(api.listEvents).mockResolvedValue([] as never);
    vi.mocked(api.hereditaryRisk).mockRejectedValue(new Error("network unavailable"));
    page();
    expect(await screen.findByText(WITHHELD)).toBeTruthy();
    // No plan at all — not a plan without the family history.
    expect(screen.queryByText(/Suggested for/)).toBeNull();
    expect(screen.queryByText(/breast/i)).toBeNull();

    vi.mocked(api.hereditaryRisk).mockResolvedValue([motherBreastCancer] as never);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/Suggested for Jane Doe/)).toBeTruthy();
    expect(screen.getAllByText(FIRST_DEGREE).length).toBeGreaterThan(0);
    expect(screen.queryByText(WITHHELD)).toBeNull();
  });

  it("withholds the plan when the appointments read failed", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
    vi.mocked(api.listEvents).mockRejectedValue(new Error("network unavailable"));
    vi.mocked(api.hereditaryRisk).mockResolvedValue([motherBreastCancer] as never);
    page();
    expect(await screen.findByText(/Couldn't load this person's appointments/)).toBeTruthy();
    expect(screen.queryByText(/Suggested for/)).toBeNull();
  });

  it("shows the plan, with the family-history note, when both reads landed", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
    vi.mocked(api.listEvents).mockResolvedValue([] as never);
    vi.mocked(api.hereditaryRisk).mockResolvedValue([motherBreastCancer] as never);
    page();
    expect(await screen.findByText(/Suggested for Jane Doe/)).toBeTruthy();
    await waitFor(() => expect(screen.getAllByText(FIRST_DEGREE).length).toBeGreaterThan(0));
  });
});

describe("ScreeningPage for someone who has died", () => {
  it("shows only past screenings, whatever the family-history read did", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([{ ...jane, is_deceased: true, deceased_on: "2020-01-01" }] as never);
    vi.mocked(api.hereditaryRisk).mockRejectedValue(new Error("network unavailable"));
    vi.mocked(api.listEvents).mockResolvedValue([
      { id: "e1", event_type: "screening", title: "Mammogram", screening_key: "mammogram", status: "completed", scheduled_for: "2015-04-02", completed_on: "2015-04-02" },
      { id: "e2", event_type: "screening", title: "Dental check-up", screening_key: "dental_check", status: "scheduled", scheduled_for: "2999-01-01", completed_on: null },
      { id: "e3", event_type: "screening", title: "Diabetic eye screening", screening_key: "diabetic_eye_screening", status: "completed", scheduled_for: "2016-04-02", completed_on: "2016-04-02" },
    ] as never);
    page();
    expect(await screen.findByText("Jane Doe has died.")).toBeTruthy();
    expect(screen.getByText("Breast screening (mammogram)")).toBeTruthy();
    // A check tied to a condition is a past result too, though the general plan never lists it.
    expect(screen.getByText(/^Diabetic eye screening/)).toBeTruthy();
    expect(screen.getAllByText("Done")).toHaveLength(2);
    expect(screen.queryByText("Dental check-up")).toBeNull();
    expect(screen.queryByText(/Suggested for|Not currently suggested|next suggested|booked for/)).toBeNull();
    expect(screen.queryByRole("button", { name: /Schedule/ })).toBeNull();
    // The server's default window is the last year; an older screening is still a past one.
    expect(api.listEvents).toHaveBeenCalledWith("f1", { member_id: "m1", start: "1900-01-01" });
  });
});
