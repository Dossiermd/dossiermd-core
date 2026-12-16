import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { demoMe, demoUnit, demoSupplements } from "../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import type { ReminderNotification } from "@/lib/types";
import { NotificationsPage } from "./NotificationsPage";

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
    <UnitContext.Provider value={{ units: [demoUnit], activeUnit: { ...demoUnit, role }, setActiveUnitId: () => {} }}><NotificationsPage /></UnitContext.Provider>
  </AuthContext.Provider></MemoryRouter></QueryClientProvider>);
  
  const row = await screen.findByRole("button", { name: /Medication reminder/ });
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
