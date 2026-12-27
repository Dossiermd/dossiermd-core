import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { BreakGlassPanel } from "@/components/BreakGlassPanel";
import { api, ApiError } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { createQueryClient } from "@/lib/queryClient";
import { sessionEpoch } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import type { Connection } from "@/lib/types";
import { IncomingBreakGlassCard } from "@/pages/ConnectionsPage";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));

let qc: QueryClient | null = null;
afterEach(() => { cleanup(); qc?.clear(); qc = null; vi.restoreAllMocks(); vi.mocked(toast.error).mockClear(); });

function mount(ui: ReactNode, role: "owner" | "member" | "viewer" = "owner") {
  qc = createQueryClient();
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  const unit = { ...demoUnit, role };
  const auth = { user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} };
  render(<QueryClientProvider client={qc}><AuthContext.Provider value={auth}>
    <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}><FeatureFlagProvider>{ui}</FeatureFlagProvider></UnitContext.Provider>
  </AuthContext.Provider></QueryClientProvider>);
}

const connection: Connection = {
  id: "conn-1", created_at: "2026-09-01T00:00:00Z", direction: "outgoing", other_family_id: "fam_other",
  other_family_name: "Smith family", relationship_label: null, status: "accepted",
};
const grantAboutMe: Schemas["BreakGlassGrantOut"] = {
  id: "grant-1", active: true, connection_id: "conn-1", created_at: "2026-09-01T00:00:00Z", delay_hours: 24,
  include_private: false, link_expires_days: 7, member_id: "mem_self", member_name: "Jane Doe", sections: [],
  key_epoch: 0, rekey_required: false, can_set_keys: false,
};
const panel = (members = demoMembers) => <BreakGlassPanel connection={connection} familyId="fam_demo" members={members} />;
// The dialog's Save waits for the grants list (a released link must be known to warn).
async function clickGrantAccess() {
  const button = screen.getByRole("button", { name: "Grant access" }) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  fireEvent.click(button);
}
function stubGrantee() {
  vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([]);
  vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([]);
}

// The covered login sees, and as a member removes, the grants about themself.
describe("emergency access about you", () => {
  it("lists a member's own grants with Remove but no Grant", async () => {
    stubGrantee();
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([grantAboutMe]);
    const remove = vi.spyOn(api, "deleteBreakGlassGrant").mockResolvedValue(undefined);
    mount(panel(), "member");
    expect(await screen.findByText("Emergency access about you")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Grant/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Remove emergency grant for Jane Doe" }));
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("fam_demo", "grant-1"));
  });

  it("shows a viewer their grants without Remove", async () => {
    stubGrantee();
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([grantAboutMe]);
    mount(panel(), "viewer");
    expect(await screen.findByText("Emergency access about you")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Remove emergency grant for Jane Doe" })).toBeNull();
  });

  it("lets the covered member decline a request about them, but not a viewer", async () => {
    const pending: Schemas["BreakGlassRequestOut"] = {
      id: "req-1", created_at: "2026-09-24T08:00:00Z", grant_id: "grant-1", include_private: false, member_id: "mem_self",
      member_name: "Jane Doe", requester_family_name: "Smith family", status: "pending", veto_deadline: "2099-09-25T08:00:00Z",
    };
    vi.spyOn(api, "listBreakGlassRequests").mockResolvedValue([pending]);
    mount(<IncomingBreakGlassCard familyId="fam_demo" />, "member");
    expect(await screen.findByRole("button", { name: "Decline" })).toBeTruthy();
    cleanup();
    mount(<IncomingBreakGlassCard familyId="fam_demo" />, "viewer");
    expect(await screen.findByText(/requested emergency access to/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Decline" })).toBeNull();
  });
});

describe("granting for another adult login", () => {
  const withLogin = [demoMembers[0], { ...demoMembers[1], user_id: "usr_john" }];

  it("hides Include private for someone with their own login and never sends it", async () => {
    stubGrantee();
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    const create = vi.spyOn(api, "createBreakGlassGrant").mockResolvedValue(grantAboutMe);
    mount(panel(withLogin));
    fireEvent.click(await screen.findByRole("button", { name: /Grant/ }));
    expect(screen.getByText("Include private items")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Whose profile"), { target: { value: "mem_partner" } });
    expect(screen.getByText("Only John Doe can include their private records.")).toBeTruthy();
    expect(screen.queryByText("Include private items")).toBeNull();
    await clickGrantAccess();
    await waitFor(() => expect(create).toHaveBeenCalled());
    expect(create.mock.calls[0][1]).toMatchObject({ member_id: "mem_partner", include_private: false });
  });

  it("maps the server's include_private_subject_only refusal to the same sentence", async () => {
    stubGrantee();
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "createBreakGlassGrant").mockRejectedValue(new ApiError(403, "Only the person this covers can include their private records.", { code: "include_private_subject_only", message: "x" }, true));
    mount(panel(withLogin));
    fireEvent.click(await screen.findByRole("button", { name: /Grant/ }));
    fireEvent.change(screen.getByLabelText("Whose profile"), { target: { value: "mem_partner" } });
    await clickGrantAccess();
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Only John Doe can include their private records."));
  });
});

// The server enforces the flag; a 404 "feature not available" is an answer, not a failure.
describe("emergency access turned off", () => {
  it("says it is turned off instead of a read failure", async () => {
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([{ ...grantAboutMe, member_id: "mem_grandpa", member_name: "Grandpa Smith" }]);
    vi.spyOn(api, "listBreakGlassOutgoing").mockRejectedValue(new ApiError(404, "feature not available", "feature not available", true));
    mount(panel());
    expect(await screen.findByText("Emergency access is turned off.")).toBeTruthy();
    expect(screen.queryByText(/Couldn't check emergency access just now/)).toBeNull();
  });

  it("a refused grant says it is turned off", async () => {
    stubGrantee();
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "createBreakGlassGrant").mockRejectedValue(new ApiError(404, "This action is no longer available for this family.", "feature not available", true));
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: /Grant/ }));
    await clickGrantAccess();
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Emergency access is turned off."));
  });
});

// Saving narrower terms over a grant whose link is out ends that link — ask first.
describe("editing a grant with a released link", () => {
  const released: Schemas["BreakGlassGrantOut"] = {
    ...grantAboutMe, include_private: true, live_release: { sections: ["conditions"], include_private: true },
  };

  it("asks before a narrowing save and sends nothing on Cancel", async () => {
    stubGrantee();
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([released]);
    const create = vi.spyOn(api, "createBreakGlassGrant").mockResolvedValue(grantAboutMe);
    mount(panel());
    await screen.findByText("incl. private");
    fireEvent.click(screen.getByRole("button", { name: /^Grant$/ }));
    // The dialog opens with private off, which the released link carried.
    await clickGrantAccess();
    expect(await screen.findByText("End the emergency link?")).toBeTruthy();
    expect(screen.getByText("This ends the emergency link already released to Smith family.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(create).not.toHaveBeenCalled();
    await clickGrantAccess();
    fireEvent.click(await screen.findByRole("button", { name: "Save and end the link" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(create.mock.calls[0][1]).toMatchObject({ member_id: "mem_self", include_private: false });
  });

  it("keeps Grant access off when the grants list could not be read", async () => {
    stubGrantee();
    vi.spyOn(api, "listBreakGlassGrants").mockRejectedValue(new ApiError(503, "unavailable", "unavailable", true));
    const create = vi.spyOn(api, "createBreakGlassGrant").mockResolvedValue(grantAboutMe);
    mount(panel());
    expect(await screen.findByText(/Couldn't/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /^Grant$/ }));
    const button = screen.getByRole("button", { name: "Grant access" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
    expect(create).not.toHaveBeenCalled();
  });

  it("saves straight away when no link is out", async () => {
    stubGrantee();
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([{ ...released, live_release: null }]);
    const create = vi.spyOn(api, "createBreakGlassGrant").mockResolvedValue(grantAboutMe);
    mount(panel());
    await screen.findByText("incl. private");
    fireEvent.click(screen.getByRole("button", { name: /^Grant$/ }));
    await clickGrantAccess();
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(screen.queryByText("End the emergency link?")).toBeNull();
  });
});

// One login can belong to both connected families, so the page's own family decides the side.
describe("opening the same connection from another family", () => {
  it("asks for the open family and never shows the other family's link", async () => {
    const released: Schemas["BreakGlassRequestOut"] = {
      id: "req-1", created_at: "2026-09-24T08:00:00Z", grant_id: "grant-1", include_private: false, member_id: "mem_self",
      member_name: "Jane Doe", status: "released", released_at: "2026-09-24T09:00:00Z", veto_deadline: "2026-09-24T09:00:00Z",
      url: "https://example.test/report#token=one-time",
    };
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    const available = vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([grantAboutMe]);
    const outgoing = vi.spyOn(api, "listBreakGlassOutgoing").mockImplementation(async (family) => family === "fam_demo" ? [released] : []);
    const request = vi.spyOn(api, "requestBreakGlass").mockResolvedValue({ ...released, status: "pending", url: null });
    function Switcher() {
      const [family, setFamily] = useState("fam_demo");
      return <><button type="button" onClick={() => setFamily("fam_other")}>Switch</button>
        <BreakGlassPanel connection={connection} familyId={family} members={demoMembers} /></>;
    }
    mount(<Switcher />);
    expect(await screen.findByText("Open report")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Switch" }));
    fireEvent.click(await screen.findByRole("button", { name: "Request" }));
    expect(screen.queryByText("Open report")).toBeNull();
    await waitFor(() => expect(request).toHaveBeenCalledWith("fam_other", "conn-1", { member_id: "mem_self" }));
    expect(available.mock.calls[0]).toEqual(["fam_demo", "conn-1"]);
    expect(outgoing.mock.calls[0]).toEqual(["fam_demo", "conn-1"]);
    expect(available).toHaveBeenCalledWith("fam_other", "conn-1");
  });
});
