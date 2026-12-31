import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import type { CalendarEvent, Member } from "@/lib/types";
import { EventPage } from "./EventPage";

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "family-1" } }),
}));
vi.mock("@/lib/api", () => ({
  api: {
    listEvents: vi.fn(() => new Promise(() => {})),
    listMembers: vi.fn(() => new Promise(() => {})),
  },
}));
vi.mock("@/components/EventDetail", () => ({
  EventDetailBody: ({ onDone }: { onDone: () => void }) => (
    <button type="button" onClick={onDone}>Done</button>
  ),
}));

const event = {
  id: "event-1",
  member_id: "person-2",
  event_type: "appointment",
  scheduled_for: "2026-09-12",
  status: "scheduled",
  title: "Check-up",
} as CalendarEvent;

function Location() {
  const location = useLocation();
  return <span>{`${location.pathname}${location.search}`}</span>;
}

function renderPage({ seeded = true }: { seeded?: boolean } = {}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false } },
  });
  if (seeded) {
    queryClient.setQueryData(["events", "family-1", "with-off"], [event]);
    queryClient.setQueryData(
      ["members", "family-1"],
      [{ id: "person-2", display_name: "Bob" } as Member],
    );
  }

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/calendar/event-1"]}>
        <Routes>
          <Route path="/calendar/:eventId" element={<EventPage />} />
          <Route path="/calendar" element={<Location />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("EventPage person context", () => {
  it("does not offer a context-losing back action before the event owner resolves", () => {
    renderPage({ seeded: false });
    expect(screen.queryByRole("button", { name: /back to calendar/i })).toBeNull();
  });

  it("returns to the event owner's calendar from the back action", () => {
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: /back to calendar/i }));
    expect(screen.getByText("/calendar?member=person-2")).toBeTruthy();
  });

  it("returns to the event owner's calendar after completing the detail flow", () => {
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.getByText("/calendar?member=person-2")).toBeTruthy();
  });
});
