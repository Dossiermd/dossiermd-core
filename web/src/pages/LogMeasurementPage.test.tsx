import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { RouteFocusScope } from "@/test/RouteFocusScope";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { CalendarEvent, Member } from "@/lib/types";
import { LogMeasurementPage } from "./LogMeasurementPage";

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "family-1" } }),
}));
const role = vi.hoisted(() => ({ canEdit: true }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => role }));
// The REAL canonical editor, so the route regression can prove keep-open. Only the
// transport, auth and bounds are faked.
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "u1", unit_system: "metric", country: "GB" } }),
}));
vi.mock("@/lib/useMeasurementBounds", async () => {
  const { indexBounds } = await import("@/lib/measurementBounds");
  return { useMeasurementBounds: () => indexBounds(undefined) };
});
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, listEvents: vi.fn(), getMember: vi.fn(),
    listMeasurements: vi.fn(async () => []), createMeasurement: vi.fn() } };
});
beforeEach(() => {
  role.canEdit = true;
  vi.mocked(api.listEvents).mockResolvedValue([event] as never);
  vi.mocked(api.getMember).mockResolvedValue({ id: "person-2", display_name: "Bob" } as never);
  vi.mocked(api.listMeasurements).mockResolvedValue([] as never);
  vi.mocked(api.createMeasurement).mockReset();
  vi.mocked(api.createMeasurement)
    .mockResolvedValueOnce({ id: "reading-1", member_id: "person-2", metric_type: "weight", custom_metric: null } as never)
    .mockResolvedValue({ id: "reading-2", idempotent_replay: true } as never);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const event = {
  id: "event-1",
  member_id: "person-2",
  event_type: "measurement",
  metric_type: "weight",
  custom_metric: null,
  scheduled_for: "2026-09-12",
  status: "scheduled",
} as CalendarEvent;

function Location() {
  const location = useLocation();
  return <span>{`${location.pathname}${location.search}`}</span>;
}

function renderPage({ seed = true }: { seed?: boolean } = {}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false } },
  });
  if (seed) {
    queryClient.setQueryData(["events", "family-1"], [event]);
    queryClient.setQueryData(
      ["member", "family-1", "person-2"],
      { id: "person-2", display_name: "Bob" } as Member,
    );
  }

  const view = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/log/event-1"]}>
        <RouteFocusScope>
        <Location />
        <Routes>
          <Route path="/log/:eventId" element={<LogMeasurementPage />} />
          <Route path="/reminders" element={<p>Reminders</p>} />
        </Routes>
        </RouteFocusScope>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, queryClient };
}

describe("a custom series' reminder", () => {
  it("opens in the unit the series was last logged in", async () => {
    vi.mocked(api.listEvents).mockResolvedValue([{ ...event, metric_type: "other", custom_metric: "Ketones" }] as never);
    vi.mocked(api.listMeasurements).mockResolvedValue([
      { id: "k", member_id: "person-2", metric_type: "other", custom_metric: "Ketones", unit: "mmol/L", value: 1.1, measured_at: "2026-08-30T08:00:00Z" },
    ] as never);
    renderPage({ seed: false });
    expect((await screen.findByLabelText<HTMLInputElement>("Unit")).value).toBe("mmol/L");
    expect(api.listMeasurements).toHaveBeenCalledWith("family-1",
      { member_id: "person-2", metric_type: "other", custom_metric: "Ketones", limit: 1 });
  });
});

it("keeps a typed custom reading when the unit is read again after a failure", async () => {
  vi.mocked(api.listEvents).mockResolvedValue([{ ...event, metric_type: "other", custom_metric: "Ketones" }] as never);
  vi.mocked(api.listMeasurements).mockRejectedValue(new Error("offline"));
  const { queryClient } = renderPage({ seed: false });
  const value = await screen.findByLabelText<HTMLInputElement>("Value");
  fireEvent.change(value, { target: { value: "1.2" } });
  vi.mocked(api.listMeasurements).mockReturnValue(new Promise(() => {}));
  void queryClient.invalidateQueries({ queryKey: ["measurements", "family-1"] });
  await waitFor(() => expect(queryClient.isFetching()).toBeGreaterThan(0));
  expect(value.isConnected).toBe(true);
  expect(value.value).toBe("1.2");
});

describe("LogMeasurementPage person context", () => {
  it("registers its only h1 as the route focus target", async () => {
    role.canEdit = false; // no modal editor over the page
    renderPage();
    const heading = screen.getByRole("heading", { name: "Log Weight", level: 1 });
    expect(screen.getAllByRole("heading", { level: 1 })).toEqual([heading]);
    fireEvent.click(screen.getByRole("button", { name: "Focus page heading" }));
    await waitFor(() => expect(document.activeElement).toBe(heading));
  });
  it("links back to the reminder owner's filtered list", () => {
    role.canEdit = false;
    renderPage();
    expect(screen.getByRole("link", { name: /reminders/i }).getAttribute("href")).toBe(
      "/reminders?member=person-2",
    );
  });

  it("returns to the reminder owner's filtered list after saving", async () => {
    renderPage();
    fireEvent.change(await screen.findByLabelText("Value"), { target: { value: "72.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByText("/reminders?member=person-2")).toBeTruthy());
    expect(vi.mocked(api.createMeasurement).mock.calls[0][1]).toMatchObject({ member_id: "person-2", metric_type: "weight", value: 72.5 });
  });

  it("returns to the reminder owner's filtered list after cancelling", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.getByText("/reminders?member=person-2")).toBeTruthy());
    expect(api.createMeasurement).not.toHaveBeenCalled();
  });

  it("stays on the reminder after another and returns only after ordinary Save", async () => {
    renderPage();
    fireEvent.change(await screen.findByLabelText("Value"), { target: { value: "72.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await screen.findByText("Reading saved. Add the next reading.");
    expect(screen.getByText("/log/event-1")).toBeTruthy();
    expect(screen.queryByText("/reminders?member=person-2")).toBeNull();
    const value = screen.getByLabelText("Value") as HTMLInputElement;
    expect(value.value).toBe("");
    expect(document.activeElement).toBe(value);
    expect(vi.mocked(api.createMeasurement).mock.calls[0][1]).toMatchObject({
      member_id: "person-2", metric_type: "weight", value: 72.5,
    });
    fireEvent.change(value, { target: { value: "72.6" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByText("/reminders?member=person-2")).toBeTruthy());
    expect(api.createMeasurement).toHaveBeenCalledTimes(2);
    expect(vi.mocked(api.createMeasurement).mock.calls[1][1]).toMatchObject({
      member_id: "person-2", metric_type: "weight", value: 72.6,
    });
  });

  it("a lost first response retried under another stays on the route and focuses the blank Value", async () => {
    let finish!: (v: unknown) => void;
    vi.mocked(api.createMeasurement).mockReset();
    vi.mocked(api.createMeasurement)
      .mockRejectedValueOnce(new Error("response lost"))
      .mockImplementationOnce(() => new Promise((r) => { finish = r; }) as never);
    renderPage();
    fireEvent.change(await screen.findByLabelText("Value"), { target: { value: "72.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.createMeasurement).toHaveBeenCalledTimes(2));
    expect(screen.getByText("/log/event-1")).toBeTruthy();
    const calls = vi.mocked(api.createMeasurement).mock.calls;
    expect(calls[1]).toEqual(calls[0]);
    finish({ id: "reading-1", idempotent_replay: true });
    await screen.findByText("Reading saved. Add the next reading.");
    expect(screen.getByText("/log/event-1")).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByLabelText("Value"));
  });
});

/**
 * Queries do not retry, so a REJECTED read is not loading. A failed events read fell through
 * to "Reminder not found" — telling the user their reminder was removed — and a failed person
 * read left `member.isLoading || !member.data` spinning for good.
 */
describe("LogMeasurementPage over failed reads", () => {
  it("does not say 'Reminder not found' when the events read failed", async () => {
    vi.mocked(api.listEvents).mockRejectedValue(new Error("network unavailable"));
    renderPage({ seed: false });
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.queryByText("Reminder not found")).toBeNull();

    vi.mocked(api.listEvents).mockResolvedValue([event] as never);
    vi.mocked(api.getMember).mockResolvedValue({ id: "person-2", display_name: "Bob" } as never);
    await userEvent.click(retry);
    expect(await screen.findByText(/For Bob\. Saving records/)).toBeTruthy();
  });

  it("offers Try again when the person read failed, instead of a spinner that never ends", async () => {
    vi.mocked(api.listEvents).mockResolvedValue([event] as never);
    vi.mocked(api.getMember).mockRejectedValue(new Error("network unavailable"));
    renderPage({ seed: false });
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.queryByText("Loading…")).toBeNull();

    vi.mocked(api.getMember).mockResolvedValue({ id: "person-2", display_name: "Bob" } as never);
    await userEvent.click(retry);
    expect(await screen.findByText(/For Bob\. Saving records/)).toBeTruthy();
  });

  it("still says 'Reminder not found' when the events read landed without it", async () => {
    vi.mocked(api.listEvents).mockResolvedValue([] as never);
    renderPage({ seed: false });
    expect(await screen.findByText("Reminder not found")).toBeTruthy();
  });
});
