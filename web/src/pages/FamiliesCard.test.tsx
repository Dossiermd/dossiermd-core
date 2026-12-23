import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoUnit } from "../../.storybook/withApp";
import { api, ApiError, NetworkError } from "@/lib/api";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { LeaveFamilyResultProvider, MOVE_OUT_UNCONFIRMED } from "@/providers/LeaveFamilyResultProvider";
import { FamiliesCard } from "./SettingsPage";
import { passwordHashAccount } from "@/test/accountMode";
// These suites describe a password-hash account: the form sends its password as before.
beforeEach(() => { passwordHashAccount(); });

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, getCloseAccountPreview: vi.fn(), twofaStatus: vi.fn(), leaveFamily: vi.fn(), getErasureRequest: vi.fn() } };
});
let client: QueryClient;
function renderCard() {
  render(<QueryClientProvider client={client}><MemoryRouter>
    <AuthContext.Provider value={{ user: demoMe, refreshUser: vi.fn() } as unknown as React.ContextType<typeof AuthContext>}>
      <UnitContext.Provider value={{ units: [{ ...demoUnit, role: "viewer" }], activeUnit: { ...demoUnit, role: "viewer" }, setActiveUnitId: vi.fn() }}>
        <LeaveFamilyResultProvider><FamiliesCard /></LeaveFamilyResultProvider>
      </UnitContext.Provider>
    </AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>);
}
beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.mocked(api.getCloseAccountPreview).mockReset().mockResolvedValue({ erase: [{ family_id: "solo", name: "Personal family", members: 1, records: 0, documents: 0 }], shared: [{ family_id: demoUnit.id, name: demoUnit.name, is_last_owner: false, left_without_owner: false, candidates: [{ user_id: "u2", display_name: "Robin" }] }] });
  vi.mocked(api.twofaStatus).mockReset().mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.mocked(api.leaveFamily).mockReset().mockResolvedValue({ request_id: "r1", copy_family_id: "f2", recovery_code: "quasar nimbus falcon" });
  vi.mocked(api.getErasureRequest).mockReset().mockResolvedValue({ id: "r1", scope: "person", status: "accepted", accepted_at: "2026-10-04T12:00:00Z", completed_at: null });
});
afterEach(() => { cleanup(); client.clear(); });

describe("Settings families", () => {
  it("keeps a leave result and its phrase open when family metadata is invalidated", async () => {
    renderCard();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Leave family…" }));
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await screen.findByText("quasar");
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [] });
    await act(async () => client.invalidateQueries({ queryKey: ["close-account-preview"] }));
    expect(api.getCloseAccountPreview).toHaveBeenCalledTimes(1);
    expect(screen.getByText("quasar")).toBeTruthy();
    expect(screen.getByText("Deleting…")).toBeTruthy();
  });

  it("offers the new owner choice when the family changed while the form was open", async () => {
    renderCard();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Leave family…" }));
    vi.mocked(api.leaveFamily).mockRejectedValue(new ApiError(422, "new_owner_required"));
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ family_id: demoUnit.id, name: demoUnit.name, is_last_owner: true, left_without_owner: false, candidates: [{ user_id: "u2", display_name: "Robin" }] }] });
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByText("Robin")).toBeTruthy();
  });

  it("keeps the leave form open when the family's owners can't be read again", async () => {
    renderCard();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Leave family…" }));
    vi.mocked(api.leaveFamily).mockRejectedValue(new ApiError(422, "new_owner_required"));
    vi.mocked(api.getCloseAccountPreview).mockRejectedValue(new NetworkError());
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByText("Choose a new owner before leaving this family.")).toBeTruthy();
    await waitFor(() => expect(api.getCloseAccountPreview).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("says where to make a phrase when the answer to a leave with a copy was lost", async () => {
    renderCard();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Leave family…" }));
    vi.mocked(api.leaveFamily).mockRejectedValue(new NetworkError());
    await user.click(screen.getByRole("switch", { name: /copy/i }));
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByText(MOVE_OUT_UNCONFIRMED)).toBeTruthy();
  });

  it("lets a viewer open leave for a shared family, including a login with no claimed person", async () => {
    renderCard();
    await userEvent.click(await screen.findByRole("button", { name: "Leave family…" }));
    expect(screen.getByRole("dialog", { name: "Leave Doe family?" })).toBeTruthy();
    expect(screen.getByRole("radio", { name: "Nothing stays — remove me completely" })).toBeTruthy();
    expect(screen.queryByLabelText("New owner")).toBeNull();
  });

  it("does not offer leave for a solely-used family", async () => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [{ family_id: "solo", name: "Personal family", members: 1, records: 0, documents: 0 }], shared: [] });
    renderCard();
    expect(await screen.findByText("You have no shared families to leave.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Leave family…" })).toBeNull();
    expect(screen.getByRole("link", { name: "Your data" }).getAttribute("href")).toBe("/your-data");
  });

  it("makes a failed families read visible and retryable", async () => {
    vi.mocked(api.getCloseAccountPreview).mockRejectedValueOnce(new Error("Offline"));
    renderCard();
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.queryByText("You have no shared families to leave.")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: "Leave family…" })).toBeTruthy();
  });
});
