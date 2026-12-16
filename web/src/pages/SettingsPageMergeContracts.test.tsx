import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { formatDate, getDateStyle } from "@/lib/utils";
import { renderSettings } from "@/test/settingsHarness";

// Preserve ours' pre-merge SettingsPage tests through the real section/provider harness.
// Settings rolls failed controls back and keeps the attempted value in a field-scoped retry.
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T12:00:00Z")); });
afterEach(() => { vi.useRealTimers(); });

async function chooseTokyo() {
  await act(async () => {
    fireEvent.change(screen.getByRole("combobox", { name: "Timezone" }), { target: { value: "Asia/Tokyo" } });
    fireEvent.mouseDown(screen.getByRole("option", { name: "Asia/Tokyo" }));
  });
}

describe("UnitsCard reflects what the account holds", () => {
  it("aRejectedUnitSaveRestoresTheRadio", async () => {
    const h = await renderSettings({ temperature_unit: "c", unit_system: "metric" });
    h.failNextProfilePatch();
    await h.pick("Temperature unit", "°F (Fahrenheit)");
    await waitFor(() => expect(h.receipt("Temperature unit").textContent).toContain("Couldn't save."));
    expect(h.profilePatch).toHaveBeenLastCalledWith({ temperature_unit: "f" });
    expect(h.value("Temperature unit")).toBe("°C (Celsius)");
    h.failNextProfilePatch();
    await h.pick("Measurement units", "Imperial");
    await waitFor(() => expect(h.receipt("Measurement units").textContent).toContain("Couldn't save."));
    expect(h.profilePatch).toHaveBeenLastCalledWith({ unit_system: "imperial" });
    expect(h.value("Measurement units")).toBe("Metric");
  });

  it("aSuccessfulUnitSaveKeepsTheNewValue", async () => {
    const h = await renderSettings({ temperature_unit: "c" });
    await h.pick("Temperature unit", "°F (Fahrenheit)");
    await waitFor(() => expect(h.receipt("Temperature unit").textContent).toBe("Saved"));
    expect(h.value("Temperature unit")).toBe("°F (Fahrenheit)");
    expect(h.auth().user?.temperature_unit).toBe("f");
  });

  it("overlappingFailedSavesEndOnWhatTheAccountHolds", async () => {
    const h = await renderSettings({ temperature_unit: "c" });
    const first = h.deferProfilePatch();
    await h.pick("Temperature unit", "°F (Fahrenheit)");
    await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
    const second = h.deferProfilePatch();
    await h.pick("Temperature unit", "°C (Celsius)");
    expect(h.profilePatch).toHaveBeenCalledOnce();
    await first.reject(new Error("offline"));
    await waitFor(() => expect(h.profilePatch).toHaveBeenCalledTimes(2));
    expect(h.receipt("Temperature unit").textContent).toBe("Saving…");
    await second.reject(new Error("offline"));
    await waitFor(() => expect(h.receipt("Temperature unit").textContent).toContain("Couldn't save."));
    expect(h.value("Temperature unit")).toBe("°C (Celsius)");
    expect(h.auth().user?.temperature_unit).toBe("c");
  });
});

describe("confirmed account format settings", () => {
  it("does not import device styles until the account holder chooses", async () => {
    const h = await renderSettings({ date_style: null, time_style: null }, { storage: { mm_date_style: "mdy", mm_time_style: "h12" } });
    expect(screen.getByText("Use this device's saved date and time format for your account?")).toBeTruthy();
    expect(screen.getAllByText("Automatic (from your country: United Kingdom)")).toHaveLength(2);
    expect(h.profilePatch).not.toHaveBeenCalled();
    h.failNextProfilePatch();
    await h.click("Use Automatic");
    await waitFor(() => expect(h.receipt("Saved device formats").textContent).toContain("Couldn't save."));
    expect(h.profilePatch).toHaveBeenCalledWith({ date_style: "auto", time_style: "auto" });
    expect(localStorage.getItem("mm_date_style")).toBe("mdy");
    expect(localStorage.getItem("mm_time_style")).toBe("h12");
    expect(getDateStyle()).toBe("auto");
  });

  it("sends only the changed field, publishes the receipt and clears legacy candidates", async () => {
    const h = await renderSettings({ date_style: null, time_style: null }, { storage: { mm_date_style: "long" } });
    const gate = h.deferProfilePatch();
    await h.pick("Date format", "MM/DD/YYYY");
    await waitFor(() => expect(h.profilePatch).toHaveBeenCalledWith({ date_style: "mdy" }));
    expect(h.receipt("Date format").textContent).toBe("Saving…");
    expect(getDateStyle()).toBe("auto");
    expect(localStorage.getItem("mm_date_style")).toBe("long");
    await gate.confirm({ date_style: "mdy" });
    await waitFor(() => expect(h.receipt("Date format").textContent).toBe("Saved"));
    expect(formatDate("2026-06-22")).toBe("06/22/2026");
    expect(localStorage.getItem("mm_date_style")).toBeNull();
  });

  it("keeps a rejected selection visible beside an accessible error and retries it explicitly", async () => {
    const h = await renderSettings({ date_style: "auto", time_style: "auto" });
    h.failNextProfilePatch();
    await h.pick("Time format", "12-hour");
    await waitFor(() => expect(h.receipt("Time format").textContent).toContain("Couldn't save."));
    expect(h.value("Time format")).toBe("Automatic (from your country: United Kingdom)");
    expect(h.retryChoice("Time format").textContent).toContain("12-hour");
    expect(h.receipt("Time format").getAttribute("role")).toBe("status");
    expect(getDateStyle()).toBe("auto");
    await h.click("Retry Time format: 12-hour");
    await waitFor(() => expect(h.receipt("Time format").textContent).toBe("Saved"));
    expect(h.profilePatch).toHaveBeenLastCalledWith({ time_style: "h12" });
  });

  it("ignores malformed, auto-only or already claimed legacy styles", async () => {
    const h = await renderSettings({ date_style: null, time_style: null }, { storage: { mm_date_style: "garbage", mm_time_style: "auto" } });
    expect(screen.queryByText("Use this device's saved date and time format for your account?")).toBeNull();
    expect(h.profilePatch).not.toHaveBeenCalled();
  });
});

it("serializes rapid format picks and only announces the latest confirmed choice", async () => {
  const h = await renderSettings({ date_style: "auto" });
  const first = h.deferProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
  const second = h.deferProfilePatch();
  await h.pick("Date format", "YYYY-MM-DD");
  expect(h.profilePatch).toHaveBeenCalledOnce();
  await first.confirm({ date_style: "mdy" });
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledTimes(2));
  expect(h.receipt("Date format").textContent).toBe("Saving…");
  await second.confirm({ date_style: "ymd" });
  await waitFor(() => expect(h.receipt("Date format").textContent).toBe("Saved"));
  expect(formatDate("2026-06-22")).toBe("2026-06-22");
});

it("refuses a pending format receipt after this component changes account", async () => {
  const h = await renderSettings({ date_style: null, time_style: null }, { storage: { mm_date_style: "long" } });
  const original = h.auth().user!;
  let settle!: (value: typeof original) => void;
  h.profilePatch.mockImplementationOnce(() => new Promise(resolve => { settle = resolve; }));
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(settle).toBeTypeOf("function"));
  await h.receiveProfile({ id: "format-B", country: "US", date_style: "auto", time_style: "auto" });
  await act(async () => settle({ ...original, date_style: "mdy" }));
  expect(h.receipt("Date format").textContent).toBe("");
  expect(getDateStyle()).toBe("auto");
  expect(h.auth().user?.id).toBe("format-B");
  expect(localStorage.getItem("mm_date_style")).toBe("long");
});

it("retains an unconfirmed attempt when a stale receipt cannot be reconciled", async () => {
  const h = await renderSettings({ country: "US", date_style: "auto", time_style: "auto" });
  const gate = h.deferProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
  await h.receiveProfile({ display_name: "Updated elsewhere" });
  vi.mocked(api.me).mockResolvedValueOnce(h.auth().user!);
  await gate.confirm({ country: "GB", date_style: "mdy" });
  await waitFor(() => expect(h.receipt("Date format").textContent).toContain("Couldn't save."));
  expect(h.retryChoice("Date format").textContent).toContain("MM/DD/YYYY");
  expect(getDateStyle()).toBe("auto");
});

it("keeps confirmed MDY when an earlier timezone save completes last", async () => {
  const h = await renderSettings({ date_style: "auto" });
  const original = h.auth().user!;
  let settle!: (value: typeof original) => void;
  h.profilePatch.mockImplementationOnce(() => new Promise(resolve => { settle = resolve; }));
  await chooseTokyo();
  await waitFor(() => expect(settle).toBeTypeOf("function"));
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.receipt("Date format").textContent).toBe("Saved"));
  await act(async () => settle({ ...original, timezone: "Asia/Tokyo" }));
  expect(getDateStyle()).toBe("mdy");
  expect(h.value("Date format")).toBe("MM/DD/YYYY");
  expect(api.me).toHaveBeenCalled();
});

it("keeps a failed MDY choice across unrelated confirmed profile updates until a newer choice succeeds", async () => {
  const h = await renderSettings({ date_style: "auto" });
  h.failNextProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.receipt("Date format").textContent).toContain("Couldn't save."));
  await h.receiveProfile({ date_style: "dmy", timezone: "Asia/Tokyo" });
  expect(h.value("Date format")).toBe("DD/MM/YYYY");
  expect(h.retryChoice("Date format").textContent).toContain("MM/DD/YYYY");
  expect(formatDate("2026-06-22")).toBe("22/06/2026");
  const gate = h.deferProfilePatch();
  await h.pick("Date format", "YYYY-MM-DD");
  expect(h.receipt("Date format").textContent).toBe("Saving…");
  await gate.confirm({ date_style: "ymd" });
  await waitFor(() => expect(h.receipt("Date format").textContent).toBe("Saved"));
  expect(h.value("Date format")).toBe("YYYY-MM-DD");
  expect(screen.queryByRole("button", { name: "Retry Date format: MM/DD/YYYY" })).toBeNull();
});

// Ours: "clears a failed attempt when a later timezone save succeeds". Settings makes
// receipts field-scoped, so another field's success must preserve this failed retry.
it("keeps a failed format attempt when a later timezone save succeeds", async () => {
  const h = await renderSettings({ date_style: "auto" });
  h.failNextProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.receipt("Date format").textContent).toContain("Couldn't save."));
  await chooseTokyo();
  expect((await within(screen.getByRole("group", { name: "Timezone" })).findByText("Saved")).getAttribute("role")).toBe("status");
  expect(h.auth().user?.timezone).toBe("Asia/Tokyo");
  expect(h.retryChoice("Date format").textContent).toContain("MM/DD/YYYY");
  expect(getDateStyle()).toBe("auto");
});

it("clears a failed draft when the settings owner changes", async () => {
  const h = await renderSettings({ date_style: "auto" });
  h.failNextProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.receipt("Date format").textContent).toContain("Couldn't save."));
  await h.receiveProfile({ id: "format-B", date_style: "ymd" });
  expect(h.value("Date format")).toBe("YYYY-MM-DD");
  expect(h.receipt("Date format").textContent).toBe("");
  expect(screen.queryByRole("button", { name: "Retry Date format: MM/DD/YYYY" })).toBeNull();
});

it("announces Saved after a rejected receipt only when the reread confirms the attempted styles", async () => {
  const h = await renderSettings({ date_style: "auto" });
  const gate = h.deferProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
  await h.receiveProfile({ display_name: "Updated elsewhere" });
  vi.mocked(api.me).mockClear();
  await gate.confirm({ date_style: "mdy" });
  await waitFor(() => expect(h.receipt("Date format").textContent).toBe("Saved"));
  expect(api.me).toHaveBeenCalledOnce();
  expect(getDateStyle()).toBe("mdy");
});

it("keeps a failed style attempt when a later timezone receipt is rejected and its reread does not confirm", async () => {
  const h = await renderSettings({ date_style: "auto" });
  h.failNextProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.receipt("Date format").textContent).toContain("Couldn't save."));
  const gate = h.deferProfilePatch();
  await chooseTokyo();
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledTimes(2));
  await h.receiveProfile({ display_name: "Updated elsewhere" });
  vi.mocked(api.me).mockResolvedValueOnce(h.auth().user!);
  await gate.confirm({ timezone: "Asia/Tokyo" });
  expect((await within(screen.getByRole("group", { name: "Timezone" })).findByText("Couldn't save. Try again.")).getAttribute("role")).toBe("status");
  expect(h.receipt("Date format").textContent).toContain("Couldn't save.");
  expect(h.retryChoice("Date format").textContent).toContain("MM/DD/YYYY");
  expect(h.retryChoice("Timezone").textContent).toContain("Asia/Tokyo");
  expect(getDateStyle()).toBe("auto");
});
