import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { demoSupplements } from "../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import { legacySchedule } from "@/lib/doseSchedule";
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
  render(<QueryClientProvider client={client}><MemoryRouter><SupplementReminderDialog canEdit memberId={demoSupplements[0].member_id} familyId="f1" supplementId={demoSupplements[0].id} open onOpenChange={close} /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Taken earlier, or a different dose" }));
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
  fireEvent.click(screen.getByRole("button", { name: "Log dose" }));
  await waitFor(() => expect(log).toHaveBeenCalledWith("f1", demoSupplements[0].id,
    { dose: "250 mg", taken_at: "2026-06-22T02:20:00.000Z" }, { idempotencyKey: expect.stringMatching(/^[A-Za-z0-9_-]{8,64}$/) }));
  await waitFor(() => expect(close).toHaveBeenCalledWith(false));
});

it("sends a refused 'taken now' dose again at the time it was tapped, but an adjusted one only as corrected", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["supplements", "f1", "notification", demoSupplements[0].member_id], demoSupplements);
  const log = vi.spyOn(api, "logSupplement").mockRejectedValue(new ApiError(422, "Check the fictional dose", undefined, true));
  render(<QueryClientProvider client={client}><MemoryRouter><SupplementReminderDialog canEdit memberId={demoSupplements[0].member_id} familyId="f1" supplementId={demoSupplements[0].id} open onOpenChange={vi.fn()} /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Taken now" }));
  await screen.findByText("Check the highlighted details and try again.");
  vi.setSystemTime(new Date("2026-06-23T00:10:00Z"));
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(log).toHaveBeenCalledTimes(2));
  expect(log.mock.calls[1]).toEqual(log.mock.calls[0]);
  expect(log.mock.calls[0][2]).toEqual({ taken_at: "2026-06-22T23:30:00.000Z" });

  await waitFor(() => expect(screen.getByRole("button", { name: "Taken earlier, or a different dose" })).toHaveProperty("disabled", false));
  fireEvent.click(screen.getByRole("button", { name: "Taken earlier, or a different dose" }));
  fireEvent.click(screen.getByRole("button", { name: "Log dose" }));
  await waitFor(() => expect(log).toHaveBeenCalledTimes(3));
  await screen.findByText("Check the highlighted details and try again.");
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
});

it("files a dose answered after midnight on the day its reminder was for", async () => {
  // 00:05 on 23 June in Kathmandu.
  vi.setSystemTime(new Date("2026-06-22T18:20:00Z"));
  const item = demoSupplements[0];
  const log = vi.spyOn(api, "logSupplement").mockResolvedValue({} as Awaited<ReturnType<typeof api.logSupplement>>);
  const answer = async (dueOn: string, adjusted: boolean, tz: string | null = "Asia/Kathmandu", time?: string, days: string[] = [], reminderTime?: string) => {
    log.mockClear();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    client.setQueryData(["supplements", "f1", "notification", item.member_id], [{ ...item, schedule: { ...legacySchedule("daily", "2026-06-01", ["23:59"]), tz } }]);
    render(<QueryClientProvider client={client}><MemoryRouter><SupplementReminderDialog canEdit memberId={item.member_id} familyId="f1" supplementId={item.id} dueOn={dueOn} reminderTime={reminderTime} open onOpenChange={vi.fn()} /></MemoryRouter></QueryClientProvider>);
    if (adjusted) {
      fireEvent.click(screen.getByRole("button", { name: "Taken earlier, or a different dose" }));
      fireEvent.change(screen.getByLabelText("Dose taken"), { target: { value: "250 mg" } });
      for (const day of days) fireEvent.change(screen.getByLabelText("Date taken"), { target: { value: day } });
      if (time) fireEvent.change(screen.getByLabelText("Time taken"), { target: { value: time } });
    }
    fireEvent.click(screen.getByRole("button", { name: adjusted ? "Log dose" : "Taken now" }));
    await waitFor(() => expect(log).toHaveBeenCalledTimes(1));
    cleanup();
    return log.mock.calls[0][2];
  };
  const now = "2026-06-22T18:20:00.000Z";
  expect(await answer("2026-06-22", false)).toEqual({ taken_on: "2026-06-22" });
  expect(await answer("2026-06-22", true)).toEqual({ taken_on: "2026-06-22", dose: "250 mg", taken_at: now });
  // 23:58 with the date left alone is yesterday's 23:58, never one still to come.
  expect(await answer("2026-06-22", true, "Asia/Kathmandu", "23:58"))
    .toEqual({ taken_on: "2026-06-22", dose: "250 mg", taken_at: "2026-06-22T18:13:00.000Z" });
  expect(await answer("2026-06-22", true, "Asia/Kathmandu", "00:10"))
    .toEqual({ taken_on: "2026-06-22", dose: "250 mg", taken_at: "2026-06-22T18:25:00.000Z" });
  // A date picked by hand wins: the late day only when that is the date picked, else the server
  // files the dose on the day it was taken.
  expect(await answer("2026-06-22", true, "Asia/Kathmandu", "23:30", ["2026-06-22"]))
    .toEqual({ taken_on: "2026-06-22", dose: "250 mg", taken_at: "2026-06-22T17:45:00.000Z" });
  expect(await answer("2026-06-22", true, "Asia/Kathmandu", "23:30", ["2026-06-21"]))
    .toEqual({ dose: "250 mg", taken_at: "2026-06-21T17:45:00.000Z" });
  // Back on the date it opened with, it counts as left alone: never a time still to come.
  expect(await answer("2026-06-22", true, "Asia/Kathmandu", "23:58", ["2026-06-21", "2026-06-23"]))
    .toEqual({ taken_on: "2026-06-22", dose: "250 mg", taken_at: "2026-06-22T18:13:00.000Z" });
  expect(await answer("2026-06-23", false)).toEqual({ taken_at: now });
  expect(await answer("2026-06-22", false, null)).toEqual({ taken_at: now });
  // It names the reminder it answers and that reminder's day.
  const named = { reminder_time: "23:59", reminder_on: "2026-06-22" };
  expect(await answer("2026-06-22", false, "Asia/Kathmandu", undefined, [], "23:59")).toEqual({ taken_on: "2026-06-22", ...named });
  expect(await answer("2026-06-22", true, "Asia/Kathmandu", undefined, [], "23:59")).toMatchObject(named);
});

it("logs 'taken now' after the adjusted time was emptied", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["supplements", "f1", "notification", demoSupplements[0].member_id], demoSupplements);
  const log = vi.spyOn(api, "logSupplement").mockResolvedValue({} as Awaited<ReturnType<typeof api.logSupplement>>);
  render(<QueryClientProvider client={client}><MemoryRouter><SupplementReminderDialog canEdit memberId={demoSupplements[0].member_id} familyId="f1" supplementId={demoSupplements[0].id} open onOpenChange={vi.fn()} /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Taken earlier, or a different dose" }));
  fireEvent.change(screen.getByLabelText("Time taken"), { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  fireEvent.click(screen.getByRole("button", { name: "Taken now" }));
  await waitFor(() => expect(log).toHaveBeenCalledTimes(1));
  expect(log.mock.calls[0][2]).toEqual({ taken_at: "2026-06-22T23:30:00.000Z" });
});

it("offers 'remind me in an hour' only while a reminder can be snoozed, and logs nothing", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["supplements", "f1", "notification", demoSupplements[0].member_id], demoSupplements);
  const log = vi.spyOn(api, "logSupplement");
  const snooze = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue(undefined);
  const close = vi.fn();
  const dialog = (onSnooze?: () => Promise<unknown>) => <QueryClientProvider client={client}><MemoryRouter><SupplementReminderDialog canEdit memberId={demoSupplements[0].member_id} familyId="f1" supplementId={demoSupplements[0].id} onSnooze={onSnooze} open onOpenChange={close} /></MemoryRouter></QueryClientProvider>;
  const { rerender } = render(dialog());
  expect(screen.queryByRole("button", { name: "Remind me in an hour" })).toBeNull();
  rerender(dialog(snooze));
  fireEvent.click(screen.getByRole("button", { name: "Remind me in an hour" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Remind me in an hour" })).toHaveProperty("disabled", false));
  expect(snooze).toHaveBeenCalledTimes(1);
  expect(close).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Remind me in an hour" }));
  await waitFor(() => expect(close).toHaveBeenCalledWith(false));
  expect(log).not.toHaveBeenCalled();
});

it("does not offer to leave for the item's page while a dose's answer is unknown", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["supplements", "f1", "notification", demoSupplements[0].member_id], demoSupplements);
  vi.spyOn(api, "logSupplement").mockRejectedValue(new TypeError("Failed to fetch"));
  render(<QueryClientProvider client={client}><MemoryRouter><SupplementReminderDialog canEdit memberId={demoSupplements[0].member_id} familyId="f1" supplementId={demoSupplements[0].id} open onOpenChange={vi.fn()} /></MemoryRouter></QueryClientProvider>);
  expect(screen.getByRole("link", { name: `Open ${demoSupplements[0].name}` })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Taken now" }));
  await screen.findByRole("button", { name: "Retry" });
  expect(screen.queryByRole("link", { name: `Open ${demoSupplements[0].name}` })).toBeNull();
});

it("records a skipped dose against its reminder", async () => {
  const item = demoSupplements[0];
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["supplements", "f1", "notification", item.member_id], demoSupplements);
  const log = vi.spyOn(api, "logSupplement").mockResolvedValue({} as Awaited<ReturnType<typeof api.logSupplement>>);
  const close = vi.fn();
  render(<QueryClientProvider client={client}><MemoryRouter><SupplementReminderDialog canEdit memberId={item.member_id} familyId="f1" supplementId={item.id} dueOn="2026-06-23" reminderTime="05:00" open onOpenChange={close} /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Skip this dose" }));
  await waitFor(() => expect(close).toHaveBeenCalledWith(false));
  expect(log.mock.calls.map((c) => c[2])).toEqual([
    { taken_at: "2026-06-22T23:30:00.000Z", reminder_time: "05:00", reminder_on: "2026-06-23", status: "skipped" },
  ]);
});
