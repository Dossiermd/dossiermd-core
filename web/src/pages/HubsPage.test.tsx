import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { PersonHubsCard } from "@/components/hubs/PersonHubsCard";
import { api, ApiError } from "@/lib/api";
import { markOffline, resetOfflineState } from "@/lib/offlineState";
import type { Role } from "@/lib/types";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { HubsPage } from "./HubsPage";

vi.mock("@/lib/api", async (original) => original<typeof import("@/lib/api")>());
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-16T12:00:00Z")); });
afterEach(() => { vi.useRealTimers(); cleanup(); vi.restoreAllMocks(); resetOfflineState(); });
const readCopy = "Dashboards for your recorded conditions, with related readings, results and documents.";
const buildCopy = "Start from a condition template or build your own dashboard.";
const member = { ...demoMembers[0], display_name: "Maya Ellison" };

function mountIndex({ role = "owner", flags = { hub_builder: true }, flagRead, hidden = [], person = false, rows = [], listError = false }: {
  role?: Role | null; flags?: Record<string, boolean>; flagRead?: "pending" | "error";
  hidden?: string[]; person?: boolean; rows?: Record<string, unknown>[]; listError?: boolean;
} = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  if (flagRead) vi.spyOn(api, "featureFlags").mockImplementation(flagRead === "pending" ? () => new Promise(() => {}) : () => Promise.reject(new ApiError(503, "unavailable")));
  else qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], flags);
  qc.setQueryData(["members", "fam_demo"], [member]);
  if (listError) vi.spyOn(api, "listMemberHubs").mockRejectedValue(new ApiError(503, "unavailable"));
  else qc.setQueryData(["hubs", "fam_demo", "list", member.id], rows);
  qc.setQueryData(["hubs", "fam_demo", "templates"], [{ key: "asthma", title: "Asthma", label: "Asthma", tiles: [] }]);
  const view = (nextRole = role) => <QueryClientProvider client={qc}><MemoryRouter>
    <AuthContext.Provider value={{ user: { ...demoMe, hidden_features: hidden, is_demo: role === "viewer" }, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}>
      <UnitContext.Provider value={{ units: [], activeUnit: { ...demoUnit, role: nextRole } as typeof demoUnit, setActiveUnitId: () => {} }}><FeatureFlagProvider>
        <ActiveMemberProvider>{person ? <PersonHubsCard familyId="fam_demo" member={member} /> : <HubsPage />}</ActiveMemberProvider>
      </FeatureFlagProvider></UnitContext.Provider>
    </AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>;
  const rendered = render(view());
  return { qc, rerole: (r: Role) => rendered.rerender(view(r)) };
}

it.each(["owner", "admin", "member", "viewer"] as const)("matches %s promises and controls", async (role) => {
  mountIndex({ role });
  const editable = role !== "viewer";
  expect((await screen.findAllByText(editable ? buildCopy : readCopy)).length).toBeGreaterThan(0);
  expect(screen.queryAllByRole("button", { name: "New hub" }).length > 0).toBe(editable);
  expect(screen.getByText(editable ? "No hubs for Maya Ellison yet. Start from a condition template or build your own dashboard." : "No hubs for Maya Ellison yet.")).toBeTruthy();
});
it.each(["pending", "error"] as const)("makes no builder promise during %s flags", async (flagRead) => {
  const { qc } = mountIndex({ flagRead });
  await waitFor(() => expect(qc.getQueryState(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id])?.status).toBe(flagRead === "pending" ? "pending" : "error"));
  expect(screen.getByText(readCopy)).toBeTruthy();
  expect(screen.queryByText(/build your own dashboard/)).toBeNull();
  expect(screen.queryByRole("button", { name: "New hub" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Start from a template" })).toBeNull();
});
it.each<Record<string, boolean>>([{ hub_builder: false }, {}])("keeps disabled or absent building read-only: %j", async (flags) => {
  mountIndex({ flags });
  expect(await screen.findByText(readCopy)).toBeTruthy();
  expect(screen.getByText("No hubs for Maya Ellison yet. Add a supported ongoing condition to see its dashboard.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Add condition for Maya Ellison" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "New hub" })).toBeNull();
});
it("makes no write promise without a resolved membership", () => {
  mountIndex({ role: null });
  expect(screen.getByText(readCopy)).toBeTruthy();
  expect(screen.getByText("No hubs for Maya Ellison yet.")).toBeTruthy();
});
it("uses composed builder capability on the actual person card", () => {
  mountIndex({ person: true, hidden: ["hub_builder"] });
  expect(screen.getByText("No hubs for Maya Ellison yet. Add a supported ongoing condition to see its dashboard.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "New hub" })).toBeNull();
});
it("removes promises and controls after role downgrade", () => {
  const { rerole } = mountIndex();
  expect(screen.getAllByRole("button", { name: "New hub" }).length).toBeGreaterThan(0);
  rerole("viewer");
  expect(screen.getByText(readCopy)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "New hub" })).toBeNull();
});
it("fails closed on a failed refresh with cached true, then recovers on retry", async () => {
  const read = vi.spyOn(api, "featureFlags").mockRejectedValue(new ApiError(503, "unavailable"));
  const { qc } = mountIndex();
  await act(async () => { await qc.refetchQueries({ queryKey: ["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id] }); });
  await waitFor(() => expect(screen.getByText(readCopy)).toBeTruthy());
  expect(screen.queryByRole("button", { name: "New hub" })).toBeNull();
  read.mockResolvedValue({ hub_builder: true });
  await act(async () => { await qc.refetchQueries({ queryKey: ["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id] }); });
  await waitFor(() => expect(screen.getAllByRole("button", { name: "New hub" }).length).toBeGreaterThan(0));
});
it("keeps all-hidden hubs distinct from a successful empty list", () => {
  mountIndex({ rows: [{ id: "hidden", member_id: member.id, title: "Saved dashboard", position: 0, hidden: true, tile_count: 1 }] });
  expect(screen.getByText("All hubs for Maya Ellison are hidden.")).toBeTruthy();
  expect(screen.queryByText(/No hubs for/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Show hidden hubs/ }));
  expect(screen.getByText("Saved dashboard")).toBeTruthy();
});
it("keeps failed list reads distinct from empty and from every automatic template", async () => {
  mountIndex({ listError: true });
  expect(await screen.findByText("Couldn't load hubs")).toBeTruthy();
  expect(screen.queryByText(/No hubs for/)).toBeNull();
  expect(screen.queryByText("Asthma")).toBeNull();
  expect(screen.getByRole("button", { name: /try again/i })).toBeTruthy();
});
it("disables offline creation before a writable dialog can mount", () => {
  markOffline(); mountIndex();
  for (const b of screen.getAllByRole("button", { name: "New hub" })) expect(b.hasAttribute("disabled")).toBe(true);
  fireEvent.click(screen.getAllByRole("button", { name: "New hub" })[0]);
  expect(screen.queryByRole("dialog")).toBeNull();
});
it("preserves read navigation for a demo viewer", () => {
  mountIndex({ role: "viewer", rows: [{ id: "saved", member_id: member.id, title: "Saved dashboard", position: 0, hidden: false, tile_count: 1 }] });
  expect(screen.getByRole("link", { name: /Saved dashboard/ })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "New hub" })).toBeNull();
});

it("uses read copy on the index when building is personally hidden", () => {
  mountIndex({ hidden: ["hub_builder"] });
  expect(screen.getByText(readCopy)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "New hub" })).toBeNull();
});
