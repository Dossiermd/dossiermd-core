import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import type { CalendarEvent, Member } from "@/lib/types";
import { CaregiverCard } from "./CaregiverCard";

afterEach(cleanup);

const member = { id: "person-2", display_name: "Alex" } as Member;
const appointment = {
  id: "event-2",
  member_id: member.id,
  event_type: "appointment",
  scheduled_for: "2099-01-02",
  status: "scheduled",
  title: "Check-up",
} as CalendarEvent;

function renderCard(events: CalendarEvent[], catalog: unknown[] = [], assessments: unknown[] = []) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false } },
  });
  queryClient.setQueryData(["supplements", "family-1", member.id, "medication"], []);
  queryClient.setQueryData(["records", "family-1", member.id, "incident"], []);
  queryClient.setQueryData(["assessments", "family-1", member.id], assessments);
  queryClient.setQueryData(["questionnaire-catalog", "family-1"], { questionnaires: catalog });
  queryClient.setQueryData(["events", "family-1", member.id], events);

  render(
    <QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="family-1" userId="user-a">
      <MemoryRouter>
        <CaregiverCard familyId="family-1" member={member} />
      </MemoryRouter>
    </ResolvedFlagFixture></QueryClientProvider>,
  );
  const row = screen.getByText("Next appointment").parentElement;
  if (!row) throw new Error("Appointment row missing");
  return within(row).getByRole("link").getAttribute("href");
}

describe("CaregiverCard appointment route", () => {
  it("opens the concrete appointment when one exists", () => {
    expect(renderCard([appointment])).toBe("/calendar/event-2");
  });

  it("keeps the card's person when opening an empty calendar", () => {
    expect(renderCard([])).toBe("/calendar?member=person-2");
  });
});

describe("CaregiverCard function screens", () => {
  const taken = (key: string) => ({ questionnaire_key: key, taken_on: "2026-01-02", interpretation: "Fine" });

  it("lists a screen the catalog offers, by its short name", () => {
    renderCard([], [{ key: "screen_a", short_name: "Screen A", category: "function" }], [taken("screen_a")]);
    expect(screen.getByText("Screen A")).toBeTruthy();
  });

  it("shows the last recorded of two results from one day (the list is newest-first)", () => {
    renderCard([], [{ key: "screen_a", short_name: "Screen A", category: "function" }],
      [{ ...taken("screen_a"), interpretation: "At risk" }, taken("screen_a")]);
    expect(screen.getByText(/At risk/)).toBeTruthy();
    expect(screen.queryByText(/Fine/)).toBeNull();
  });

  it("shows no row for an instrument the catalog does not return", () => {
    renderCard([], [], [taken("screen_a")]);
    expect(screen.queryByText("Screen A")).toBeNull();
  });
});
