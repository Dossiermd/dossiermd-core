import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MonthGrid } from "@/components/MonthGrid";
import { NotificationsBell } from "@/components/NotificationsBell";
import { RecentReadingRow } from "@/components/RecentReadingRow";
import { api } from "@/lib/api";
import { summaryForScope } from "@/lib/measurementSummary";
import type { Measurement, ReminderNotification } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { scopeFor, summaryCase } from "@/test/measurementSummaryFixtures";
import { demoMe, demoUnit } from "../../.storybook/withApp";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("low vision and keyboard use", () => {
  it("renders sibling keyboard-reachable snooze menuitem (no nested button) and sr-only unread cue in NotificationsBell", async () => {
    const notice = {
      id: "n-rem-1",
      kind: "reminder",
      member_id: "mem_self",
      member_name: "Jane",
      event_type: "appointment",
      title: "Cardiology follow-up",
      read: false,
      due_on: "2026-11-15",
      scheduled_for: "2026-11-15",
      event_id: "ev-1",
    } as ReminderNotification;
    vi.spyOn(api, "listNotifications").mockResolvedValue([notice]);
    const snooze = vi.spyOn(api, "snoozeNotification").mockResolvedValue(undefined as never);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthContext.Provider
            value={{
              user: demoMe,
              loading: false,
              sessionUnverified: false,
              login: async () => null,
              completeTwofa: async () => {},
              loginWithPasskey: async () => {},
              logout: () => {},
              refreshUser: async () => {},
            }}
          >
            <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
              <NotificationsBell />
            </UnitContext.Provider>
          </AuthContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.pointerDown(screen.getByRole("button", { name: /notifications/i }), { button: 0, ctrlKey: false });
    const openItem = await screen.findByRole("menuitem", { name: /Cardiology follow-up/ });
    // No nested <button> inside the menuitem
    expect(openItem.querySelector("button")).toBeNull();
    // Unread cue announced for screen readers
    expect(within(openItem).getByText("Unread:")).toBeTruthy();

    // Snooze is a sibling 44px menuitem described by the reminder heading
    const snoozeItem = screen.getByRole("menuitem", { name: "Snooze 1 hour" });
    expect(snoozeItem.getAttribute("aria-describedby")).toBe("notif-heading-n-rem-1");
    expect(snoozeItem.className).toContain("min-h-[44px]");
    expect(snoozeItem.className).toContain("min-w-[44px]");
    fireEvent.click(snoozeItem);
    await waitFor(() => expect(snooze).toHaveBeenCalledWith(demoUnit.id, "n-rem-1", 60));
    // The menu stays open for the next reminder.
    expect(screen.getByRole("menuitem", { name: /Cardiology follow-up/ })).toBeTruthy();
  });

  it("renders a visible verbal range verdict beside the dot in RecentReadingRow (never colour-only)", () => {
    const bpSummary = summaryCase("bp_components");
    const policy = summaryForScope(bpSummary, scopeFor(bpSummary));
    const reading: Measurement = {
      id: "bp-1",
      member_id: bpSummary.member_id!,
      metric_type: "blood_pressure",
      custom_metric: null,
      measured_at: "2026-10-10T12:00:00.000Z",
      value: 152,
      value2: 96,
      unit: "mmHg",
      notes: null,
      source: "manual",
      canonical_value: 152,
      canonical_value2: 96,
      canonical_unit: "mmHg",
      canonical_status: "ready",
      canonical_version: 1,
    };

    render(
      <MemoryRouter>
        <AuthContext.Provider
          value={{
            user: demoMe,
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
            <RecentReadingRow reading={reading} policy={policy} />
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>,
    );

    // Both visible text AND title exist — never a colour-only dot
    expect(screen.getByText("Above your range")).toBeTruthy();
    expect(screen.getByTitle("Above your range")).toBeTruthy();
  });

  it("moves focus into MonthGrid month/year popover on open and restores focus to trigger on Escape", () => {
    const raf = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      cb(0);
      return 0;
    });
    render(<MonthGrid month={{ y: 2026, m: 8 }} onMonthChange={() => {}} />);
    const trigger = screen.getByRole("button", { name: /jump to a month/i });
    fireEvent.click(trigger);

    const dialog = screen.getByRole("dialog", { name: "Jump to month and year" });
    expect(dialog.contains(document.activeElement)).toBe(true);

    // Safari focuses nothing on a button click: the picker must survive that to be usable.
    fireEvent.blur(document.activeElement!, { relatedTarget: null });
    expect(screen.queryByRole("dialog", { name: "Jump to month and year" })).toBeTruthy();

    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Jump to month and year" })).toBeNull();
    expect(document.activeElement).toBe(trigger);
    raf.mockRestore();
  });
});
