import { SETTINGS_SECTIONS } from "@/lib/settingsSections";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, clearTokens, sessionEpoch } from "@/lib/api";
import { accountPolicy } from "@/components/AccountAcceptanceFields.fixtures";
import { formatDate, getDateStyle } from "@/lib/utils";
import { renderSettings } from "@/test/settingsHarness";
import { demoMe, demoUnit } from "../../.storybook/withApp";
import { RequireFlag } from "@/lib/featureFlags";
import { SettingsPage } from "./SettingsPage";

beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T12:00:00Z")); });
afterEach(() => { vi.useRealTimers(); });

it("announces a confirmed save, then rolls back a refused pick", async () => {
  const h = await renderSettings({ unit_system: "metric" });
  const first = h.deferProfilePatch();
  await h.pick("Measurement units", "Imperial");
  expect(h.receipt("Measurement units").textContent).toMatch(/^Saving…$/);
  await first.confirm({ unit_system: "imperial" });
  await waitFor(() => expect(h.receipt("Measurement units").textContent).toMatch(/^Saved$/));
  const second = h.deferProfilePatch();
  await h.pick("Measurement units", "Metric");
  await second.reject(new Error("offline"));
  await waitFor(() => expect(h.value("Measurement units")).toBe("Imperial"));
  expect(h.receipt("Measurement units").textContent).toContain("Couldn't save. Try again.");
  expect(h.retryChoice("Measurement units").textContent).toContain("Metric");
});

it.each([new Error("offline"), new ApiError(422, "Invalid choice"), new ApiError(503, "Unavailable")])("retains refused format choices only beside Retry (%s)", async error => {
  const h = await renderSettings({ date_style: "auto" });
  vi.mocked(api.updateProfile).mockRejectedValueOnce(error);
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.receipt("Date format").textContent).toContain("Couldn't save. Try again."));
  expect(h.value("Date format")).toContain("Automatic");
  expect(h.retryChoice("Date format").textContent).toContain("MM/DD/YYYY");
  expect(getDateStyle()).toBe("auto");
  await h.click("Retry Date format: MM/DD/YYYY");
  await waitFor(() => expect(h.receipt("Date format").textContent).toMatch(/^Saved$/));
  expect(h.profilePatch).toHaveBeenLastCalledWith({ date_style: "mdy" });
  expect(formatDate("2026-10-19")).toBe("10/19/2026");
});

it("serializes rapid same-control picks and keeps the latest attempt pending", async () => {
  const h = await renderSettings({ date_style: "auto" });
  const first = h.deferProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await h.pick("Date format", "YYYY-MM-DD");
  expect(h.profilePatch).toHaveBeenCalledTimes(1);
  const second = h.deferProfilePatch();
  await first.confirm({ date_style: "mdy" });
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledTimes(2));
  expect(h.receipt("Date format").textContent).toMatch(/^Saving…$/);
  await second.reject(new Error("offline"));
  expect(h.value("Date format")).toBe("MM/DD/YYYY");
  expect(h.retryChoice("Date format").textContent).toContain("YYYY-MM-DD");
});

it("twoFeatureTogglesPreserveBothChanges", async () => {
  const h = await renderSettings({ hidden_features: ["cycle", "journal", "future_key"] });
  const gate = h.deferProfilePatch();
  fireEvent.click(screen.getByRole("switch", { name: "Show Menstrual cycle in the menu" }));
  fireEvent.click(screen.getByRole("switch", { name: "Show Journal in the menu" }));
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledTimes(1));
  await gate.confirm({ hidden_features: ["journal", "future_key"] });
  await waitFor(() => expect(h.confirmedHidden).toEqual(["future_key"]));
  expect(h.profilePatch.mock.calls.map(c => c[0])).toEqual([
    { hidden_features: ["journal", "future_key"] }, { hidden_features: ["future_key"] },
  ]);
});

it("profileEventRefetchesBeforeNextWholeListWrite", async () => {
  const h = await renderSettings({ hidden_features: ["cycle", "journal", "future_key"] });
  const gate = h.deferProfilePatch();
  const first = h.auth().setFeatureVisibility!("cycle", true);
  const second = h.auth().setFeatureVisibility!("journal", true);
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
  await h.receiveProfile({ hidden_features: ["journal", "future_key", "sleep"] });
  await gate.confirm({ hidden_features: ["journal", "future_key", "sleep"] });
  await act(async () => { await first; await second; });
  expect(h.confirmedHidden).toEqual(["future_key", "sleep"]);
});

it("logoutRetiresQueuedWritesAndReceipts", async () => {
  const h = await renderSettings({ hidden_features: ["cycle", "journal"] });
  const gate = h.deferProfilePatch();
  const first = h.auth().setFeatureVisibility!("cycle", true).catch(() => false);
  const second = h.auth().setFeatureVisibility!("journal", true).catch(() => false);
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
  await act(async () => { clearTokens(); });
  await gate.confirm({ hidden_features: [] });
  await act(async () => { await first; await second; });
  expect(h.profilePatch).toHaveBeenCalledTimes(1);
  expect(h.auth().user).toBeNull();
  expect(screen.queryByText(/^Saved$/)).toBeNull();
});

it("unitPatchRequiresConfirmedUsageRead", async () => {
  const h = await renderSettings({});
  await waitFor(() => expect(screen.getByRole("switch", { name: "Weekly summary email" }).getAttribute("disabled")).toBeNull());
  vi.mocked(api.unitUsage).mockRejectedValueOnce(new Error("offline"));
  fireEvent.click(screen.getByRole("switch", { name: "Weekly summary email" }));
  await waitFor(() => expect(h.receipt("Weekly summary email").textContent).toContain("Couldn't save. Try again."));
  expect(screen.getByRole("switch", { name: "Weekly summary email" }).getAttribute("aria-checked")).toBe("false");
  expect(h.retryChoice("Weekly summary email").textContent).toContain("On");
  await h.click("Retry Weekly summary email: On");
  await waitFor(() => expect(h.receipt("Weekly summary email").textContent).toMatch(/^Saved$/));
});

it("serializes different family controls through their fresh usage confirmations", async () => {
  const h = await renderSettings({});
  const first = screen.getByRole("switch", { name: "Weekly summary email" });
  await waitFor(() => expect(first.getAttribute("disabled")).toBeNull());
  const readUsage = vi.mocked(api.unitUsage).getMockImplementation()!;
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  vi.mocked(api.unitUsage).mockImplementationOnce(async family => {
    const snapshot = await readUsage(family);
    await held;
    return snapshot;
  });
  fireEvent.click(first);
  await waitFor(() => expect(api.updateUnit).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("switch", { name: "Hide past reminders" }));
  // Flush dispatch microtasks: a second independent PATCH would overtake the held read.
  await act(async () => { await Promise.resolve(); });
  expect(api.updateUnit).toHaveBeenCalledTimes(1);
  await act(async () => release());
  await waitFor(() => expect(h.receipt("Hide past reminders").textContent).toBe("Saved"));
  expect(h.receipt("Weekly summary email").textContent).toBe("Saved");
  expect(first.getAttribute("aria-checked")).toBe("true");
  expect(screen.getByRole("switch", { name: "Hide past reminders" }).getAttribute("aria-checked")).toBe("false");
});

it("familySwitchRetiresUsageReceipt", async () => {
  const h = await renderSettings({ units: [demoUnit, { ...demoUnit, id: "second-family", name: "Second" }] });
  await waitFor(() => expect(screen.getByRole("switch", { name: "Hide past reminders" }).getAttribute("disabled")).toBeNull());
  let finish!: (value: typeof demoUnit) => void;
  vi.mocked(api.updateUnit).mockReturnValueOnce(new Promise(r => { finish = r; }));
  fireEvent.click(screen.getByRole("switch", { name: "Hide past reminders" }));
  await waitFor(() => expect(api.updateUnit).toHaveBeenCalled());
  await h.switchFamily("second-family");
  await act(async () => finish(demoUnit));
  expect(h.receipt("Hide past reminders").textContent).toBe("");
  expect(screen.getByRole("switch", { name: "Hide past reminders" }).getAttribute("aria-checked")).toBe("true");
});

it("retires different family controls queued behind an in-flight write on logout", async () => {
  await renderSettings({});
  const first = screen.getByRole("switch", { name: "Weekly summary email" });
  await waitFor(() => expect(first.getAttribute("disabled")).toBeNull());
  let finish!: (value: typeof demoUnit) => void;
  vi.mocked(api.updateUnit).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  fireEvent.click(first);
  await waitFor(() => expect(api.updateUnit).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("switch", { name: "Hide past reminders" }));
  await act(async () => { clearTokens(); finish(demoUnit); });
  expect(api.updateUnit).toHaveBeenCalledTimes(1);
  expect(screen.queryByText(/^Saved$/)).toBeNull();
});

it.each([false, true])("retires queued family writes after leaving Settings (switch family: %s)", async switchFamily => {
  const h = await renderSettings({ units: [demoUnit, { ...demoUnit, id: "second-family", name: "Second" }] }, { routes: [
    { path: "/settings", element: <SettingsPage /> },
    { path: "/away", element: <p>Away from Settings</p> },
  ] });
  const first = screen.getByRole("switch", { name: "Weekly summary email" });
  await waitFor(() => expect(first.getAttribute("disabled")).toBeNull());
  let finish!: (value: typeof demoUnit) => void;
  vi.mocked(api.updateUnit).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  fireEvent.click(first);
  await waitFor(() => expect(api.updateUnit).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("switch", { name: "Hide past reminders" }));
  await act(async () => { await Promise.resolve(); });
  await h.navigate("/away");
  if (switchFamily) await h.switchFamily("second-family");
  const reads = vi.mocked(api.unitUsage).mock.calls.length;
  await act(async () => finish(demoUnit));
  expect(api.updateUnit).toHaveBeenCalledTimes(1);
  expect(api.unitUsage).toHaveBeenCalledTimes(reads);
});

it("accepts the server's null receipt when resetting timezone to the device default", async () => {
  const h = await renderSettings({ timezone: "Asia/Tokyo" });
  const gate = h.deferProfilePatch();
  fireEvent.change(screen.getByRole("combobox", { name: "Timezone" }), { target: { value: "Device default" } });
  fireEvent.mouseDown(screen.getByRole("option", { name: /Device default/ }));
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledWith({ timezone: "" }));
  await gate.confirm({ timezone: null });
  expect(h.auth().user?.timezone).toBeNull();
  expect(within(screen.getByRole("group", { name: "Timezone" })).getByText("Saved", { selector: '[role="status"]' })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Retry Timezone/ })).toBeNull();
});

it("refuses a family receipt when the fresh usage does not confirm the chosen field", async () => {
  const h = await renderSettings({});
  await waitFor(() => expect(screen.getByRole("switch", { name: "Weekly summary email" }).getAttribute("disabled")).toBeNull());
  vi.mocked(api.updateUnit).mockResolvedValueOnce(demoUnit);
  fireEvent.click(screen.getByRole("switch", { name: "Weekly summary email" }));
  await waitFor(() => expect(h.receipt("Weekly summary email").textContent).toContain("Couldn't save."));
  expect(screen.getByRole("switch", { name: "Weekly summary email" }).getAttribute("aria-checked")).toBe("false");
});

it.each([false, true])("reconciles a superseded format receipt through a fresh read (read fails: %s)", async fail => {
  const h = await renderSettings({ date_style: "auto" });
  const gate = h.deferProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
  await h.receiveProfile({ date_style: "dmy", country: "GB" });
  if (fail) vi.mocked(api.me).mockRejectedValueOnce(new Error("offline"));
  await gate.confirm({ date_style: "mdy" });
  await waitFor(() => expect(h.receipt("Date format").textContent).toBe(fail ? "Couldn't save. Try again." : "Saved"));
  expect(getDateStyle()).toBe(fail ? "dmy" : "mdy");
  if (fail) expect(h.retryChoice("Date format").textContent).toContain("MM/DD/YYYY");
});

it("oldFullProfileReceiptCannotUndoNewFormat", async () => {
  const h = await renderSettings({ date_style: "auto" });
  let settle!: (value: typeof demoMe) => void;
  vi.mocked(api.updateProfile).mockImplementationOnce(() => new Promise(r => { settle = r; }));
  fireEvent.change(screen.getByRole("combobox", { name: "Timezone" }), { target: { value: "Asia/Tokyo" } });
  fireEvent.mouseDown(screen.getByRole("option", { name: "Asia/Tokyo" }));
  await waitFor(() => expect(settle).toBeTypeOf("function"));
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.receipt("Date format").textContent).toMatch(/^Saved$/));
  await act(async () => settle({ ...demoMe, date_style: "auto", timezone: "Asia/Tokyo" }));
  expect(getDateStyle()).toBe("mdy");
  expect(h.value("Date format")).toBe("MM/DD/YYYY");
});

it("devicePersistenceFailureNeverSaysSaved", async () => {
  const h = await renderSettings({});
  const original = Storage.prototype.setItem;
  const storage = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function(this: Storage, key, value) {
    if (key === "mm-theme") throw new Error("storage unavailable");
    original.call(this, key, value);
  });
  try {
    await h.pick("Mode", "Dark");
    await waitFor(() => expect(h.receipt("Mode").textContent).toContain("Couldn't save. Try again."));
    expect(h.value("Mode")).toBe("System");
    expect(screen.queryByText("Saved on this device")).toBeNull();
  } finally { storage.mockRestore(); }
});

it("hiddenRouteRestoreSharesChooserSerialization", async () => {
  const h = await renderSettings({ hidden_features: ["cycle", "journal", "future_key"] }, { routes: [
    { path: "/settings", element: <SettingsPage /> },
    { path: "/cycle", element: <RequireFlag flag="cycle"><p>Cycle content</p></RequireFlag> },
  ] });
  const gate = h.deferProfilePatch();
  fireEvent.click(screen.getByRole("switch", { name: "Show Journal in the menu" }));
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
  await h.navigate("/cycle");
  fireEvent.click(screen.getByRole("button", { name: "Turn Cycle on" }));
  await gate.confirm({ hidden_features: ["cycle", "future_key"] });
  await screen.findByText("Cycle content");
  expect(h.confirmedHidden).toEqual(["future_key"]);
});

it("a failed reconciliation never dispatches the next whole-list write", async () => {
  const h = await renderSettings({ hidden_features: ["cycle", "journal"] });
  vi.mocked(api.me).mockRejectedValueOnce(new Error("offline"));
  await expect(h.auth().setFeatureVisibility!("cycle", true)).rejects.toThrow();
  expect(h.profilePatch).not.toHaveBeenCalled();
});

it("keeps failed format retry across unrelated profile events and timezone saves", async () => {
  const h = await renderSettings({ date_style: "auto" });
  h.failNextProfilePatch();
  await h.pick("Date format", "MM/DD/YYYY");
  await waitFor(() => expect(h.receipt("Date format").textContent).toContain("Couldn't save. Try again."));
  await h.receiveProfile({ date_style: "dmy", timezone: "Asia/Tokyo" });
  expect(h.value("Date format")).toBe("DD/MM/YYYY");
  expect(h.retryChoice("Date format").textContent).toContain("MM/DD/YYYY");
  await h.pick("Time format", "12-hour");
  await waitFor(() => expect(h.receipt("Time format").textContent).toMatch(/^Saved$/));
  expect(h.retryChoice("Date format").textContent).toContain("MM/DD/YYYY");
});

describe("legacy format import", () => {
  it.each(["Use these settings", "Use Automatic"])("keeps a visible receipt after %s removes the offer", async action => {
    const h = await renderSettings({ date_style: null, time_style: null }, { storage: { mm_date_style: "mdy", mm_time_style: "h12" } });
    const gate = h.deferProfilePatch();
    await h.click(action);
    expect(h.receipt("Saved device formats").textContent).toBe("Saving…");
    await gate.confirm({});
    await waitFor(() => expect(screen.queryByRole("button", { name: action })).toBeNull());
    expect(h.receipt("Saved device formats").textContent).toBe("Saved");
    await h.receiveProfile({ display_name: "Updated elsewhere" });
    expect(h.receipt("Saved device formats").textContent).toBe("Saved");
  });

  it.each([
    ["Date format", "YYYY-MM-DD", { date_style: "ymd" }],
    ["Time format", "24-hour", { time_style: "h24" }],
  ] as const)("serializes import before a newer %s pick", async (label, choice, patch) => {
    const h = await renderSettings({ date_style: null, time_style: null }, { storage: { mm_date_style: "mdy", mm_time_style: "h12" } });
    const gate = h.deferProfilePatch();
    await h.click("Use these settings");
    await waitFor(() => expect(h.profilePatch).toHaveBeenCalledTimes(1));
    await h.pick(label, choice);
    expect(h.profilePatch).toHaveBeenCalledTimes(1);
    expect(h.receipt(label).textContent).toBe("Saving…");
    await gate.confirm({});
    await waitFor(() => expect(h.receipt(label).textContent).toBe("Saved"));
    expect(h.profilePatch.mock.calls.map(c => c[0])).toEqual([{ date_style: "mdy", time_style: "h12" }, patch]);
    expect(h.auth().user).toMatchObject(patch);
    expect(h.value(label)).toBe(choice);
  });

  it("preserves selection order and the import candidate behind repeated picker writes", async () => {
    const h = await renderSettings({ date_style: null, time_style: null }, { storage: { mm_date_style: "mdy", mm_time_style: "h12" } });
    const gate = h.deferProfilePatch();
    await h.pick("Date format", "DD/MM/YYYY");
    await waitFor(() => expect(h.profilePatch).toHaveBeenCalledTimes(1));
    await h.pick("Date format", "YYYY-MM-DD");
    await h.click("Use these settings");
    await h.pick("Time format", "24-hour");
    expect(h.profilePatch).toHaveBeenCalledTimes(1);
    await gate.confirm({});
    await waitFor(() => expect(h.receipt("Time format").textContent).toBe("Saved"));
    expect(h.profilePatch.mock.calls.map(c => c[0])).toEqual([
      { date_style: "dmy" }, { date_style: "ymd" }, { date_style: "mdy", time_style: "h12" }, { time_style: "h24" },
    ]);
    expect(h.auth().user).toMatchObject({ date_style: "mdy", time_style: "h24" });
    expect(h.receipt("Saved device formats").textContent).toBe("Saved");
  });

  it("retries the selected import after an earlier picker save clears the device offer", async () => {
    const h = await renderSettings({ date_style: null, time_style: null }, { storage: { mm_date_style: "mdy", mm_time_style: "h12" } });
    const gate = h.deferProfilePatch();
    await h.pick("Date format", "YYYY-MM-DD");
    await waitFor(() => expect(h.profilePatch).toHaveBeenCalledTimes(1));
    h.failNextProfilePatch();
    await h.click("Use these settings");
    await gate.confirm({});
    await waitFor(() => expect(h.receipt("Saved device formats").textContent).toContain("Couldn't save."));
    expect(screen.queryByRole("button", { name: "Use these settings" })).toBeNull();
    expect(localStorage.getItem("mm_date_style")).toBeNull();
    await h.click("Retry Saved device formats: Device formats");
    await waitFor(() => expect(h.receipt("Saved device formats").textContent).toBe("Saved"));
    expect(h.auth().user).toMatchObject({ date_style: "mdy", time_style: "h12" });
  });

  it("keeps an in-flight import ahead of picks from a remounted Settings card", async () => {
    const h = await renderSettings({ date_style: null, time_style: null }, {
      storage: { mm_date_style: "mdy", mm_time_style: "h12" },
      routes: [
        { path: "/settings", element: <SettingsPage /> },
        { path: "/away", element: <p>Away from Settings</p> },
      ],
    });
    const gate = h.deferProfilePatch();
    await h.click("Use these settings");
    await waitFor(() => expect(h.profilePatch).toHaveBeenCalledTimes(1));
    await h.pick("Date format", "DD/MM/YYYY"); // Retired when this card unmounts.
    await h.navigate("/away");
    await h.navigate("/settings");
    await h.pick("Date format", "YYYY-MM-DD");
    expect(h.profilePatch).toHaveBeenCalledTimes(1);
    await gate.confirm({});
    await waitFor(() => expect(h.receipt("Date format").textContent).toBe("Saved"));
    expect(h.profilePatch.mock.calls.map(c => c[0])).toEqual([
      { date_style: "mdy", time_style: "h12" }, { date_style: "ymd" },
    ]);
    expect(h.auth().user).toMatchObject({ date_style: "ymd", time_style: "h12" });
  });

  it("requires a deliberate choice, retains keys on failure and clears only after confirmation", async () => {
    const h = await renderSettings({ date_style: null, time_style: null }, { storage: { mm_date_style: "mdy", mm_time_style: "h12" } });
    expect(screen.getByText("Use this device's saved date and time format for your account?")).toBeTruthy();
    expect(h.profilePatch).not.toHaveBeenCalled();
    h.failNextProfilePatch();
    await h.click("Use these settings");
    await screen.findByText("Couldn't save. Try again.");
    expect(localStorage.getItem("mm_date_style")).toBe("mdy");
    await h.click("Use these settings");
    await waitFor(() => expect(localStorage.getItem("mm_date_style")).toBeNull());
    expect(h.profilePatch).toHaveBeenLastCalledWith({ date_style: "mdy", time_style: "h12" });
  });
  it("ignores malformed or already claimed device styles", async () => {
    const h = await renderSettings({ date_style: "ymd" }, { storage: { mm_date_style: "mdy" } });
    expect(screen.queryByText("Use this device's saved date and time format for your account?")).toBeNull();
    expect(h.profilePatch).not.toHaveBeenCalled();
  });
});

describe("Settings section navigation and explicit forms", () => {
  it("opens a mobile deep link and returns through section history", async () => {
    const h = await renderSettings({}, {width: 390, path: "/settings#features"});
    const heading = await screen.findByRole("heading", {name: "Choose features", level: 2});
    await waitFor(() => expect(document.activeElement).toBe(heading));
    expect(screen.queryByRole("heading", {name: "Advanced", level: 2})).toBeNull();
    await h.click("Back to settings");
    expect(h.sectionLabels()).toEqual(SETTINGS_SECTIONS.map(s => s.label));
    await h.openSection("Advanced");
    expect(screen.getByText("Codes identify conditions and tests consistently. Most people can leave this unchanged.")).toBeTruthy();
    await h.back();
    expect(h.location()).toBe("/settings");
    await h.forward();
    expect(h.location()).toBe("/settings#advanced");
    expect(h.profilePatch).not.toHaveBeenCalled();
  });
  it("renders all desktop anchors and pushes selections without dropping queries", async () => {
    const h = await renderSettings({}, {path: "/settings?plan=family#profile"});
    expect(h.sectionLabels()).toEqual(SETTINGS_SECTIONS.map(s => s.label));
    for (const section of SETTINGS_SECTIONS) {
      const heading = screen.getByRole("heading", {name: section.label, level: 2});
      expect(document.getElementById(section.id)?.getAttribute("aria-labelledby")).toBe(heading.id);
    }
    await h.click("Advanced");
    expect(h.location()).toBe("/settings?plan=family#advanced");
    expect(screen.getByRole("link", {name: "Advanced"}).getAttribute("aria-current")).toBe("true");
    expect(document.activeElement).toBe(screen.getByRole("heading", {name: "Advanced", level: 2}));
    await h.back();
    expect(h.location()).toBe("/settings?plan=family#profile");
  });
  it("links the built bundle's third-party licence notices from Security", async () => {
    await renderSettings({}, {width: 390, path: "/settings#security"});
    const link = await screen.findByRole("link", {name: "Third-party licences"});
    expect(link.getAttribute("href")).toBe("/THIRD-PARTY-LICENSES.txt");
  });
  it.each([390, 1280])("links this server's privacy policy and terms at the end of Settings (%i)", async width => {
    const h = await renderSettings({}, {width, replies: {accountPolicy}});
    const legal = within(await screen.findByRole("region", {name: "Legal"}));
    expect(legal.getAllByRole("link").map(a => [a.textContent, a.getAttribute("href"), a.getAttribute("rel")])).toEqual([
      ["Privacy policy", accountPolicy.privacy_url, "noopener noreferrer"],
      ["Terms", accountPolicy.terms_url, "noopener noreferrer"],
    ]);
    if (width === 390) {
      await h.click("Profile");
      expect(screen.queryByRole("region", {name: "Legal"})).toBeNull();
    }
  });
  it.each([
    ["no terms", {terms_url: null}, ["Privacy policy"]],
    ["a blank policy", {privacy_url: ""}, ["Terms"]],
    ["an unsafe address", {privacy_url: "javascript:alert(1)"}, ["Terms"]],
  ])("hides the legal row for %s", async (_, patch, labels) => {
    await renderSettings({}, {replies: {accountPolicy: {...accountPolicy, ...patch}}});
    const legal = within(await screen.findByRole("region", {name: "Legal"}));
    expect(legal.getAllByRole("link").map(a => a.textContent)).toEqual(labels);
  });
  it("shows no legal group when the server names no document or the read fails", async () => {
    const none = await renderSettings({});
    await waitFor(() => expect(none.qc.getQueryState(["account-policy"])?.status).toBe("success"));
    expect(screen.queryByText("Legal")).toBeNull();
    none.close();
    const failed = await renderSettings({}, {replies: {accountPolicy}});
    await screen.findByText("Legal");
    vi.mocked(api.accountPolicy).mockRejectedValue(new Error("offline"));
    await act(async () => { await failed.qc.resetQueries({queryKey: ["account-policy"]}); });
    expect(failed.qc.getQueryState(["account-policy"])?.status).toBe("error");
    await waitFor(() => expect(screen.queryByText("Legal")).toBeNull());
  });
  it.each(["", "#unknown"])("opens the mobile index for an unselected section %s", async hash => {
    const h = await renderSettings({}, {width: 390, path: `/settings${hash}`});
    expect(h.sectionLabels()).toEqual(SETTINGS_SECTIONS.map(s => s.label));
    expect(screen.queryByLabelText("Display name")).toBeNull();
  });
  it.each([390, 1280])("focuses the legacy email-in card without changing its hash (%i)", async width => {
    const h = await renderSettings({}, {width, path: "/settings#email-in"});
    const card = await screen.findByRole("group", {name: "Email in"});
    await waitFor(() => expect(document.activeElement).toBe(card));
    expect(h.location()).toBe("/settings#email-in");
    expect(within(card).getByRole("checkbox", {name: /I agree to this US processing/})).toBeTruthy();
    expect((within(card).getByRole("button", {name: "Agree and turn on Email-in"}) as HTMLButtonElement).disabled).toBe(true);
    expect(vi.mocked(api.updateInboundAddress)).not.toHaveBeenCalled();
  });
  it("opens Notifications when Email in is operator-off", async () => {
    await renderSettings({}, {width: 390, path: "/settings#email-in", replies: {featureFlags: {email_in: false, public_api: false}}});
    expect(screen.getByRole("heading", {name: "Notifications & reminders", level: 2})).toBeTruthy();
    const card = await screen.findByRole("group", {name: "Email in"});
    await waitFor(() => expect(document.activeElement).toBe(card));
    expect(within(card).getByRole("link", {name: "Open Inbox"}).getAttribute("href")).toBe("/inbox");
    expect(within(card).queryByRole("button", {name: "Agree and turn on Email-in"})).toBeNull();
    expect(api.getInboundAddress).toHaveBeenCalled();
    expect(api.updateInboundAddress).not.toHaveBeenCalled();
  });
  it("retains both explicit drafts across the mobile breakpoint", async () => {
    const h = await renderSettings({});
    await h.edit("Display name", "Profile draft");
    await h.edit("Family name", "Family draft");
    await h.resize(390);
    await h.resize(1280);
    expect((screen.getByLabelText("Display name") as HTMLInputElement).value).toBe("Profile draft");
    expect((screen.getByLabelText("Family name") as HTMLInputElement).value).toBe("Family draft");
    expect(h.profilePatch).not.toHaveBeenCalled();
    expect(api.updateUnit).not.toHaveBeenCalled();
  });
  it("confirms a profile save when the server normalizes an unset country to null", async () => {
    const h = await renderSettings({country: null});
    await h.edit("Display name", "Renamed account");
    const gate = h.deferProfilePatch();
    await h.click("Save profile");
    await gate.confirm({country: null});
    await waitFor(() => expect(screen.getByRole("status", {name: "Profile save"}).textContent).toBe("Saved"));
    expect(h.profilePatch).toHaveBeenCalledWith({display_name: "Renamed account", country: null});
    // Each family's own person is renamed through the member edit (a key-holding family seals it).
    expect(api.updateMember).toHaveBeenCalledWith("fam_demo", "mem_self", {display_name: "Renamed account"});
    expect(screen.queryByText("Unsaved changes")).toBeNull();
  });
  it("confirms clearing country and removes the old saved receipt when editing again", async () => {
    const h = await renderSettings({country: "GB"}, {path: "/settings#profile"});
    fireEvent.change(screen.getByRole("combobox", {name: "Country"}), {target: {value: "Not set"}});
    fireEvent.mouseDown(screen.getByRole("option", {name: "— Not set —"}));
    const gate = h.deferProfilePatch();
    await h.click("Save profile");
    await gate.confirm({country: null});
    await waitFor(() => expect(screen.getByRole("status", {name: "Profile save"}).textContent).toBe("Saved"));
    expect(h.profilePatch).toHaveBeenCalledWith({display_name: demoMe.display_name, country: null});
    await h.edit("Display name", "Next edit");
    expect(screen.getByRole("status", {name: "Profile save"}).textContent).toBe("");
  });
  it("keeps a resized draft editable and guards same-url Back to settings", async () => {
    const h = await renderSettings({});
    await h.edit("Display name", "Resized draft");
    await h.resize(390);
    expect((screen.getByLabelText("Display name") as HTMLInputElement).value).toBe("Resized draft");
    await h.click("Back to settings");
    await h.click("Keep editing");
    expect((screen.getByLabelText("Display name") as HTMLInputElement).value).toBe("Resized draft");
    await h.click("Back to settings");
    await h.click("Discard changes");
    expect(h.sectionLabels()).toEqual(SETTINGS_SECTIONS.map(s => s.label));
    expect(h.profilePatch).not.toHaveBeenCalled();
  });
  it("retains dirty fields after unrelated remote events, failed saves and rejected route exits", async () => {
    const h = await renderSettings({display_name: "Sam Rivera"});
    await h.edit("Display name", "Sam R");
    expect(screen.getByText("Unsaved changes")).toBeTruthy();
    await h.receiveProfile({temperature_unit: "f", country: "US"});
    expect((screen.getByLabelText("Display name") as HTMLInputElement).value).toBe("Sam R");
    expect(screen.getByText("Your account changed elsewhere. Review your changes before saving.")).toBeTruthy();
    h.failNextProfilePatch();
    await h.click("Save profile");
    await screen.findByText("Couldn't save. Try again.");
    expect((screen.getByLabelText("Display name") as HTMLInputElement).value).toBe("Sam R");
    await h.navigate("/measurements");
    await h.click("Keep editing");
    expect(h.location()).toBe("/settings");
    expect(h.profilePatch).toHaveBeenCalledTimes(1);
  });
  it("blocks dirty section Back and unload, then deliberately discards", async () => {
    const h = await renderSettings({}, {width: 390});
    await h.openSection("Profile");
    await h.edit("Display name", "Draft");
    const unload = new Event("beforeunload", {cancelable: true});
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(true);
    await h.back();
    await h.click("Keep editing");
    expect(h.location()).toBe("/settings#profile");
    await h.click("Back to settings");
    await h.click("Discard changes");
    expect(h.location()).toBe("/settings");
    await h.openSection("Profile");
    expect((screen.getByLabelText("Display name") as HTMLInputElement).value).not.toBe("Draft");
    expect(h.profilePatch).not.toHaveBeenCalled();
  });
  it("saves only explicit profile fields and clears dirty only on confirmation", async () => {
    const h = await renderSettings({display_name: "Sam Rivera"});
    await h.edit("Display name", " Sam R ");
    expect(h.profilePatch).not.toHaveBeenCalled();
    const gate = h.deferProfilePatch();
    await h.click("Save profile");
    expect(screen.getByText("Unsaved changes")).toBeTruthy();
    await gate.confirm({display_name: "Sam R"});
    await waitFor(() => expect(screen.queryByText("Unsaved changes")).toBeNull());
    expect(h.profilePatch).toHaveBeenCalledWith({display_name: "Sam R", country: "GB"});
    expect(screen.getByRole("status", {name: "Profile save"}).textContent).toBe("Saved");
    await h.receiveProfile({display_name: "New confirmed name"});
    expect((screen.getByLabelText("Display name") as HTMLInputElement).value).toBe("New confirmed name");
  });
  it("requires a nonblank name of at most 200 characters", async () => {
    const h = await renderSettings({});
    for (const value of [" ", "x".repeat(201)]) {
      await h.edit("Display name", value);
      expect((screen.getByRole("button", {name: "Save profile"}) as HTMLButtonElement).disabled).toBe(true);
    }
    await h.edit("Display name", "x".repeat(200));
    expect((screen.getByRole("button", {name: "Save profile"}) as HTMLButtonElement).disabled).toBe(false);
  });
  it("retains family drafts on failure, confirms by id and resets on family switch", async () => {
    const other = {...demoUnit, id: "family-two", name: "Other family", is_personal: false};
    const h = await renderSettings({units: [demoUnit, other]});
    await h.edit("Family name", " New family ");
    vi.mocked(api.updateUnit).mockRejectedValueOnce(new Error("offline"));
    await h.click("Save family");
    await screen.findByText("Couldn't save. Try again.");
    expect((screen.getByLabelText("Family name") as HTMLInputElement).value).toBe(" New family ");
    await h.click("Save family");
    await waitFor(() => expect(screen.getByRole("status", {name: "Family save"}).textContent).toBe("Saved"));
    expect(api.updateUnit).toHaveBeenLastCalledWith(demoUnit.id, {name: "New family"});
    expect(h.auth().user?.units.find(u => u.id === demoUnit.id)?.name).toBe("New family");
    await h.switchFamily(other.id);
    expect((screen.getByLabelText("Family name") as HTMLInputElement).value).toBe("Other family");
  });
  it("retains solo access review and disables family rename for read-only members", async () => {
    await renderSettings({units: [{...demoUnit, role: "viewer"}]}, {width: 390, path: "/settings#family", replies: {unitUsage: {member_seats: 1, members_used: 1, user_seats: 1, users_used: 1}}});
    expect((screen.getByLabelText("Family name") as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByRole("link", {name: "Sharing & access"})).toBeTruthy();
    expect(screen.queryByRole("link", {name: "People with sign-in access"})).toBeNull();
    expect(api.updateUnit).not.toHaveBeenCalled();
  });
});

// The target-family policy also gates the shared feature queue.
it("does not use another family's enabled policy for the current family's chooser", async () => {
  const h = await renderSettings({hidden_features: ["journal"]}, {replies: {featureFlags: {journal: false}}});
  h.qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), "other-family"], {journal: true});
  await expect(h.auth().setFeatureVisibility!("journal", true)).rejects.toThrow();
  expect(h.profilePatch).not.toHaveBeenCalled();
});

it("retires a queued feature change when its target family changes", async () => {
  const h = await renderSettings({hidden_features: ["cycle", "journal"], units: [demoUnit, {...demoUnit, id: "family-b", is_personal: false}]});
  const gate = h.deferProfilePatch();
  const first = h.auth().setFeatureVisibility!("cycle", true).catch(() => false);
  const queued = h.auth().setFeatureVisibility!("journal", true).catch(() => false);
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
  await h.switchFamily("family-b");
  await gate.confirm({hidden_features: ["journal"]});
  await act(async () => { await first; await queued; });
  expect(h.profilePatch).toHaveBeenCalledOnce();
});

it("keeps API-key revocation reachable from Advanced when public_api is off", async () => {
  await renderSettings({}, {width: 390, path: "/settings#advanced", replies: {featureFlags: {public_api: false}}});
  expect(screen.getByRole("link", {name: "Open developer settings →"}).getAttribute("href")).toBe("/developer");
  expect(api.updateProfile).not.toHaveBeenCalled();
});

// Sign-in always runs the password-never-sent exchange (`api.opaqueLogin`), whose request has no
// owner-proof fields: the proof cannot ride it, which is an open decision (tracked as an
// issue). Pinned so that decision changes this test.
it("signs in through the password-never-sent exchange while retaining the settings-save provider", async () => {
  const h = await renderSettings({});
  const proof = {preauth_nonce: "test-nonce", attempt_grant: "test-grant"};
  vi.mocked(api.opaqueLogin).mockResolvedValueOnce({totp_required: true, challenge: "challenge"} as Awaited<ReturnType<typeof api.opaqueLogin>>);
  await expect(h.auth().login("owner@example.com", "password", proof)).resolves.toBe("challenge");
  expect(api.opaqueLogin).toHaveBeenCalledWith({email: "owner@example.com", password: "password"});
  expect(api.login).not.toHaveBeenCalled();
  expect(h.auth().saveSettingsProfile).toBeTypeOf("function");
});

it.each(["country", "membership"])("refuses a queued feature change when fresh /me changes %s policy inputs", async change => {
  const h = await renderSettings({hidden_features: ["journal"]});
  const me = h.auth().user!;
  vi.mocked(api.me).mockResolvedValueOnce(change === "country" ? {...me, country: "DE"} :
    {...me, units: me.units.map(unit => ({...unit, role: "viewer"}))});
  await expect(h.auth().setFeatureVisibility!("journal", true)).rejects.toThrow();
  expect(h.profilePatch).not.toHaveBeenCalled();
});

it("orders a new family's feature intent after an already dispatched account-wide write", async () => {
  const h = await renderSettings({hidden_features: ["cycle", "journal", "future_key"],
    units: [demoUnit, {...demoUnit, id: "family-b", is_personal: false}]});
  const gate = h.deferProfilePatch();
  const first = h.auth().setFeatureVisibility!("cycle", true).catch(() => false);
  await waitFor(() => expect(h.profilePatch).toHaveBeenCalledOnce());
  await h.switchFamily("family-b");
  await waitFor(() => expect(h.qc.getQueryState(["feature-flags", demoMe.id, sessionEpoch(), "family-b"])?.fetchStatus).toBe("idle"));
  let second!: Promise<boolean>;
  await act(async () => { second = h.auth().setFeatureVisibility!("journal", true); });
  const dispatchedWhileFirstHeld = h.profilePatch.mock.calls.length;
  await gate.confirm({hidden_features: ["journal", "future_key"]});
  await act(async () => { await first; await second; });
  expect(dispatchedWhileFirstHeld).toBe(1);
  expect(h.confirmedHidden).toEqual(["future_key"]);
  expect((await api.me()).hidden_features).toEqual(["future_key"]);
});


it.each(["invalidated", "expired"])("the retained visibility writer uses confirmed %s flags during same-scope revalidation", async state => {
  const h = await renderSettings({hidden_features: ["journal"]});
  const write = h.auth().setFeatureVisibility!;
  const key = ["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id];
  if (state === "expired") {
    const now = Date.now();
    vi.spyOn(Date, "now").mockReturnValue(now + 300001);
  } else {
    void h.qc.invalidateQueries({queryKey: key, exact: true, refetchType: "none"});
  }
  await act(async () => { await expect(write("journal", true)).resolves.toBe(true); });
  expect(h.profilePatch).toHaveBeenCalledOnce();
  expect(h.confirmedHidden).not.toContain("journal");
});

it("the retained visibility writer blocks a new write after availability fails", async () => {
  const h = await renderSettings({hidden_features: ["journal"]});
  const write = h.auth().setFeatureVisibility!;
  const key = ["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id];
  vi.mocked(api.featureFlags).mockRejectedValue(new Error("availability failed"));
  await act(async () => { await h.qc.refetchQueries({queryKey: key, exact: true}); });
  const reads = vi.mocked(api.me).mock.calls.length;
  await expect(write("journal", true)).rejects.toThrow();
  expect(h.profilePatch).not.toHaveBeenCalled();
  expect(api.me).toHaveBeenCalledTimes(reads);
});
