import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { Unit } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { EraseFamilyCard } from "./EraseFamilyDialog";
import { proofOf } from "@/test/passwordProof";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

// "Your data" → owner-only "Delete this family" card + confirm dialog,
// built on the whole-family crypto-shred backend.
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: { ...actual.api, erasePreview: vi.fn(), eraseFamily: vi.fn(), twofaStatus: vi.fn(), getErasureRequest: vi.fn(), stepUpPasskeyBegin: vi.fn() },
  };
});
vi.mock("@simplewebauthn/browser", () => ({ startAuthentication: vi.fn(async () => ({ id: "cred" })) }));

const baseUnit: Unit = { id: "fam_1", name: "Ellison family", is_personal: false, role: "owner" };
const preview = { members: 4, logins_affected: 2, records: 120, documents: 8, shares_revoked: 1 };
const refreshUser = vi.fn();
const setActiveUnitId = vi.fn();

function renderCard(role: Unit["role"] = "owner") {
  const unit = { ...baseUnit, role };
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider
        value={{ refreshUser } as unknown as React.ContextType<typeof AuthContext>}
      >
        <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId }}>
          <EraseFamilyCard unit={unit} />
        </UnitContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

function SwitchingFamilyCard({ role }: { role: Unit["role"] }) {
  const [unit, setUnit] = useState(baseUnit);
  return (
    <UnitContext.Provider value={{
      units: [unit], activeUnit: unit,
      setActiveUnitId: (id) => setUnit({ id, name: "New family", is_personal: true, role }),
    }}>
      <EraseFamilyCard unit={unit} />
    </UnitContext.Provider>
  );
}

beforeEach(() => {
  refreshUser.mockClear();
  setActiveUnitId.mockClear();
  vi.mocked(api.erasePreview).mockReset().mockResolvedValue(preview);
  vi.mocked(api.eraseFamily).mockReset();
  vi.mocked(api.twofaStatus).mockReset().mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.mocked(api.getErasureRequest).mockReset().mockResolvedValue({
    id: "erase-request", scope: "family", status: "accepted",
    accepted_at: "2026-10-04T12:00:00Z", completed_at: null,
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("EraseFamilyCard", () => {
  it.each(["owner", "viewer"] as const)(
    "keeps the erased family's status open after switching to a family as %s",
    async (role) => {
      vi.mocked(api.eraseFamily).mockResolvedValue({
        erased: true, new_family_id: "fam_new", request_id: "erase-request",
      });
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      render(
        <QueryClientProvider client={client}>
          <AuthContext.Provider
            value={{ refreshUser } as unknown as React.ContextType<typeof AuthContext>}
          >
            <SwitchingFamilyCard role={role} />
          </AuthContext.Provider>
        </QueryClientProvider>,
      );
      const user = userEvent.setup();
      await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
      await screen.findByText("120");
      await user.type(screen.getByLabelText("Your password"), "hunter2");
      await user.type(screen.getByLabelText('Type "DELETE" to confirm'), "DELETE");
      await user.click(screen.getByRole("button", { name: "Delete everything" }));
      expect(await screen.findByRole("dialog", { name: "Ellison family is being deleted" })).toBeTruthy();
      expect(screen.getByRole("status").textContent).toBe("Deleting…");
      await user.click(screen.getByRole("button", { name: "Done" }));
      expect(screen.queryByRole("dialog")).toBeNull();
      if (role === "viewer") expect(screen.queryByText("Delete this family")).toBeNull();
    },
  );

  it("is hidden entirely for a non-owner", () => {
    renderCard("member");
    expect(screen.queryByText("Delete this family")).toBeNull();
  });

  it("loads the preview and gates the confirm button on password + exact-case DELETE", async () => {
    const user = renderCard();
    await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
    await screen.findByText("120"); // records, from the seeded preview
    const confirmBtn = screen.getByRole("button", { name: "Delete everything" }) as HTMLButtonElement;
    expect(confirmBtn.disabled).toBe(true);
    await user.type(screen.getByLabelText("Your password"), "hunter2");
    expect(confirmBtn.disabled).toBe(true);
    await user.type(screen.getByLabelText('Type "DELETE" to confirm'), "delete");
    expect(confirmBtn.disabled).toBe(true); // lowercase does not satisfy the typed confirmation
    await user.clear(screen.getByLabelText('Type "DELETE" to confirm'));
    await user.type(screen.getByLabelText('Type "DELETE" to confirm'), "DELETE");
    expect(confirmBtn.disabled).toBe(false);
  });

  it("erases, clears the query cache, switches to the new family and confirms", async () => {
    vi.mocked(api.eraseFamily).mockResolvedValue({ erased: true, new_family_id: "fam_new", request_id: "erase-request" });
    const user = renderCard();
    await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
    await screen.findByText("120");
    await user.type(screen.getByLabelText("Your password"), "hunter2");
    await user.type(screen.getByLabelText('Type "DELETE" to confirm'), "DELETE");
    await user.click(screen.getByRole("button", { name: "Delete everything" }));
    await screen.findByText("Ellison family is being deleted");
    expect(screen.getByText("Access to it has ended and its encryption key is destroyed, so nothing in it can be read. The remaining records are being removed now. Any other login on the family lost access; their own accounts are untouched.")).toBeTruthy();
    expect(screen.queryByText("Ellison family has been deleted")).toBeNull();
    expect((await screen.findByRole("status")).textContent).toBe("Deleting…");
    expect(api.getErasureRequest).toHaveBeenCalledWith("erase-request");
    expect(screen.getByText("Copies you downloaded, and emails already sent, aren't affected.")).toBeTruthy();
    expect(api.eraseFamily).toHaveBeenCalledWith("fam_1", {
      password: "", ...proofOf("hunter2"),
      totp_code: undefined,
      confirm: "DELETE",
    });
    expect(setActiveUnitId).toHaveBeenCalledWith("fam_new");
    expect(refreshUser).toHaveBeenCalled();
  });

  // A passkey-only owner erases with the passkey as well.
  it("after passkey_required, runs the passkey ceremony and sends the assertion", async () => {
    vi.mocked(api.stepUpPasskeyBegin).mockResolvedValue({ handle: "h-erase", options: {} } as never);
    vi.mocked(api.eraseFamily)
      .mockRejectedValueOnce(new ApiError(400, "Use your passkey to confirm it's you.", { code: "passkey_required", message: "Use your passkey to confirm it's you." }, true))
      .mockResolvedValue({ erased: true, new_family_id: null, request_id: "erase-request" });
    const user = renderCard();
    await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
    await screen.findByText("120");
    await user.type(screen.getByLabelText("Your password"), "hunter2");
    await user.type(screen.getByLabelText('Type "DELETE" to confirm'), "DELETE");
    await user.click(screen.getByRole("button", { name: "Delete everything" }));
    expect(await screen.findByText("Use your passkey to confirm it's you.")).toBeTruthy();
    expect(screen.getByText("You'll also confirm with your passkey.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Delete everything" }));
    await screen.findByText("Ellison family is being deleted");
    expect(api.stepUpPasskeyBegin).toHaveBeenCalledWith({ purpose: "reauth", family_id: "fam_1" });
    expect(vi.mocked(api.eraseFamily).mock.calls[1][1]).toMatchObject({ password: "", ...proofOf("hunter2"), passkey_handle: "h-erase", passkey_assertion: { id: "cred" } });
  });

  it("sends the TOTP code once 2FA is known to be on", async () => {
    vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
    vi.mocked(api.eraseFamily).mockResolvedValue({ erased: true, new_family_id: null, request_id: "erase-request" });
    const user = renderCard();
    await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
    await screen.findByText("120");
    await user.type(screen.getByLabelText("Your password"), "hunter2");
    await user.type(await screen.findByLabelText("Authentication code"), "123456");
    await user.type(screen.getByLabelText('Type "DELETE" to confirm'), "DELETE");
    await user.click(screen.getByRole("button", { name: "Delete everything" }));
    await screen.findByText("Ellison family is being deleted");
    expect(api.eraseFamily).toHaveBeenCalledWith("fam_1", {
      password: "", ...proofOf("hunter2"),
      totp_code: "123456",
      confirm: "DELETE",
    });
    expect(setActiveUnitId).not.toHaveBeenCalled(); // no new_family_id (e.g. a shared family)
  });

  it.each([
    ["current password is incorrect", "That password didn't match."],
    ["two-factor code is required", "Enter the 6-digit code from your app or a recovery code."],
    ["invalid two-factor code", "Invalid code. Try again."],
  ])("shows reauth 400 (%s) inline and leaves the dialog open", async (detail, message) => {
    vi.mocked(api.eraseFamily).mockRejectedValue(new ApiError(400, detail));
    const user = renderCard();
    await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
    await screen.findByText("120");
    await user.type(screen.getByLabelText("Your password"), "wrong");
    await user.type(screen.getByLabelText('Type "DELETE" to confirm'), "DELETE");
    await user.click(screen.getByRole("button", { name: "Delete everything" }));
    await screen.findByText(message);
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(setActiveUnitId).not.toHaveBeenCalled();
  });

  it("claims completion only after polling reports completed", async () => {
    vi.mocked(api.eraseFamily).mockResolvedValue({
      erased: true, new_family_id: "fam_new", request_id: "erase-request",
    });
    const user = renderCard();
    await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
    await screen.findByText("120");
    await user.type(screen.getByLabelText("Your password"), "hunter2");
    await user.type(screen.getByLabelText('Type "DELETE" to confirm'), "DELETE");
    await user.click(screen.getByRole("button", { name: "Delete everything" }));
    await screen.findByRole("dialog", { name: "Ellison family is being deleted" });
    expect(screen.getByRole("status").textContent).toBe("Deleting…");
    expect(screen.queryByText("Ellison family has been deleted")).toBeNull();

    vi.mocked(api.getErasureRequest).mockResolvedValue({
      id: "erase-request", scope: "family", status: "completed",
      accepted_at: "2026-10-04T12:00:00Z", completed_at: "2026-10-04T12:00:03Z",
    });
    expect(await screen.findByRole("dialog", { name: "Ellison family has been deleted" }, { timeout: 5000 })).toBeTruthy();
    expect(screen.getByRole("status").textContent).toBe("Deleted");
    expect(screen.queryByText("Ellison family is being deleted")).toBeNull();
    expect(screen.queryByText(/The remaining records are being removed now/)).toBeNull();
    expect(screen.getByText("Its record is gone from every device and this server. Any other login on the family lost access to it; their own accounts are untouched.")).toBeTruthy();
    expect(screen.getByText("Copies you downloaded, and emails already sent, aren't affected.")).toBeTruthy();
  });

  it("shows the rate-limit message inline on 429", async () => {
    vi.mocked(api.eraseFamily).mockRejectedValue(
      new ApiError(429, "Too many attempts. Please wait a moment and try again."),
    );
    const user = renderCard();
    await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
    await screen.findByText("120");
    await user.type(screen.getByLabelText("Your password"), "hunter2");
    await user.type(screen.getByLabelText('Type "DELETE" to confirm'), "DELETE");
    await user.click(screen.getByRole("button", { name: "Delete everything" }));
    await screen.findByText("Too many attempts. Please wait a moment and try again.");
  });

  it("resets the form when cancelled and reopened", async () => {
    const user = renderCard();
    await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
    await screen.findByText("120");
    await user.type(screen.getByLabelText("Your password"), "hunter2");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: /Delete this family…/ }));
    await screen.findByText("120");
    expect((screen.getByLabelText("Your password") as HTMLInputElement).value).toBe("");
  });
});
