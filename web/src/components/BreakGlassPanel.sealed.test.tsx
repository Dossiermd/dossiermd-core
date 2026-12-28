/** ADR-0061 emergency copies on a device-held family: the owner prepares (and rekeys) a copy
 *  from this device, and the contact opens a released copy on theirs. The URL is built in
 *  memory from the server's page URL; nothing about the key is fetched or stored. */
import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { api, sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import {
  EMERGENCY_COPY_NOT_PREPARED,
  EMERGENCY_OPEN_FAILED,
  EMERGENCY_PREPARE_ACTION,
  EMERGENCY_REVIEW_ACTION,
  EMERGENCY_SETTINGS_MISMATCH,
  emergencyNoneContact,
  emergencyReviewRequired,
  SAFETY_CODE_OWN_HINT,
  safetyCodeContactHint,
} from "@/lib/outwardSharing";
import { createQueryClient } from "@/lib/queryClient";
import type { Schemas } from "@/lib/schema";
import type { Connection } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { toast } from "sonner";
import { UnitContext } from "@/providers/UnitProvider";

const flows = vi.hoisted(() => ({
  emergencyReleaseUrl: null as null | ((p: unknown) => Promise<string | null>),
  rekeyEmergencyGrant: null as null | ((p: unknown) => Promise<unknown>),
  prepareEmergencySnapshot: null as null | ((...a: unknown[]) => Promise<unknown>),
  checkStoredEmergencyApproval: null as null | ((p: unknown) => Promise<unknown>),
  contactSafetyCode: null as null | ((...a: unknown[]) => Promise<unknown>),
  ownSafetyCode: null as null | ((...a: unknown[]) => Promise<unknown>),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
vi.mock("@/lib/outwardFlows", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/outwardFlows")>()),
  emergencyReleaseUrl: (p: unknown) => flows.emergencyReleaseUrl!(p),
  rekeyEmergencyGrant: (p: unknown) => flows.rekeyEmergencyGrant!(p),
  prepareEmergencySnapshot: (...a: unknown[]) => flows.prepareEmergencySnapshot!(...a),
  checkStoredEmergencyApproval: (p: unknown) => flows.checkStoredEmergencyApproval!(p),
  contactSafetyCode: (...a: unknown[]) => flows.contactSafetyCode!(...a),
  ownSafetyCode: (...a: unknown[]) => flows.ownSafetyCode!(...a),
}));

import { EmergencySettingsMismatch } from "@/lib/outwardFlows";
import { BREAK_GLASS_NEW_LINK, BreakGlassPanel } from "./BreakGlassPanel";

let qc: QueryClient | null = null;
afterEach(() => {
  cleanup();
  qc?.clear();
  qc = null;
  vi.restoreAllMocks();
});
const OWN_CODE = "11111 22222 33333 44444 55555 66666";
const CONTACT_CODE = "98765 43210 98765 43210 98765 43210";
beforeEach(() => {
  flows.emergencyReleaseUrl = null;
  flows.rekeyEmergencyGrant = null;
  flows.prepareEmergencySnapshot = null;
  flows.checkStoredEmergencyApproval = async () => ({ ok: true });
  flows.contactSafetyCode = async () => ({ code: CONTACT_CODE, keySha256: "ab".repeat(32) });
  flows.ownSafetyCode = async () => OWN_CODE;
});

function mount(ui: ReactNode) {
  qc = createQueryClient();
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  const unit = { ...demoUnit, role: "owner" as const };
  const auth = { user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} };
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={auth}>
        <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}>
          <FeatureFlagProvider>{ui}</FeatureFlagProvider>
        </UnitContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
}

const connection: Connection = {
  id: "conn-1", created_at: "2026-09-01T00:00:00Z", direction: "outgoing", other_family_id: "fam_other",
  other_family_name: "Smith family", relationship_label: null, status: "accepted",
};
const grant = {
  id: "grant-1", active: true, connection_id: "conn-1", created_at: "2026-09-01T00:00:00Z", delay_hours: 24,
  include_private: false, link_expires_days: 7, member_id: "mem_grandpa", member_name: "Grandpa Smith", sections: [],
  key_epoch: 1, rekey_required: false, can_set_keys: true,
} as Schemas["BreakGlassGrantOut"];
const emergency = {
  owner_family_id: "fam_other", epoch: 1, wrapped_share_a: "a", wrapped_share_b_release: "b",
  snapshot: { url: "https://app.example/report#token=t", as_of: "2026-12-05T09:00:00Z" },
} as unknown as Schemas["EmergencyReleaseOut"];
const released = {
  id: "req-1", created_at: "2026-12-04T08:00:00Z", grant_id: "grant-1", include_private: false, member_id: "mem_grandpa",
  member_name: "Grandpa Smith", requester_family_name: "Doe family", status: "released", veto_deadline: "2026-12-05T08:00:00Z",
  released_at: "2026-12-05T08:00:00Z", url: null, emergency,
} as unknown as Schemas["BreakGlassRequestOut"];
const panel = () => <BreakGlassPanel connection={connection} familyId="fam_demo" members={demoMembers} />;

function stubContact() {
  vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
  vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([grant]);
  vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([released]);
}

describe("the contact opens a released sealed copy", () => {
  it("links the URL built on this device, for the owner family on this connection", async () => {
    stubContact();
    const open = vi.fn(async () => "https://app.example/report#token=t&k=KEY");
    flows.emergencyReleaseUrl = open;
    mount(panel());
    const link = await screen.findByRole("link", { name: "Open report" });
    expect(link.getAttribute("href")).toBe("https://app.example/report#token=t&k=KEY");
    expect(open).toHaveBeenCalledWith({
      contactFamilyId: "fam_demo",
      ownerFamilyId: "fam_other",
      grantId: "grant-1",
      release: emergency,
    });
  });

  it("links the URL built on this device", async () => {
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([grant]);
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([released]);
    flows.emergencyReleaseUrl = async () => "https://app.example/report#token=t&k=KEY";
    mount(panel());
    const link = await screen.findByRole("link", { name: "Open report" });
    expect(link.getAttribute("href")).toBe("https://app.example/report#token=t&k=KEY");
  });

  it("keeps the link when the list is read again without the release", async () => {
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([grant]);
    // The server hands the release over once: every later read says `emergency: null`.
    const list = vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValueOnce([released]).mockResolvedValue([{ ...released, emergency: null }]);
    flows.emergencyReleaseUrl = async () => "https://app.example/report#token=t&k=KEY";
    mount(panel());
    await screen.findByRole("link", { name: "Open report" });
    await act(async () => {
      await qc!.refetchQueries({ queryKey: ["break-glass-outgoing"] });
      await new Promise((done) => setTimeout(done, 0)); // the row renders a tick after the read
    });
    expect(list).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("link", { name: "Open report" }).getAttribute("href")).toBe("https://app.example/report#token=t&k=KEY");
  });

  it("offers no link at all when the device builds none", async () => {
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([grant]);
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([released]);
    flows.emergencyReleaseUrl = async () => null;
    mount(panel());
    expect(await screen.findByText(emergencyNoneContact("Smith family"))).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Open report" })).toBeNull();
  });

  it("says no copy was prepared when the owner's device never keyed one", async () => {
    stubContact();
    flows.emergencyReleaseUrl = async () => null;
    mount(panel());
    expect(await screen.findByText(emergencyNoneContact("Smith family"))).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Open report" })).toBeNull();
  });

  it("still offers an earlier copy when the newer release has none", async () => {
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([]);
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([grant]);
    const empty = { ...released, id: "req-2", emergency: { ...emergency, snapshot: null } };
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([empty, released]);
    flows.emergencyReleaseUrl = async (p) =>
      (p as { release: typeof emergency }).release.snapshot ? "https://app.example/report#token=t&k=KEY" : null;
    mount(panel());
    expect(await screen.findByText(emergencyNoneContact("Smith family"))).toBeTruthy();
    expect((await screen.findByRole("link", { name: "Open report" })).getAttribute("href")).toBe("https://app.example/report#token=t&k=KEY");
  });

  it("says this device couldn't open it, and offers no link", async () => {
    stubContact();
    flows.emergencyReleaseUrl = async () => {
      throw new Error("unwrap failed");
    };
    mount(panel());
    expect((await screen.findByRole("alert")).textContent).toBe(EMERGENCY_OPEN_FAILED);
    expect(screen.queryByRole("link", { name: "Open report" })).toBeNull();
  });

  it.each([
    ["the new copy's link replaces the old one", "https://app.example/report#token=new&k=KEY"],
    ["the old link goes when this device can't open the new copy", null],
  ])("after a replacement %s", async (_, rebuilt) => {
    stubContact();
    flows.emergencyReleaseUrl = async () => "https://app.example/report#token=t&k=KEY";
    const reissue = vi.spyOn(api, "reissueBreakGlass").mockResolvedValue(released);
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: BREAK_GLASS_NEW_LINK }));
    flows.emergencyReleaseUrl = async () => {
      if (!rebuilt) throw new Error("unwrap failed");
      return rebuilt;
    };
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: BREAK_GLASS_NEW_LINK }));
    await waitFor(() => expect(reissue).toHaveBeenCalled());
    if (rebuilt) {
      await waitFor(() => expect(screen.getByRole("link", { name: "Open report" }).getAttribute("href")).toBe(rebuilt));
    } else {
      expect((await screen.findByRole("alert")).textContent).toBe(EMERGENCY_OPEN_FAILED);
      expect(screen.queryByRole("link", { name: "Open report" })).toBeNull();
      expect(screen.getByRole("button", { name: BREAK_GLASS_NEW_LINK })).toBeTruthy();
    }
  });
});

describe("the owner prepares the emergency copy", () => {
  function stubOwner(g: Schemas["BreakGlassGrantOut"]) {
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([]);
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([]);
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([g]);
  }

  it("rekeys a grant that needs it before preparing, as the signed-in owner", async () => {
    const needsKeys = { ...grant, member_id: demoMembers[0].id, rekey_required: true, sealed_approval: "approval" } as Schemas["BreakGlassGrantOut"];
    stubOwner(needsKeys);
    const rekeyed = { ...needsKeys, key_epoch: 2, rekey_required: false };
    const rekey = vi.fn(async () => rekeyed);
    const prepare = vi.fn(async () => ({}));
    flows.rekeyEmergencyGrant = rekey;
    flows.prepareEmergencySnapshot = prepare;
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: EMERGENCY_PREPARE_ACTION }));
    await waitFor(() => expect(prepare).toHaveBeenCalledWith("fam_demo", "grant-1", "Grandpa Smith", demoMe.id));
    expect(rekey).toHaveBeenCalledWith({
      familyId: "fam_demo",
      grant: needsKeys,
      owner: { id: demoMe.id, email: demoMe.email },
      mode: { kind: "automatic", connectionFamilyId: "fam_other" },
    });
    expect(rekey.mock.invocationCallOrder[0]).toBeLessThan(prepare.mock.invocationCallOrder[0]);
  });

  it("shows the failure and makes no snapshot when the rekey fails", async () => {
    const needsKeys = { ...grant, member_id: demoMembers[0].id, rekey_required: true, sealed_approval: "approval" } as Schemas["BreakGlassGrantOut"];
    stubOwner(needsKeys);
    flows.rekeyEmergencyGrant = async () => {
      throw new Error(EMERGENCY_OPEN_FAILED);
    };
    const prepare = vi.fn(async () => ({}));
    flows.prepareEmergencySnapshot = prepare;
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: EMERGENCY_PREPARE_ACTION }));
    expect((await screen.findByRole("alert")).textContent).toBe(EMERGENCY_OPEN_FAILED);
    expect(prepare).not.toHaveBeenCalled();
  });

  it("offers nothing to prepare once a current copy exists", async () => {
    stubOwner({ ...grant, member_id: demoMembers[0].id, snapshot_as_of: "2026-12-05T09:00:00Z" } as Schemas["BreakGlassGrantOut"]);
    mount(panel());
    expect(await screen.findByText(/Grandpa Smith/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: EMERGENCY_PREPARE_ACTION })).toBeNull();
  });

  it("keys and prepares a new grant right after it is created", async () => {
    stubOwner(grant);
    vi.mocked(api.listBreakGlassGrants).mockResolvedValue([]);
    const created = { ...grant, id: "grant-new", member_id: demoMembers[0].id, key_epoch: 0 } as Schemas["BreakGlassGrantOut"];
    vi.spyOn(api, "createBreakGlassGrant").mockResolvedValue(created);
    const rekey = vi.fn(async () => ({ ...created, key_epoch: 1 }));
    const prepare = vi.fn(async () => ({}));
    flows.rekeyEmergencyGrant = rekey;
    flows.prepareEmergencySnapshot = prepare;
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: /Grant/ }));
    // The contact's code is shown before anything can be saved, and the save is bound to it.
    expect((await screen.findByTestId("safety-code-form")).textContent).toContain(CONTACT_CODE);
    expect(screen.getByText(safetyCodeContactHint("Smith family"))).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Grant access" }));
    await waitFor(() => expect(prepare).toHaveBeenCalledWith("fam_demo", "grant-new", "Grandpa Smith", demoMe.id));
    expect(rekey).toHaveBeenCalledTimes(1);
    expect((rekey.mock.calls as unknown as [unknown][])[0][0]).toMatchObject({
      grant: created,
      mode: {
        kind: "save",
        connectionFamilyId: "fam_other",
        shownContactKeySha256: "ab".repeat(32),
        submitted: { member_id: demoMembers[0].id, connection_id: "conn-1", delay_hours: 24, include_private: false },
      },
    });
  });

  it("makes no keys when the saved grant is not this login's to key", async () => {
    stubOwner(grant);
    vi.mocked(api.listBreakGlassGrants).mockResolvedValue([]);
    const created = { ...grant, id: "grant-new", member_id: demoMembers[0].id, key_epoch: 0, can_set_keys: false } as Schemas["BreakGlassGrantOut"];
    const create = vi.spyOn(api, "createBreakGlassGrant").mockResolvedValue(created);
    const rekey = vi.fn(async () => created);
    const prepare = vi.fn(async () => ({}));
    flows.rekeyEmergencyGrant = rekey;
    flows.prepareEmergencySnapshot = prepare;
    const keyRead = vi.spyOn(api, "getEmergencyContactKey");
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: /Grant/ }));
    await screen.findByTestId("safety-code-form");
    fireEvent.click(screen.getByRole("button", { name: "Grant access" }));
    await waitFor(() => expect(create).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(rekey).not.toHaveBeenCalled();
    expect(prepare).not.toHaveBeenCalled();
    expect(keyRead).not.toHaveBeenCalled();
  });

  it("a new grant whose copy can't be made here says it was saved but not prepared", async () => {
    vi.mocked(toast.success).mockClear();
    vi.mocked(toast.warning).mockClear();
    stubOwner(grant);
    vi.mocked(api.listBreakGlassGrants).mockResolvedValue([]);
    const created = { ...grant, id: "grant-new", member_id: demoMembers[0].id, key_epoch: 0 } as Schemas["BreakGlassGrantOut"];
    vi.spyOn(api, "createBreakGlassGrant").mockResolvedValue(created);
    flows.rekeyEmergencyGrant = async () => {
      throw new Error("network down");
    };
    const prepare = vi.fn(async () => ({}));
    flows.prepareEmergencySnapshot = prepare;
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: /Grant/ }));
    await screen.findByTestId("safety-code-form");
    fireEvent.click(screen.getByRole("button", { name: "Grant access" }));
    await waitFor(() => expect(toast.warning).toHaveBeenCalledWith(EMERGENCY_COPY_NOT_PREPARED));
    expect(toast.success).not.toHaveBeenCalled();
    expect(prepare).not.toHaveBeenCalled();
  });

  it("never adopts a grant the server made for another person: the retry keys nothing", async () => {
    stubOwner(grant);
    vi.mocked(api.listBreakGlassGrants).mockResolvedValue([]);
    const picked = demoMembers.find((m) => m.is_self)!.id;
    const someoneElse = demoMembers.find((m) => m.id !== picked)!.id;
    // Asked for the person picked; the server answers with a grant for someone else.
    const created = { ...grant, id: "grant-new", member_id: someoneElse, key_epoch: 0, can_set_keys: true } as Schemas["BreakGlassGrantOut"];
    const create = vi.spyOn(api, "createBreakGlassGrant").mockResolvedValue(created);
    const rekey = vi.fn(async () => {
      throw new EmergencySettingsMismatch("member");
    });
    flows.rekeyEmergencyGrant = rekey;
    const prepare = vi.fn(async () => ({}));
    flows.prepareEmergencySnapshot = prepare;
    const update = vi.spyOn(api, "updateBreakGlassGrant");
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: /Grant/ }));
    await screen.findByTestId("safety-code-form");
    fireEvent.click(screen.getByRole("button", { name: "Grant access" }));
    expect((await screen.findByRole("alert")).textContent).toBe(EMERGENCY_SETTINGS_MISMATCH);
    expect(create.mock.calls[0][1]).toMatchObject({ member_id: picked });
    // The form still shows the person picked; Save stops again without keying the other one.
    expect((screen.getByLabelText("Whose profile") as HTMLSelectElement).value).toBe(picked);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(screen.getByRole("alert").textContent).toBe(EMERGENCY_SETTINGS_MISMATCH);
    expect(rekey).toHaveBeenCalledTimes(1);
    expect(update).not.toHaveBeenCalled();
    expect(prepare).not.toHaveBeenCalled();
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("a save whose settings come back changed says so in the form and prepares nothing", async () => {
    stubOwner(grant);
    vi.mocked(api.listBreakGlassGrants).mockResolvedValue([]);
    const created = { ...grant, id: "grant-new", member_id: demoMembers[0].id, key_epoch: 0, can_set_keys: true } as Schemas["BreakGlassGrantOut"];
    const create = vi.spyOn(api, "createBreakGlassGrant").mockResolvedValue(created);
    flows.rekeyEmergencyGrant = async () => {
      throw new EmergencySettingsMismatch("delay");
    };
    const prepare = vi.fn(async () => ({}));
    flows.prepareEmergencySnapshot = prepare;
    const update = vi.spyOn(api, "updateBreakGlassGrant");
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: /Grant/ }));
    await screen.findByTestId("safety-code-form");
    fireEvent.click(screen.getByRole("button", { name: "Grant access" }));
    expect((await screen.findByRole("alert")).textContent).toBe(EMERGENCY_SETTINGS_MISMATCH);
    expect(prepare).not.toHaveBeenCalled();
    // Still open, now on the grant it made: trying again never creates a second one.
    expect(screen.getByRole("heading", { name: "Review emergency access" })).toBeTruthy();
    expect(create).toHaveBeenCalledTimes(1);
    expect(update).not.toHaveBeenCalled();
  });
});

describe("safety codes", () => {
  function stubOwner(g: Schemas["BreakGlassGrantOut"] | null) {
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([]);
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([]);
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue(g ? [g] : []);
  }

  it("shows this family's own code beside its emergency settings, and the contact's on each grant", async () => {
    stubOwner({ ...grant, snapshot_as_of: "2026-12-05T09:00:00Z" } as Schemas["BreakGlassGrantOut"]);
    mount(panel());
    const own = await screen.findByTestId("safety-code-own");
    expect(own.textContent).toContain(OWN_CODE);
    expect(own.textContent).toContain(SAFETY_CODE_OWN_HINT);
    expect((await screen.findByTestId("safety-code-contact")).textContent).toContain(CONTACT_CODE);
  });
});

describe("a grant that needs review", () => {
  function stubOwner(g: Schemas["BreakGlassGrantOut"]) {
    vi.spyOn(api, "listAvailableBreakGlass").mockResolvedValue([]);
    vi.spyOn(api, "listBreakGlassOutgoing").mockResolvedValue([]);
    vi.spyOn(api, "listBreakGlassGrants").mockResolvedValue([g]);
  }
  const needsKeys = { ...grant, rekey_required: true } as Schemas["BreakGlassGrantOut"];

  it("keeps Review off until the people list has loaded, when its form can open", async () => {
    stubOwner({ ...needsKeys, sealed_approval: null });
    mount(<BreakGlassPanel connection={connection} familyId="fam_demo" members={undefined} />);
    const review = await screen.findByRole("button", { name: `${EMERGENCY_REVIEW_ACTION} emergency access for Grandpa Smith` });
    expect((review as HTMLButtonElement).disabled).toBe(true);
  });

  it("with no approval reads the review line, and Review opens the edit form with the contact's code", async () => {
    stubOwner({ ...needsKeys, sealed_approval: null });
    const rekey = vi.fn();
    flows.rekeyEmergencyGrant = rekey;
    mount(panel());
    expect(await screen.findByText(emergencyReviewRequired("Grandpa Smith"))).toBeTruthy();
    expect(screen.queryByRole("button", { name: EMERGENCY_PREPARE_ACTION })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: `${EMERGENCY_REVIEW_ACTION} emergency access for Grandpa Smith` }));
    expect(await screen.findByRole("heading", { name: "Review emergency access" })).toBeTruthy();
    expect((await screen.findByTestId("safety-code-form")).textContent).toContain(CONTACT_CODE);
    expect((screen.getByLabelText("Veto window (hours)") as HTMLInputElement).value).toBe("24");
    expect(rekey).not.toHaveBeenCalled();
  });

  it("whose stored approval fails the check reads the review line", async () => {
    stubOwner({ ...needsKeys, sealed_approval: "approval" });
    flows.checkStoredEmergencyApproval = async () => ({ ok: false, mismatch: "contact_key" });
    mount(panel());
    expect(await screen.findByText(emergencyReviewRequired("Grandpa Smith"))).toBeTruthy();
    expect(screen.getByRole("button", { name: `${EMERGENCY_REVIEW_ACTION} emergency access for Grandpa Smith` })).toBeTruthy();
    expect(screen.queryByRole("button", { name: EMERGENCY_PREPARE_ACTION })).toBeNull();
  });

  it("offers no Review or Prepare to a login that is not the grant's creator", async () => {
    stubOwner({ ...needsKeys, sealed_approval: null, can_set_keys: false });
    mount(panel());
    expect(await screen.findByText(emergencyReviewRequired("Grandpa Smith"))).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Review/ })).toBeNull();
    expect(screen.queryByRole("button", { name: EMERGENCY_PREPARE_ACTION })).toBeNull();
  });

  it("saving the review sends settings, keys and approval together, bound to the code shown", async () => {
    stubOwner({ ...needsKeys, sealed_approval: null });
    const saved = { ...needsKeys, rekey_required: false, key_epoch: 2 };
    const rekey = vi.fn(async (p: unknown) => {
      const send = (p as { mode: { update: { send: (b: unknown) => Promise<unknown> } } }).mode.update.send;
      return send({ emergency_keys: { epoch: 2 } });
    });
    const update = vi.spyOn(api, "updateBreakGlassGrant").mockResolvedValue(saved as Schemas["BreakGlassGrantOut"]);
    const prepare = vi.fn(async () => ({}));
    flows.rekeyEmergencyGrant = rekey;
    flows.prepareEmergencySnapshot = prepare;
    mount(panel());
    fireEvent.click(await screen.findByRole("button", { name: `${EMERGENCY_REVIEW_ACTION} emergency access for Grandpa Smith` }));
    await screen.findByTestId("safety-code-form");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(prepare).toHaveBeenCalledWith("fam_demo", "grant-1", "Grandpa Smith", demoMe.id));
    expect(rekey.mock.calls[0][0]).toMatchObject({
      grant: { id: "grant-1" },
      mode: { kind: "save", shownContactKeySha256: "ab".repeat(32), update: { body: { delay_hours: 24, include_private: false } } },
    });
    expect(update).toHaveBeenCalledWith("fam_demo", "grant-1", { emergency_keys: { epoch: 2 } }, expect.anything());
  });
});
