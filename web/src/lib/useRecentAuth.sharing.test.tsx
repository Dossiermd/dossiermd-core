import { afterEach, beforeEach, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { api, ApiError, clearTokens } from "./api";
import { establishSession } from "./browserSession.apiTestSupport";
import { fetchUrl } from "@/test/fetchUrl";
import { RECENT_AUTH_REQUIRED, RECENT_AUTH_SHARING_CANCELLED, RECENT_AUTH_SHARING_DESCRIPTION } from "./recentAuth";
import { RecentAuthBoundary, SharingAuthHost, useRecentAuth, withSharingAuth } from "./useRecentAuth";
import { passwordHashAccount } from "@/test/accountMode";
// These suites describe a password-hash account: the form sends its password as before.
beforeEach(() => { passwordHashAccount(); });

const familyId = "00000000-0000-0000-0000-000000000001";
const sharing428 = { detail: { code: "recent_auth_required", purpose: "sharing", max_age_seconds: 300, message: "Confirm it's you before sharing your records." } };
const bulk428 = { detail: { code: "recent_auth_required", purpose: "bulk_egress", max_age_seconds: 300, message: RECENT_AUTH_REQUIRED } };
const link = { id: "link", url: "https://example.test/share", emailed: false };

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

/** A fetch that answers the proof routes and scripts the share route. */
function server(shares: Response[]) {
  const sent: { token: string | null; key: string | null }[] = [];
  const proofs: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = fetchUrl(input).pathname.replace(/^\/api/, "");
    if (path === "/auth/2fa/status") return json({ enabled: false });
    if (path === "/auth/step-up") {
      proofs.push(JSON.parse(String(init?.body)));
      return json({ step_up_token: `receipt-${proofs.length}`, expires_at: "2099-01-01T00:00:00Z" });
    }
    const headers = new Headers(init?.headers);
    sent.push({ token: headers.get("X-Step-Up-Token"), key: headers.get("Idempotency-Key") });
    return shares.shift() ?? json(link);
  }));
  return { sent, proofs };
}

/** A form that stays mounted across the prompt, the way every create dialog does. */
function ShareForm({ modal = true }: { modal?: boolean }) {
  const [email, setEmail] = useState("");
  const [result, setResult] = useState("");
  const share = () => {
    void withSharingAuth(familyId, (stepUp) => api.createShareLink(familyId, "doc", { expires_in_days: 7 }, { idempotencyKey: "same-key", stepUp }))
      .then(() => setResult("Shared"), (error: Error) => setResult(error.message));
  };
  const fields = <>
    <label>Recipient <input value={email} onChange={(e) => setEmail(e.target.value)} /></label>
    <button onClick={share}>Share</button>
    <output>{result}</output>
  </>;
  if (!modal) return fields;
  return <Dialog open>
    <DialogContent>
      <DialogTitle>Share</DialogTitle>
      <DialogDescription>Send a link.</DialogDescription>
      {fields}
    </DialogContent>
  </Dialog>;
}

const mount = () => render(<><ShareForm /><SharingAuthHost /></>);

beforeEach(async () => { await establishSession({ access_token: "access", token_type: "bearer" }); });
afterEach(() => { cleanup(); clearTokens(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

async function confirmWithPassword() {
  await userEvent.type(await screen.findByLabelText("Current password"), "correct password");
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
}

it("prompts once on a typed sharing 428, then retries once with the receipt and the same key", async () => {
  const { sent, proofs } = server([json(sharing428, 428)]);
  mount();
  await userEvent.click(screen.getByRole("button", { name: "Share" }));
  expect(await screen.findByText(RECENT_AUTH_SHARING_DESCRIPTION)).toBeTruthy();
  await confirmWithPassword();
  await screen.findByText("Shared");
  expect(sent).toEqual([{ token: null, key: "same-key" }, { token: "receipt-1", key: "same-key" }]);
  expect(proofs).toHaveLength(1);
  expect(proofs[0]).toMatchObject({ purpose: "sharing", family_id: familyId, current_password: "correct password" });
});

it("reuses the receipt for the next share without prompting", async () => {
  const { sent, proofs } = server([json(sharing428, 428)]);
  mount();
  await userEvent.click(screen.getByRole("button", { name: "Share" }));
  await confirmWithPassword();
  await screen.findByText("Shared");
  await userEvent.click(screen.getByRole("button", { name: "Share" }));
  await waitFor(() => expect(sent).toHaveLength(3));
  expect(sent[2].token).toBe("receipt-1");
  expect(proofs).toHaveLength(1);
});

it("a second 428 ends the attempt instead of looping", async () => {
  const { sent, proofs } = server([json(sharing428, 428), json(sharing428, 428)]);
  mount();
  await userEvent.click(screen.getByRole("button", { name: "Share" }));
  await confirmWithPassword();
  await screen.findByText("Confirm it's you before sharing your records.");
  expect(sent).toHaveLength(2);
  expect(proofs).toHaveLength(1);
});

it("a cancelled prompt says so, sends nothing more and leaves the form as it was", async () => {
  const { sent, proofs } = server([json(sharing428, 428)]);
  mount();
  await userEvent.type(screen.getByLabelText("Recipient"), "doctor@example.com");
  await userEvent.click(screen.getByRole("button", { name: "Share" }));
  await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  await screen.findByText(RECENT_AUTH_SHARING_CANCELLED);
  expect(sent).toHaveLength(1);
  expect(proofs).toHaveLength(0);
  expect(screen.getByLabelText("Recipient")).toHaveProperty("value", "doctor@example.com");
});

it("does not swallow a bulk 428", async () => {
  const { sent, proofs } = server([json(bulk428, 428)]);
  mount();
  await userEvent.click(screen.getByRole("button", { name: "Share" }));
  await screen.findByText(RECENT_AUTH_REQUIRED);
  expect(screen.queryByText(RECENT_AUTH_SHARING_DESCRIPTION)).toBeNull();
  expect(sent).toHaveLength(1);
  expect(proofs).toHaveLength(0);
});

it("a bulk flow neither accepts a sharing 428 nor reuses a sharing receipt", async () => {
  const { proofs } = server([json(sharing428, 428)]);
  function Download() {
    const auth = useRecentAuth();
    const [result, setResult] = useState("");
    return <>
      <button onClick={() => void auth.run({ kind: "backup", familyId }, async () => { throw new ApiError(428, sharing428.detail.message, sharing428.detail, true); }).catch((e: Error) => setResult(e.message))}>Download</button>
      <output>{result}</output>
    </>;
  }
  render(<><ShareForm modal={false} /><SharingAuthHost /><RecentAuthBoundary familyId={familyId}><Download /></RecentAuthBoundary></>);
  await userEvent.click(screen.getByRole("button", { name: "Share" }));
  await confirmWithPassword();
  await screen.findByText("Shared");
  // The sharing receipt is not a download receipt: this prompts for its own proof, once.
  await userEvent.click(screen.getByRole("button", { name: "Download" }));
  await confirmWithPassword();
  await screen.findByText(sharing428.detail.message);
  expect(proofs.map((proof) => proof.purpose)).toEqual(["sharing", "bulk_egress"]);
});

it("with no host mounted it sends once and the server's 428 stands", async () => {
  const { sent } = server([json(sharing428, 428)]);
  render(<ShareForm />);
  await userEvent.click(screen.getByRole("button", { name: "Share" }));
  await screen.findByText("Confirm it's you before sharing your records.");
  expect(sent).toHaveLength(1);
});

// A passkey-only account's password branch is refused; the prompt says so and moves to the passkey.
it("on passkey_required shows the copy and moves focus to Use a passkey", async () => {
  server([json(sharing428, 428)]);
  const fetchMock = vi.mocked(fetch);
  const answer = fetchMock.getMockImplementation()!;
  fetchMock.mockImplementation(async (input, init) => fetchUrl(input).pathname.replace(/^\/api/, "") === "/auth/step-up"
    ? json({ detail: { code: "passkey_required", message: "Use your passkey to confirm it's you." } }, 400)
    : answer(input, init));
  mount();
  await userEvent.click(screen.getByRole("button", { name: "Share" }));
  await confirmWithPassword();
  expect(await screen.findByText("Use your passkey to confirm it's you.")).toBeTruthy();
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "Use a passkey" })));
});
