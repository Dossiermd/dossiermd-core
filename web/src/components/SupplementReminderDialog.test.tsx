import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { demoSupplements } from "../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { SupplementReminderDialog } from "./SupplementReminderDialog";
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-06-22T23:30:00Z"));
  setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "UTC" });
});
afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); vi.restoreAllMocks(); });

it("adjusts a dose with canonical account date/time inputs and serializes the original selection once", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["supplements", "f1", "notification", demoSupplements[0].member_id], demoSupplements);
  const log = vi.spyOn(api, "logSupplement").mockResolvedValue({} as Awaited<ReturnType<typeof api.logSupplement>>);
  const close = vi.fn();
  render(<QueryClientProvider client={client}><SupplementReminderDialog canEdit memberId={demoSupplements[0].member_id} familyId="f1" supplementId={demoSupplements[0].id} open onOpenChange={close} /></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Taken — adjust" }));
  const day = screen.getByLabelText("Date taken");
  const time = screen.getByLabelText("Time taken");
  expect(day).toHaveProperty("type", "date");
  expect(day).toHaveProperty("value", "2026-06-23");
  expect(time).toHaveProperty("type", "time");
  expect(time).toHaveProperty("value", "05:15");
  fireEvent.change(day, { target: { value: "2026-06-22" } });
  fireEvent.change(time, { target: { value: "08:05" } });
  fireEvent.change(screen.getByLabelText("Dose taken"), { target: { value: "250 mg" } });
  act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }));
  expect(time).toHaveProperty("value", "08:05");
  expect(time.getAttribute("aria-description")).toBe("8:05 AM");
  expect(day.getAttribute("aria-description")).toBe("06/22/2026");
  fireEvent.click(screen.getByRole("button", { name: "Log adjusted dose" }));
  await waitFor(() => expect(log).toHaveBeenCalledWith("f1", demoSupplements[0].id,
    { dose: "250 mg", taken_at: "2026-06-22T02:20:00.000Z" }, { idempotencyKey: expect.stringMatching(/^[A-Za-z0-9_-]{8,64}$/) }));
  await waitFor(() => expect(close).toHaveBeenCalledWith(false));
});

it("sends a refused 'as prescribed' dose again at the time it was tapped, but an adjusted one only as corrected", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["supplements", "f1", "notification", demoSupplements[0].member_id], demoSupplements);
  const log = vi.spyOn(api, "logSupplement").mockRejectedValue(new ApiError(422, "Check the fictional dose", undefined, true));
  render(<QueryClientProvider client={client}><SupplementReminderDialog canEdit memberId={demoSupplements[0].member_id} familyId="f1" supplementId={demoSupplements[0].id} open onOpenChange={vi.fn()} /></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Taken as prescribed" }));
  await screen.findByText("Check the highlighted details and try again.");
  vi.setSystemTime(new Date("2026-06-23T00:10:00Z"));
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(log).toHaveBeenCalledTimes(2));
  expect(log.mock.calls[1]).toEqual(log.mock.calls[0]);
  expect(log.mock.calls[0][2]).toEqual({ taken_at: "2026-06-22T23:30:00.000Z" });

  await waitFor(() => expect(screen.getByRole("button", { name: "Taken — adjust" })).toHaveProperty("disabled", false));
  fireEvent.click(screen.getByRole("button", { name: "Taken — adjust" }));
  fireEvent.click(screen.getByRole("button", { name: "Log adjusted dose" }));
  await waitFor(() => expect(log).toHaveBeenCalledTimes(3));
  await screen.findByText("Check the highlighted details and try again.");
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
});
