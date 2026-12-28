import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { Me, Membership } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { admittedWith, proofOf } from "@/test/passwordProof";
import { ClaimGrantDialog } from "./ClaimGrantDialog";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));
// The sharing prompt, confirmed: the same sender runs once more with the receipt.
vi.mock("@/lib/useRecentAuth", () => ({
  withSharingAuth: async (_family: string, send: (stepUp?: string) => Promise<unknown>) =>
    send(undefined).catch((error: ApiError) => { if (error.status !== 428) throw error; return send("receipt"); }),
}));

// TWIN: Android ClaimGrantDialogTest `aMailedCodeWaitsForTheSendAfterTheSharingPrompt`.
it("keeps a mailed code for the send after the sharing prompt", async () => {
  const candidate: Membership = { user_id: "claimant", email: "alex@example.test", display_name: "Alex", role: "member", pending_role: null, email_status: "verified", is_self: false, member_id: null };
  vi.spyOn(api, "listMemberships").mockResolvedValue([candidate]);
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "owner-grant", expires_in: 300 });
  const create = vi.spyOn(api, "createClaimGrant")
    .mockRejectedValueOnce(new ApiError(428, "Confirm", { code: "recent_auth_required", purpose: "sharing" }, true))
    .mockResolvedValue({ id: "g1", token: "one-use-secret", expires_at: "2099-10-19T00:00:00Z" });
  const auth = { user: { id: "issuer", email: "owner@example.test" } as Me } as never;
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><AuthContext.Provider value={auth}>
    <ClaimGrantDialog familyId="f1" memberId="m1" open onOpenChange={vi.fn()} />
  </AuthContext.Provider></QueryClientProvider>);
  await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));
  fireEvent.change(screen.getByLabelText("Login"), { target: { value: "claimant" } });
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "00000-00000-00000-00000-000001" } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByText("Sign-in code accepted. Enter your password to continue.");
  fireEvent.change(screen.getByLabelText("Your password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Create claim code" }));
  await screen.findByDisplayValue("one-use-secret");
  expect(create.mock.calls.map((call) => call[2])).toEqual([
    { claimant_user_id: "claimant" },
    { claimant_user_id: "claimant", current_password: "", ...proofOf("secret") },
  ]);
  expect(admittedWith).toEqual([expect.objectContaining({ attempt_grant: "owner-grant" })]);
});
