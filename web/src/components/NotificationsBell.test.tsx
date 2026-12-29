import { describe, expect, it } from "vitest";
import type { ReminderNotification } from "@/lib/types";
import { FILE_BLOCKED_NOTIFICATION } from "@/lib/fileScan";
import { notificationMeta } from "./NotificationsBell";

function reminder(
  eventType: ReminderNotification["event_type"],
  eventId: string | null = "event-1",
): ReminderNotification {
  return {
    id: "notification-1",
    kind: "reminder",
    member_id: "person-2",
    member_name: "Alex",
    due_on: "2026-09-09",
    read: false,
    event_id: eventId,
    event_type: eventType,
    metric_type: null,
    custom_metric: null,
    title: "Reminder",
    scheduled_for: "2026-09-09",
    scheduled_time: null,
    shared: false,
    connection_id: null,
    link_id: null,
    supplement_id: null,
    questionnaire_key: null,
    record_id: null,
    ticket_id: null,
  };
}

describe("notificationMeta member-aware targets", () => {
  it.each([
    ["sleep", "/sleep/person-2?do=log-sleep"],
    ["journal", "/journal/person-2"],
    ["cycle", "/cycle/person-2"],
  ] as const)("keeps the reminder owner when opening %s", (eventType, target) => {
    expect(notificationMeta(reminder(eventType)).target).toBe(target);
  });

  it("keeps the reminder owner when no concrete calendar event exists", () => {
    expect(notificationMeta(reminder("review", null)).target).toBe(
      "/calendar?member=person-2",
    );
  });
});

describe("notificationMeta — email in", () => {
  it("deep-links a ready forwarded email to its Inbox item", () => {
    const n = { ...reminder(null, null), kind: "inbox" as const, inbound_message_id: "msg-7" };
    const meta = notificationMeta(n);
    expect(meta.heading).toBe("A forwarded email is ready to file");
    expect(meta.subtitle).toBe("Inbox");
    expect(meta.target).toBe("/inbox/msg-7");
  });

  it("deep-links a held email, falling back to the Inbox without an id", () => {
    const n = { ...reminder(null, null), kind: "inbox_held" as const, inbound_message_id: null };
    const meta = notificationMeta(n);
    expect(meta.heading).toBe("An email from an unknown sender is waiting");
    expect(meta.target).toBe("/inbox");
  });
});

describe("notificationMeta — file_blocked", () => {
  it("says the frozen copy and links the blocked document", () => {
    const n = { ...reminder(null, null), kind: "file_blocked" as const, document_id: "doc-9" };
    const meta = notificationMeta(n);
    expect(meta.subtitle).toBe(FILE_BLOCKED_NOTIFICATION);
    expect(meta.target).toBe("/documents/doc-9");
  });

  it("has no document link for a member photo", () => {
    const n = { ...reminder(null, null), kind: "file_blocked" as const, document_id: null };
    expect(notificationMeta(n).target).not.toContain("/documents/");
  });
});

// A refill alert is a standing state, not an event: a late-evening alert surfaces the next morning
// with the evening's due date, so its row never says a date.
describe("notificationMeta — supply alerts", () => {
  const supplyAlert = (kind: "supply_low" | "supply_out", patch: Partial<ReminderNotification> = {}) => ({
    ...reminder(null, null), kind, member_id: "person-2", member_name: "Alex", title: "Metformin",
    supplement_id: "supp-9", regimen_kind: "medication" as const, due_on: "2026-11-14", ...patch,
  });

  it("names the item and links to it on its page", () => {
    const meta = notificationMeta(supplyAlert("supply_low"));
    expect(meta.heading).toBe("Metformin is running low");
    expect(meta.tone).toBe("ochre");
    expect(meta.target).toBe("/medications/person-2?item=supp-9");
  });

  it("an out-of-supply alert reads as one, in the danger tone", () => {
    const meta = notificationMeta(supplyAlert("supply_out", { regimen_kind: "supplement", title: "Vitamin D" }));
    expect(meta.heading).toBe("Vitamin D has run out");
    expect(meta.tone).toBe("clay");
    expect(meta.target).toBe("/supplements/person-2?item=supp-9");
  });

  it("falls back to a neutral name and the medications page, and never dates the alert", () => {
    const meta = notificationMeta(supplyAlert("supply_low", { title: null, regimen_kind: null }));
    expect(meta.heading).toBe("A medication is running low");
    expect(meta.target).toBe("/medications/person-2?item=supp-9");
    expect(`${meta.heading} ${meta.subtitle}`).not.toMatch(/yesterday|today|2026|Nov/i);
  });
});

it.each([
  ["session_reuse", "A DossierMD session was signed out"],
  ["twofa_enable", "Two-factor authentication turned on"],
  ["twofa_disable", "Two-factor authentication turned off"],
  ["twofa_reissue", "New recovery codes created"],
] as const)("an account security notice %s opens Security with fixed copy", (kind, heading) => {
  const meta = notificationMeta({ ...reminder(null, null), kind, member_name: "Alex" });
  expect(meta.heading).toBe(heading);
  expect(meta.subtitle).not.toContain("Alex");
  expect(meta.subtitle).toMatch(/wasn't you/);
  expect(meta.target).toBe("/security");
});

// Emergency access changed by an account that was secured: the whole family is told, with fixed copy.
it("emergency access that may have been changed opens Connections", () => {
  const meta = notificationMeta({ ...reminder(null, null), kind: "emergency_changed", member_name: "Alex" });
  expect(meta.heading).toBe("Check your emergency access");
  expect(meta.subtitle).not.toContain("Alex");
  expect(meta.target).toBe("/connections");
});

it("a used share link opens the page that lists links, with fixed copy", () => {
  const meta = notificationMeta({ ...reminder(null, null), kind: "share_used", member_name: "Alex" });
  expect(meta.heading).toBe("Someone opened a link you shared");
  expect(meta.subtitle).not.toContain("Alex");
  expect(meta.target).toBe("/sharing");
});

// A widening of automatic sharing is told to every owner, with fixed copy.
it("a widened sharing policy opens the page with the automatic sharing card", () => {
  const meta = notificationMeta({ ...reminder(null, null), kind: "sharing_policy", member_name: "Alex" });
  expect(meta.heading).toBe("Automatic family sharing changed");
  expect(meta.subtitle).toBe("Someone in your family let automatic sharing reach further. Check it in Settings.");
  expect(meta.target).toBe("/sharing");
});

// One row serves every hold: its words follow `/me`'s reset_hold_kind (the Security banner's sentence).
it("words the hold row for a 72-hour recovery, not as a password reset", () => {
  const n = { ...reminder(null, null), kind: "security_reset_hold" as const };
  const recovery = notificationMeta(n, { kind: "recovery", banner: "A 72-hour account recovery was requested. On 9 Nov, …" });
  expect(recovery.heading).toBe("An account recovery is waiting");
  expect(recovery.subtitle).toBe("A 72-hour account recovery was requested. On 9 Nov, …");
  expect(recovery.target).toBe("/security");
  const ready = notificationMeta(n, { kind: "recovery_ready", banner: null });
  expect(ready.heading).toBe("An account recovery is waiting");
  const reset = notificationMeta(n, { kind: "reset", banner: "A password reset is waiting. It takes effect on 9 Nov." });
  expect(reset.heading).toBe("A password reset is waiting");
  expect(reset.subtitle).toBe("A password reset is waiting. It takes effect on 9 Nov.");
});

// A full export is told to every owner, with fixed copy.
// TWIN: Android AccountTakeoverClientTest.kt ↔ iOS AccountTakeoverClientTests.swift.
it("an ordered export opens Security with fixed copy", () => {
  const meta = notificationMeta({ ...reminder(null, null), kind: "security_export", member_name: "Alex" });
  expect(meta.heading).toBe("A copy of your family's data was requested");
  expect(meta.subtitle).toBe(
    "If you didn't expect this, change your password and review your devices in Settings → Security.",
  );
  expect(meta.subtitle).not.toContain("Alex");
  expect(meta.target).toBe("/security");
});

it("a held password reset opens Security with plain copy", () => {
  const meta = notificationMeta({ ...reminder(null, null), kind: "security_reset_hold", member_name: "Alex" });
  expect(meta.heading).toBe("A password reset is waiting");
  expect(meta.subtitle).toMatch(/wasn't you/);
  expect(meta.subtitle).not.toContain("Alex");
  expect(meta.target).toBe("/security");
});

it("an API token security alert opens the token review page with actionable copy", () => {
  const meta = notificationMeta({ ...reminder(null, null), kind: "security_api_token" });
  expect(meta.heading).toBe("API token added");
  expect(meta.subtitle).toBe("Review your API tokens in Settings → Advanced → Developer.");
  expect(meta.target).toBe("/developer");
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, vi } from "vitest";
import { api } from "@/lib/api";
import { demoMe, demoUnit, demoSupplements } from "../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { NotificationsBell } from "./NotificationsBell";

beforeEach(() => {
  vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise(() => {}));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
it.each(["owner", "viewer"] as const)("private notification inspection preserves the neutral summary and %s write gate", async role => {
  const item = { ...demoSupplements[0], id: "private-id", member_id: "person-b", name: "Authorized private item", dose: 7.5, dose_unit: "mg", exclude_from_processing: true };
  const notice = Object.freeze({ id: "n1", kind: "reminder", member_id: item.member_id, member_name: "Sam", event_type: "supplement", supplement_id: item.id, title: "Medication reminder", read: false, due_on: "2026-09-07", scheduled_for: "2026-09-07" } as ReminderNotification);
  vi.spyOn(api, "listNotifications").mockResolvedValue([notice]);
  // Same opaque id in a mismatched record must never win the explicit lookup.
  vi.spyOn(api, "listSupplements").mockResolvedValue([{ ...item, member_id: "wrong-person", name: "Wrong record sentinel" }, item]);
  const log = vi.spyOn(api, "logSupplement");
  const mark = vi.spyOn(api, "markNotificationRead");
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}><MemoryRouter><AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}>
    <UnitContext.Provider value={{ units: [demoUnit], activeUnit: { ...demoUnit, role }, setActiveUnitId: () => {} }}><NotificationsBell /></UnitContext.Provider>
  </AuthContext.Provider></MemoryRouter></QueryClientProvider>);
  fireEvent.pointerDown(screen.getByRole("button", { name: /notifications/i }), { button: 0, ctrlKey: false });
  const row = await screen.findByRole("menuitem", { name: /Medication reminder/ });
  expect(document.body.innerHTML).not.toContain(item.name);
  fireEvent.click(row);
  await screen.findByText(item.name);
  expect(screen.getByText("Kept private")).toBeTruthy();
  expect(document.body.innerHTML).not.toContain("Wrong record sentinel");
  if (role === "viewer") expect(screen.queryByRole("button", { name: "Taken as prescribed" })).toBeNull();
  else expect(screen.getByRole("button", { name: "Taken as prescribed" })).toBeTruthy();
  expect(notice.title).toBe("Medication reminder");
  expect(log).not.toHaveBeenCalled(); expect(mark).not.toHaveBeenCalled();
  await waitFor(() => expect(api.listSupplements).toHaveBeenCalled());
});

it("the bell shows a supply alert by name and opens the item", async () => {
  const notice = { id: "n2", kind: "supply_low", member_id: "mem_self", member_name: "Jane", supplement_id: "supp-9",
    regimen_kind: "medication", title: "Metformin", read: true, due_on: "2026-11-14", event_type: null } as ReminderNotification;
  vi.spyOn(api, "listNotifications").mockResolvedValue([notice]);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  let path = "";
  const Probe = () => { const l = useLocation(); path = `${l.pathname}${l.search}`; return null; };
  render(<QueryClientProvider client={qc}><MemoryRouter><AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}>
    <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}><NotificationsBell /><Probe /></UnitContext.Provider>
  </AuthContext.Provider></MemoryRouter></QueryClientProvider>);
  fireEvent.pointerDown(screen.getByRole("button", { name: /notifications/i }), { button: 0, ctrlKey: false });
  const row = await screen.findByRole("menuitem", { name: /Metformin is running low/ });
  expect(row.textContent).not.toMatch(/yesterday|Nov|2026/i);
  fireEvent.click(row);
  await waitFor(() => expect(path).toBe("/medications/mem_self?item=supp-9"));
});
