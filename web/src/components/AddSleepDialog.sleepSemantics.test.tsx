import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi, beforeEach, afterEach } from "vitest";
import { AddSleepDialog } from "./AddSleepDialog";
import type { SleepEntry } from "@/lib/types";
import { setUserTimeZone } from "@/lib/utils";
import { ApiError } from "@/lib/api";
import { toast } from "sonner";
const api = vi.hoisted(() => ({ createSleep: vi.fn(), updateSleep: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api, ApiError: class extends Error {
    status = 422;
    isApiResponse = true;
  } }));
// Creates go through the keyed form write, which reads the signed-in owner.
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...await original<typeof import("@/providers/AuthProvider")>(),
  useAuth: () => ({ user: { id: "u1" } }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
afterEach(() => setUserTimeZone(null));
beforeEach(() => { setUserTimeZone("UTC"); vi.clearAllMocks(); api.createSleep.mockResolvedValue({}); api.updateSleep.mockResolvedValue({}); });
function show(entry?: SleepEntry) { render(<QueryClientProvider client={new QueryClient()}><AddSleepDialog familyId="f" memberId="p" memberName="Ada" open entry={entry}/></QueryClientProvider>); }
function save() { fireEvent.submit(screen.getByRole("dialog").querySelector("form")!); }
// A live 409 on the keyed create still points at the night already logged
// (TWIN: Android SleepScreen / iOS dispatchNight 409 hand-off), and is sent once.
it("a duplicate night on create points at the existing night", async () => {
  const duplicate = Object.assign(new (ApiError as unknown as new (message: string) => Error)("That night is already logged."), { status: 409 });
  api.createSleep.mockRejectedValue(duplicate);
  show();
  save();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("You've already logged this night — edit that night instead."));
  expect(api.createSleep).toHaveBeenCalledTimes(1);
});
it("sends bed times without inventing asleep minutes", async () => {
  show();
  save();
  await waitFor(() => expect(api.createSleep).toHaveBeenCalled());
  expect(api.createSleep.mock.calls[0][1]).toMatchObject({ duration_min: null, duration_basis: "unknown" });
});
it("sends an explicit reported duration and clears old times", async () => {
  show();
  fireEvent.click(screen.getByText("Just how long"));
  fireEvent.change(screen.getByLabelText("Hours"), { target: { value: "7" } });
  fireEvent.change(screen.getByLabelText("Minutes"), { target: { value: "0" } });
  save();
  await waitFor(() => expect(api.createSleep).toHaveBeenCalled());
  expect(api.createSleep.mock.calls[0][1]).toMatchObject({ duration_min: 420, duration_basis: "reported", sleep_start: null, sleep_end: null });
});
const device = { id: "s", member_id: "p", night_of: "2026-07-02", source: "device", sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z", duration_min: 420, duration_basis: "device", journal: "old" } as SleepEntry;
it("note-only edits omit stored asleep data", async () => {
  show(device);
  fireEvent.change(screen.getByLabelText(/Notes/), { target: { value: "new note" } });
  save();
  await waitFor(() => expect(api.updateSleep).toHaveBeenCalled());
  const body = api.updateSleep.mock.calls[0][2];
  expect(body).not.toHaveProperty("duration_min");
  expect(body).not.toHaveProperty("duration_basis");
});
it("deliberately selecting bed-times-only clears a stored total", async () => {
  show(device);
  fireEvent.click(screen.getByText("Just how long"));
  fireEvent.click(screen.getByText("Bed & wake time"));
  save();
  await waitFor(() => expect(api.updateSleep).toHaveBeenCalled());
  expect(api.updateSleep.mock.calls[0][2]).toMatchObject({ duration_min: null, duration_basis: "unknown" });
});
it("422 keeps entered values and an inline error", async () => {
  // A server refusal (status 422): the keyed create shows its reason; a status-less error
  // would read as a lost answer ("couldn't confirm"), not a refusal.
  api.createSleep.mockRejectedValue(new (ApiError as unknown as new (message: string) => Error)("Time asleep can't be longer than time in bed."));
  show();
  save();
  expect(await screen.findByText(/Time asleep can't be longer than time in bed\./)).toBeTruthy();
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect((screen.getByLabelText("Bedtime") as HTMLInputElement).value).toBe("23:00");
});
it.each([
  ["UTC", "2026-07-01T23:00:00Z", "2026-07-02T06:00:30Z"],
  ["Europe/London", "2026-03-28T23:00:00+00:00", "2026-03-29T07:00:30+01:00"],
  ["Asia/Kathmandu", "2026-07-01T23:00:00+05:45", "2026-07-02T06:00:30+05:45"],
])("note edits omit unchanged timestamps with seconds: %s", async (zone, sleep_start, sleep_end) => {
  setUserTimeZone(zone);
  show({ ...device, night_of: sleep_end.slice(0, 10), sleep_start, sleep_end, duration_min: 420.5 });
  fireEvent.change(screen.getByLabelText(/Notes/), { target: { value: "new note" } });
  save();
  await waitFor(() => expect(api.updateSleep).toHaveBeenCalled());
  expect(api.updateSleep.mock.calls[0][2]).toEqual({ journal: "new note" });
});
it.each([null, 420.5])("untimed note edit preserves the stored total %s", async (duration_min) => {
  show({ ...device, sleep_start: null, sleep_end: null, duration_min, duration_basis: duration_min == null ? "unknown" : "reported" });
  fireEvent.change(screen.getByLabelText(/Notes/), { target: { value: "new note" } });
  save();
  await waitFor(() => expect(api.updateSleep).toHaveBeenCalled());
  expect(api.updateSleep.mock.calls[0][2]).toEqual({ journal: "new note" });
});
it("changing only wake time preserves the original start and total", async () => {
  show(device);
  fireEvent.change(screen.getByLabelText("Wake time"), { target: { value: "08:00" } });
  save();
  await waitFor(() => expect(api.updateSleep).toHaveBeenCalled());
  const body = api.updateSleep.mock.calls[0][2];
  expect(body).toHaveProperty("sleep_end");
  expect(body).not.toHaveProperty("sleep_start");
  expect(body).not.toHaveProperty("duration_min");
});

// TWIN: SleepSemanticsWireTest.kt / SleepSemanticsWireTests.swift changed-clock vectors.
it.each([
  ["Asia/Kathmandu", "2026-07-01T23:00:00+05:45", "2026-07-02T07:00:00+05:45", "2026-07-02T02:15:00.000Z", 540],
  ["Europe/London", "2026-03-28T23:00:00+00:00", "2026-03-29T07:00:00+01:00", "2026-03-29T07:00:00.000Z", 480],
  ["Europe/London", "2026-10-24T23:00:00+01:00", "2026-10-25T07:00:00+00:00", "2026-10-25T08:00:00.000Z", 600],
])("changed wake clock uses the night zone across %s: %s", async (zone, sleep_start, sleep_end, expectedEnd, minutes) => {
  setUserTimeZone(zone);
  show({ ...device, night_of: sleep_end.slice(0, 10), sleep_start, sleep_end });
  expect((screen.getByLabelText("Wake time") as HTMLInputElement).value).toBe("07:00");
  fireEvent.change(screen.getByLabelText("Wake time"), { target: { value: "08:00" } });
  save();
  await waitFor(() => expect(api.updateSleep).toHaveBeenCalled());
  const patch = api.updateSleep.mock.calls[0][2];
  expect(patch.sleep_end).toBe(expectedEnd);
  expect(patch).not.toHaveProperty("sleep_start");
  expect(patch).not.toHaveProperty("duration_min");
  expect((Date.parse(patch.sleep_end) - Date.parse(sleep_start)) / 60000).toBe(minutes);
});
