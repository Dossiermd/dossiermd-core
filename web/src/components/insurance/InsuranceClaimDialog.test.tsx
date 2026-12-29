import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import axe from "axe-core";
import type React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Claim, Policy } from "@/lib/insurance";
import { InsuranceClaimDialog } from "./InsuranceClaimDialog";

// The Insurance page's claim editor, moved out of pages/InsurancePage.tsx so the Inbox can open
// it in draft mode.
// These tests read the body the dialog sends — to the API on the page, to the host in draft mode.

const state = vi.hoisted(() => ({
  createInsuranceClaim: vi.fn(),
  updateInsuranceClaim: vi.fn(),
  listMembers: vi.fn(),
}));

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: state,
  sessionEpoch: () => 0,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));

const policy: Policy = {
  id: "policy-1",
  insurer: "Aegis Health",
  member_id: null,
  renewal_date: null,
  created_at: "2026-01-01T00:00:00Z",
};

const claim: Claim = {
  id: "claim-1",
  member_id: "person-1",
  policy_id: "policy-1",
  service_date: "2026-09-01",
  status: "approved",
  provider: "City Hospital",
  claim_number: "A-1",
  billed_amount: 240,
  allowed_amount: 200,
  insurer_paid: 160,
  patient_owes: 40,
  currency: "USD",
  notes: "Physio",
  description: null,
  document_id: "doc-1",
  created_at: "2026-09-02T00:00:00Z",
};

// A blank new claim as the dialog builds it: nothing typed is null, the status defaults.
const blankCreate = {
  policy_id: null,
  service_date: null,
  status: "submitted",
  provider: null,
  claim_number: null,
  billed_amount: null,
  allowed_amount: null,
  insurer_paid: null,
  patient_owes: null,
  currency: null,
  notes: null,
};

function renderDialog(props: Partial<React.ComponentProps<typeof InsuranceClaimDialog>>) {
  const queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  const dialog = (next: typeof props) => (
    <QueryClientProvider client={queryClient}>
      <InsuranceClaimDialog familyId="family-1" policies={[policy]} {...next} />
    </QueryClientProvider>
  );
  const view = render(dialog(props));
  return { ...view, rerenderDialog: (next: typeof props) => view.rerender(dialog(next)) };
}

const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement;
const type = (label: string, value: string) => fireEvent.change(field(label), { target: { value } });
const submit = (name: string) =>
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name }));

beforeEach(() => {
  toast.success.mockReset();
  toast.error.mockReset();
  state.createInsuranceClaim.mockReset().mockResolvedValue({});
  state.updateInsuranceClaim.mockReset().mockResolvedValue({});
  state.listMembers.mockReset().mockResolvedValue([
    { id: "person-1", display_name: "Robin", is_self: true },
  ]);
});

describe("InsuranceClaimDialog on the Insurance page", () => {
  // The Insurance page can open the editor before a policy added elsewhere is in its list.
  it("brings an untouched policy back when the list grows to hold it, never over a changed one", async () => {
    const late = { ...policy, id: "policy-late", insurer: "Late Mutual" };
    const props = { existing: { ...claim, policy_id: "policy-late" }, open: true, onOpenChange: () => {} };
    const { rerenderDialog } = renderDialog({ ...props, policies: [policy] });
    expect(field("Policy").value).toBe("");
    rerenderDialog({ ...props, policies: [policy, late] });
    expect(field("Policy").value).toBe("policy-late");
    type("Policy", "policy-1");
    rerenderDialog({ ...props, policies: [policy, { ...late }] });
    expect(field("Policy").value).toBe("policy-1");
    type("Policy", "policy-late");
    submit("Save changes");
    await waitFor(() => expect(state.updateInsuranceClaim).toHaveBeenCalledTimes(1));
    expect(state.updateInsuranceClaim.mock.calls[0][2]).toMatchObject({ policy_id: "policy-late" });
  });

  it("adds a claim for the person it covers through the API", async () => {
    renderDialog({});
    fireEvent.click(screen.getByRole("button", { name: "Add claim" }));
    expect(screen.getByRole("heading", { name: "Add a claim" })).toBeTruthy();
    await screen.findByRole("option", { name: "Robin" });
    fireEvent.change(screen.getByLabelText("Covers"), { target: { value: "person-1" } });
    type("Provider", "City Hospital");
    type("Billed", "240");
    submit("Add claim");

    await waitFor(() => expect(state.createInsuranceClaim).toHaveBeenCalledTimes(1));
    expect(state.createInsuranceClaim).toHaveBeenCalledWith("family-1", {
      ...blankCreate,
      member_id: "person-1",
      provider: "City Hospital",
      billed_amount: 240,
    }, expect.objectContaining({ idempotencyKey: expect.any(String) }));
  });

  it("saves an edit through the API, sending a cleared field as an empty string", async () => {
    renderDialog({ existing: claim, open: true, onOpenChange: () => {} });
    expect(screen.getByRole("heading", { name: "Edit claim" })).toBeTruthy();
    type("Notes", "");
    submit("Save changes");

    await waitFor(() => expect(state.updateInsuranceClaim).toHaveBeenCalledTimes(1));
    expect(state.updateInsuranceClaim).toHaveBeenCalledWith("family-1", "claim-1", {
      member_id: "person-1",
      policy_id: "policy-1",
      service_date: "2026-09-01",
      status: "approved",
      provider: "City Hospital",
      claim_number: "A-1",
      billed_amount: 240,
      allowed_amount: 200,
      insurer_paid: 160,
      patient_owes: 40,
      currency: "USD",
      notes: "",
    });
  });
});

describe("InsuranceClaimDialog draft / collect mode (email in)", () => {
  it("collects a new claim with no person field and no API call", () => {
    const onSubmitDraft = vi.fn();
    const onOpenChange = vi.fn();
    renderDialog({ hideTrigger: true, open: true, onOpenChange, onSubmitDraft });

    // Title and confirm label stay the page's; only the person picker is gone.
    expect(screen.getByRole("heading", { name: "Add a claim" })).toBeTruthy();
    expect(screen.queryByLabelText("Covers")).toBeNull();
    type("Provider", "City Hospital");
    type("Billed", "240");
    submit("Add claim");

    expect(onSubmitDraft).toHaveBeenCalledTimes(1);
    expect(onSubmitDraft).toHaveBeenCalledWith({
      ...blankCreate,
      provider: "City Hospital",
      billed_amount: 240,
    });
    // The host owns the person: no member_id at all, not even null.
    expect(onSubmitDraft.mock.calls[0][0]).not.toHaveProperty("member_id");
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(state.createInsuranceClaim).not.toHaveBeenCalled();
    expect(state.listMembers).not.toHaveBeenCalled();
  });

  it("collects the update for an existing claim with no API call, then closes without a toast", () => {
    const onSubmitDraft = vi.fn();
    const onOpenChange = vi.fn();
    renderDialog({ existing: claim, open: true, onOpenChange, onSubmitDraft });

    expect(screen.getByRole("heading", { name: "Edit claim" })).toBeTruthy();
    expect(screen.queryByLabelText("Covers")).toBeNull();
    expect(field("Provider").value).toBe("City Hospital");
    type("You owe", "35");
    type("Notes", "");
    submit("Save changes");

    expect(onSubmitDraft).toHaveBeenCalledWith({
      policy_id: "policy-1",
      service_date: "2026-09-01",
      status: "approved",
      provider: "City Hospital",
      claim_number: "A-1",
      billed_amount: 240,
      allowed_amount: 200,
      insurer_paid: 160,
      patient_owes: 35,
      currency: "USD",
      notes: "",
    });
    expect(onSubmitDraft.mock.calls[0][0]).not.toHaveProperty("member_id");
    expect(state.updateInsuranceClaim).not.toHaveBeenCalled();
    expect(state.createInsuranceClaim).not.toHaveBeenCalled();
    // The editor hands the change over and closes; nothing was saved, so nothing says "updated".
    expect(onOpenChange).toHaveBeenCalledTimes(1);
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  // The Inbox sends only what changed (`changedFields`), so the editor's update is exactly the fields it
  // manages — never `description`, `member_id` or `document_id`, which would clear data — and a
  // cleared one is an explicit blank, so the change reaches the wire.
  it("hands back exactly the fields it manages, each cleared one as an explicit blank", () => {
    const onSubmitDraft = vi.fn();
    renderDialog({ existing: { ...claim, description: "Kept" }, open: true, onOpenChange: () => {}, onSubmitDraft });
    for (const label of ["Provider", "Claim #", "Currency", "Notes", "Billed", "Allowed", "Insurer paid", "You owe", "Service date"]) {
      type(label, "");
    }
    fireEvent.change(screen.getByLabelText("Policy"), { target: { value: "" } });
    submit("Save changes");
    expect(onSubmitDraft.mock.calls[0][0]).toStrictEqual({
      policy_id: null,
      service_date: null,
      status: "approved",
      provider: "",
      claim_number: "",
      billed_amount: null,
      allowed_amount: null,
      insurer_paid: null,
      patient_owes: null,
      currency: "",
      notes: "",
    });
  });

  // What the Policy select shows is what is sent: a policy its list doesn't know (deleted since)
  // opens as none, so a save can't resend a dead id the person can't see.
  it("opens on no policy when its list doesn't know the claim's", async () => {
    const onSubmitDraft = vi.fn();
    const gone = { ...claim, policy_id: "policy-gone" };
    const view = renderDialog({ existing: gone, open: true, onOpenChange: () => {}, onSubmitDraft });
    expect((screen.getByLabelText("Policy") as HTMLSelectElement).value).toBe("");
    submit("Save changes");
    expect(onSubmitDraft.mock.calls[0][0]).toMatchObject({ policy_id: null });
    view.unmount();

    // The page's own edit, and a draft, alike.
    renderDialog({ existing: gone, open: true, onOpenChange: () => {} });
    submit("Save changes");
    await waitFor(() => expect(state.updateInsuranceClaim).toHaveBeenCalledTimes(1));
    expect(state.updateInsuranceClaim.mock.calls[0][2]).toMatchObject({ policy_id: null });
    cleanup();
    renderDialog({ hideTrigger: true, open: true, onOpenChange: () => {}, onSubmitDraft, draft: { policy_id: "policy-gone" } });
    expect((screen.getByLabelText("Policy") as HTMLSelectElement).value).toBe("");
  });

  it("seeds from the draft when opened, and never over an edit in progress", () => {
    const onSubmitDraft = vi.fn();
    const draft = { provider: "City Hospital", status: "in_review", billed_amount: 240 };
    const props = { hideTrigger: true, onOpenChange: () => {}, onSubmitDraft };
    const view = renderDialog({ ...props, draft, open: false });

    view.rerenderDialog({ ...props, draft, open: true });
    expect(field("Provider").value).toBe("City Hospital");
    expect(field("Billed").value).toBe("240");
    expect((screen.getByLabelText("Status") as HTMLSelectElement).value).toBe("in_review");

    type("Provider", "Unsaved edit");
    // A host re-render hands over a new (equal) draft object while the dialog is open.
    view.rerenderDialog({ ...props, draft: { ...draft }, open: true });
    expect(field("Provider").value).toBe("Unsaved edit");

    view.rerenderDialog({ ...props, draft, open: false });
    view.rerenderDialog({ ...props, draft: { provider: "Next clinic" }, open: true });
    expect(field("Provider").value).toBe("Next clinic");
    expect(field("Billed").value).toBe("");
    submit("Add claim");
    expect(onSubmitDraft).toHaveBeenCalledWith({ ...blankCreate, provider: "Next clinic" });
  });

  it("keeps every draft-mode field labelled", async () => {
    renderDialog({ existing: claim, open: true, onOpenChange: () => {}, onSubmitDraft: vi.fn() });
    const { violations } = await axe.run(document.body, {
      rules: { "color-contrast": { enabled: false }, region: { enabled: false } },
    });
    expect(violations).toHaveLength(0);
  });

  it("prefills the page's own create from a draft when nobody collects it", async () => {
    renderDialog({ hideTrigger: true, open: true, onOpenChange: () => {}, draft: { provider: "City Hospital" } });
    expect(screen.getByLabelText("Covers")).toBeTruthy();
    submit("Add claim");
    await waitFor(() =>
      expect(state.createInsuranceClaim).toHaveBeenCalledWith("family-1", {
        ...blankCreate,
        member_id: null,
        provider: "City Hospital",
      }, expect.objectContaining({ idempotencyKey: expect.any(String) })),
    );
  });
});
