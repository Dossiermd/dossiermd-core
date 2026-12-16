import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoUnit } from "../../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { ApiError, clearTokens, NetworkError } from "@/lib/api";
import { clearQueriesOnSessionBoundary } from "@/lib/queryClient";
import type { Me } from "@/lib/types";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { EmailInCard } from "./EmailInCard";

const api = vi.hoisted(() => ({
  featureFlags: vi.fn(),
  getInboundAddress: vi.fn(),
  updateInboundAddress: vi.fn(),
  listTrustedSenders: vi.fn(),
  addTrustedSender: vi.fn(),
  removeTrustedSender: vi.fn(),
}));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api")>(), api,
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

const POLICY = {
  "version": "2026-10-19-postmark-us-r7-v1",
  "processor": "postmark",
  "processing_region": "us",
  "retention_days": 7,
  "disclosure": "Email-in uses Postmark in the United States. Emails and attachments you forward are received and processed there before reaching your DossierMD region. Postmark retains a separate copy for 7 days. Turning Email-in off here does not remove that copy.",
  "privacy_url": "https://example.org/privacy#email-in-processor",
  "fingerprint": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
};
const ON = {
  enabled: true, address: "jane-7k3q9x2mhd4w@in.example.org", address_id: "address-a",
  setup_available: true, consent_current: true, consent_required: false,
  processor_policy: POLICY, processor_disclosure: POLICY.disclosure,
};
const OFF = { ...ON, enabled: false, address: null, address_id: null, consent_current: false, consent_required: true };
const CONSENT = { accepted: true, version: POLICY.version, fingerprint: POLICY.fingerprint };
const ENABLE = "Agree and turn on Email-in";
const CHECKBOX = "I agree to this US processing of emails I choose to forward, including health information.";
async function agree() { fireEvent.click(await screen.findByRole("checkbox", { name: CHECKBOX })); }

function renderCard(flags: Record<string, boolean> = { email_in: true }, role: "owner" | "viewer" = "owner") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], flags);
  api.featureFlags.mockResolvedValue(flags);
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider value={{ user: demoMe } as never}>
          <UnitContext.Provider
            value={{ units: [demoUnit], activeUnit: { ...demoUnit, role }, setActiveUnitId: () => {} }}
          ><FeatureFlagProvider>
            <EmailInCard />
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(async () => {
  for (const fn of Object.values(api)) fn.mockReset();
  toast.success.mockReset();
  toast.error.mockReset();
  api.listTrustedSenders.mockResolvedValue([]);
  api.featureFlags.mockResolvedValue({email_in: true});
});
let stopSessionCache: (() => void) | undefined;
afterEach(() => {
  cleanup();
  stopSessionCache?.();
  stopSessionCache = undefined;
  clearTokens();
});

describe("EmailInCard", () => {
  const unscannedNote = "This server doesn't check attachments for viruses. Only open files you were expecting.";

  it.each([false, true])("discloses unscanned attachments when enabled is %s", async (enabled) => {
    api.getInboundAddress.mockResolvedValue({ ...ON, enabled, attachments_scanned: false });
    renderCard();
    const note = await screen.findByText(unscannedNote);
    const disclosure = screen.getByText(ON.processor_disclosure);
    expect(disclosure.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    if (!enabled) {
      const turnOn = screen.getByRole("button", { name: ENABLE });
      expect(note.compareDocumentPosition(turnOn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
  });

  it("discloses unscanned attachments without a processor disclosure", async () => {
    api.getInboundAddress.mockResolvedValue({ ...ON, enabled: false, processor_disclosure: null, attachments_scanned: false });
    renderCard();
    expect(await screen.findByText(unscannedNote)).toBeTruthy();
  });

  it.each([false, true])("suppresses the note for scanned or older servers when enabled is %s", async (enabled) => {
    api.getInboundAddress.mockResolvedValue({ ...ON, enabled, attachments_scanned: true });
    const view = renderCard();
    await screen.findByText(ON.processor_disclosure);
    expect(screen.queryByText(unscannedNote)).toBeNull();
    view.unmount();
    api.getInboundAddress.mockResolvedValue({ ...ON, enabled });
    renderCard();
    await screen.findByText(ON.processor_disclosure);
    expect(screen.queryByText(unscannedNote)).toBeNull();
  });

  it("keeps management and history available when receiving is off", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.listTrustedSenders.mockResolvedValue([{ id: "s1", address: "owner@example.test", origin: "own", confirmed: true }]);
    renderCard({ email_in: false });
    expect((await screen.findByRole("link", { name: "Open Inbox" })).getAttribute("href")).toBe("/inbox");
    expect((await screen.findByRole("button", { name: "Remove owner@example.test" })).matches(":disabled")).toBe(false);
    expect(screen.queryByText(ON.address)).toBeNull();
    expect(screen.queryByRole("button", { name: "Get a new address" })).toBeNull();
    expect(screen.queryByRole("button", { name: ENABLE })).toBeNull();
  });

  it("shows the provider disclosure before a disabled account can turn email in on", async () => {
    api.getInboundAddress.mockResolvedValue(OFF);
    renderCard();
    const turnOn = await screen.findByRole("button", { name: ENABLE });
    const disclosure = screen.getByText(ON.processor_disclosure);
    expect(disclosure.compareDocumentPosition(turnOn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(api.updateInboundAddress).not.toHaveBeenCalled();
  });

  it("turns email in on", async () => {
    api.getInboundAddress.mockResolvedValue(OFF);
    api.updateInboundAddress.mockResolvedValue(ON);
    renderCard();
    expect(
      await screen.findByText(
        "Forward results, letters and appointment emails to your own address and they'll wait in your Inbox for you to file.",
      ),
    ).toBeTruthy();
    await agree();
    fireEvent.click(await screen.findByRole("button", { name: ENABLE }));
    await waitFor(() => expect(api.updateInboundAddress).toHaveBeenCalledWith({ action: "enable", processor_consent: CONSENT }));
  });

  it("shows the address, the disclosure and the private tip, and rotates after confirming", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.updateInboundAddress.mockResolvedValue(ON);
    renderCard();
    expect(await screen.findByText(ON.address)).toBeTruthy();
    expect(screen.getByText(ON.processor_disclosure)).toBeTruthy();
    expect(
      screen.getByText("Add #private to the subject to keep an email private — we won't read it."),
    ).toBeTruthy();
    expect(screen.getByRole("link", { name: "How to forward" }).getAttribute("href")).toBe(
      "/help/email-in",
    );
    fireEvent.click(screen.getByRole("button", { name: "Get a new address" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Your current address will stop working straight away.")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Get a new address" }));
    await waitFor(() => expect(api.updateInboundAddress).toHaveBeenCalledWith({ action: "rotate", processor_consent: CONSENT, previous_address_id: ON.address_id }));
  });

  it("turns off after confirming", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.updateInboundAddress.mockResolvedValue(OFF);
    renderCard();
    await screen.findByText(ON.address);
    fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Turn off email in?")).toBeTruthy();
    expect(
      within(dialog).getByText("Emails sent to your address will be ignored until you turn it back on."),
    ).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Turn off" }));
    await waitFor(() => expect(api.updateInboundAddress).toHaveBeenCalledWith({ action: "disable" }));
  });

  it("lists, adds and removes trusted senders", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.listTrustedSenders.mockResolvedValue([
      { id: "s1", address: "jane@example.com", origin: "own", confirmed: true, created_at: "2026-09-01T00:00:00Z" },
      { id: "s2", address: "jane@work.example", origin: "own", confirmed: false, created_at: "2026-09-02T00:00:00Z" },
      { id: "s3", address: "results@lab.example", origin: "accepted", confirmed: true, created_at: "2026-09-03T00:00:00Z" },
    ]);
    api.addTrustedSender.mockResolvedValue({ id: "s4" });
    api.removeTrustedSender.mockResolvedValue(undefined);
    renderCard();
    expect(await screen.findByText("Trusted senders")).toBeTruthy();
    expect(
      screen.getByText(
        "Confirmed and accepted senders can be processed automatically when sender checks pass. Other emails wait for your approval.",
      ),
    ).toBeTruthy();
    expect(await screen.findByText("Confirmed")).toBeTruthy();
    expect(screen.getByText("Pending")).toBeTruthy();
    expect(screen.getByText("Added from Inbox")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Email address"), {
      target: { value: "Clinic@Example.org" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(api.addTrustedSender).toHaveBeenCalledWith("clinic@example.org"));
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith("Confirmation sent to clinic@example.org"),
    );

    fireEvent.click(screen.getByRole("button", { name: "Remove jane@work.example" }));
    await waitFor(() => expect(api.removeTrustedSender).toHaveBeenCalledWith("s2"));
  });

  it("does not promise a confirmation email for an address the server trusted at once", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.listTrustedSenders.mockResolvedValue([]);
    api.addTrustedSender.mockResolvedValue({ id: "s1", address: "jane@example.com", confirmed: true });
    renderCard();
    fireEvent.change(await screen.findByLabelText("Email address"), {
      target: { value: "jane@example.com" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Added jane@example.com"));
    expect(toast.success).not.toHaveBeenCalledWith("Confirmation sent to jane@example.com");
  });
});

describe("EmailInCard — unavailable reads and uncertain writes", () => {
  it("hides the card and its reads for a viewer", async () => {
    const { container } = renderCard({ email_in: true }, "viewer");
    expect(container.textContent).toBe("");
    expect(api.getInboundAddress).not.toHaveBeenCalled();
    expect(api.listTrustedSenders).not.toHaveBeenCalled();
  });

  it("retries a failed address read without offering to turn it on", async () => {
    api.getInboundAddress.mockRejectedValue(new NetworkError());
    renderCard();
    expect(await screen.findByText("Couldn't load your forwarding address.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: ENABLE })).toBeNull();
    api.getInboundAddress.mockResolvedValue(ON);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(ON.address)).toBeTruthy();
  });

  it("shows loading while trusted senders have not answered", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.listTrustedSenders.mockImplementation(() => new Promise(() => {}));
    renderCard();
    await screen.findByText(ON.address);
    expect(screen.getByRole("status", { name: "Loading" })).toBeTruthy();
  });

  it("retries a failed senders read instead of presenting an empty list", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.listTrustedSenders.mockRejectedValue(new NetworkError());
    renderCard();
    expect(await screen.findByText("Couldn't load your trusted senders.")).toBeTruthy();
    api.listTrustedSenders.mockResolvedValue([{ id: "s1", address: "sender@example.test", origin: "own", confirmed: true }]);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("sender@example.test")).toBeTruthy();
  });

  it.each(["enable", "rotate", "disable"] as const)("reports an unknown %s outcome without replaying", async (action) => {
    api.getInboundAddress.mockResolvedValue(action === "enable" ? OFF : ON);
    api.updateInboundAddress.mockRejectedValue(new NetworkError());
    renderCard();
    const label = action === "enable" ? ENABLE : action === "rotate" ? "Get a new address" : "Turn off";
    if (action === "enable") await agree();
    fireEvent.click(await screen.findByRole("button", { name: label }));
    if (action !== "enable") fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: label }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_WRITE_MESSAGE));
    expect(api.updateInboundAddress).toHaveBeenCalledTimes(1);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("keeps the entered sender when its addition has an unknown outcome", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.addTrustedSender.mockRejectedValue(new ApiError(503, "Unavailable"));
    renderCard();
    const input = await screen.findByLabelText("Email address");
    fireEvent.change(input, { target: { value: "sender@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_WRITE_MESSAGE));
    expect((input as HTMLInputElement).value).toBe("sender@example.test");
    expect(api.addTrustedSender).toHaveBeenCalledTimes(1);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("keeps a sender when its removal has an unknown outcome", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.listTrustedSenders.mockResolvedValue([{ id: "s1", address: "sender@example.test", origin: "own", confirmed: true }]);
    api.removeTrustedSender.mockRejectedValue(new NetworkError());
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Remove sender@example.test" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_WRITE_MESSAGE));
    expect(screen.getByText("sender@example.test")).toBeTruthy();
    expect(api.removeTrustedSender).toHaveBeenCalledTimes(1);
  });
});


const ACCOUNT_B = { ...demoMe, id: "account-b" };
const B_ADDRESS = { ...ON, address: "b-address@example.test" };
const LATE_A_ADDRESS = { ...ON, address: "a-late-address@example.test" };
const A_SENDER = { id: "sender-a", address: "a-sender@example.test", origin: "own", confirmed: true };
const B_SENDER = { ...A_SENDER, id: "sender-b", address: "b-sender@example.test" };
const tokens = (account: string) => ({
  access_token: `fake-access-${account}`, refresh_token: `fake-refresh-${account}`, token_type: "bearer",
});

async function renderSessionCard(clearCache = false) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  if (clearCache) stopSessionCache = clearQueriesOnSessionBoundary(qc);
  await saveTokens(tokens("a"));
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { email_in: true });
  const tree = (user: Me) => (
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider value={{ user } as never}>
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}><FeatureFlagProvider>
            <EmailInCard />
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>
  );
  let view = render(tree(demoMe));
  return {
    qc,
    async signInB() {
      view.unmount();
      clearTokens();
      await saveTokens(tokens("b"));
      qc.setQueryData(["feature-flags", ACCOUNT_B.id, sessionEpoch(), demoUnit.id], { email_in: true });
      api.getInboundAddress.mockResolvedValue(B_ADDRESS);
      api.listTrustedSenders.mockResolvedValue([B_SENDER]);
      view = render(tree(ACCOUNT_B));
    },
  };
}

function deferred() {
  let resolve!: (value: unknown) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

type Action = "enable" | "rotate" | "disable" | "add" | "remove";
async function startAction(action: Action) {
  if (action === "add") {
    fireEvent.change(await screen.findByLabelText("Email address"), { target: { value: "new-a@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
  } else if (action === "remove") {
    fireEvent.click(await screen.findByRole("button", { name: "Remove a-sender@example.test" }));
  } else {
    const name = action === "enable" ? ENABLE : action === "rotate" ? "Get a new address" : "Turn off";
    if (action === "enable") await agree();
    fireEvent.click(await screen.findByRole("button", { name }));
    if (action !== "enable") {
      fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name }));
    }
  }
}

function pendingAction(action: Action) {
  const pending = deferred();
  api.getInboundAddress.mockResolvedValue(action === "enable" ? OFF : ON);
  api.listTrustedSenders.mockResolvedValue([A_SENDER]);
  const mutation = action === "add" ? api.addTrustedSender : action === "remove" ? api.removeTrustedSender : api.updateInboundAddress;
  mutation.mockReturnValue(pending.promise);
  return { pending, mutation };
}

async function settle(qc: QueryClient, pending: ReturnType<typeof deferred>, fails = false) {
  await act(async () => {
    if (fails) pending.reject(new NetworkError());
    else pending.resolve(LATE_A_ADDRESS);
  });
  await waitFor(() => expect(qc.getMutationCache().getAll().every(m => m.state.status !== "pending")).toBe(true));
}

describe("EmailInCard — session ownership", () => {
  it("does not send A's submitted mutation with B's tokens if the session changes before dispatch", async () => {
    api.getInboundAddress.mockResolvedValue(OFF);
    api.updateInboundAddress.mockResolvedValue(LATE_A_ADDRESS);
    const session = await renderSessionCard(true);
    await agree();
    const button = await screen.findByRole("button", { name: ENABLE });
    await act(async () => {
      fireEvent.click(button);
      await session.signInB();
    });
    await screen.findByText(B_ADDRESS.address);
    await waitFor(() => expect(session.qc.getMutationCache().getAll().every(m => m.state.status !== "pending")).toBe(true));
    expect(api.updateInboundAddress).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("still applies a response after a token refresh that continues the same session", async () => {
    const { pending, mutation } = pendingAction("enable");
    const session = await renderSessionCard();
    await startAction("enable");
    await waitFor(() => expect(mutation).toHaveBeenCalledOnce());
    await saveTokens(tokens("a-refreshed"), { continuesSession: true });
    await settle(session.qc, pending);
    expect(await screen.findByText(LATE_A_ADDRESS.address)).toBeTruthy();
  });

  it("keeps both reads scoped to the signed-in user even if old cache entries remain", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.listTrustedSenders.mockResolvedValue([A_SENDER]);
    const session = await renderSessionCard();
    await screen.findByText(A_SENDER.address);
    await session.signInB();
    expect(await screen.findByText(B_ADDRESS.address)).toBeTruthy();
    expect(await screen.findByText(B_SENDER.address)).toBeTruthy();
    expect(screen.queryByText(ON.address)).toBeNull();
    expect(screen.queryByText(A_SENDER.address)).toBeNull();
    expect(session.qc.getQueryData(["inbound-address", demoMe.id])).toEqual(ON);
    expect(session.qc.getQueryData(["trusted-senders", ACCOUNT_B.id])).toEqual([B_SENDER]);
  });

  it.each(["enable", "rotate"] as const)("drops A's late %s response after B signs in and opens Settings", async (action) => {
    const { pending, mutation } = pendingAction(action);
    const session = await renderSessionCard(true);
    await startAction(action);
    await waitFor(() => expect(mutation).toHaveBeenCalledOnce());
    await session.signInB();
    await screen.findByText(B_ADDRESS.address);
    await settle(session.qc, pending);
    expect(screen.getByText(B_ADDRESS.address)).toBeTruthy();
    expect(screen.queryByText(LATE_A_ADDRESS.address)).toBeNull();
    expect(session.qc.getQueryData(["inbound-address", demoMe.id])).toBeUndefined();
    expect(session.qc.getQueryData(["inbound-address", ACCOUNT_B.id])).toEqual(B_ADDRESS);
    expect(session.qc.getMutationCache().getAll().every(m => m.state.data === undefined)).toBe(true);
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it.each(["enable", "rotate", "disable", "add", "remove"] as const)("suppresses old-session %s success effects", async (action) => {
    const { pending, mutation } = pendingAction(action);
    const session = await renderSessionCard();
    await startAction(action);
    await waitFor(() => expect(mutation).toHaveBeenCalledOnce());
    await session.signInB();
    await screen.findByText(B_SENDER.address);
    fireEvent.change(screen.getByLabelText("Email address"), { target: { value: "new-b@example.test" } });
    const addresses = session.qc.getQueriesData({ queryKey: ["inbound-address"] });
    await settle(session.qc, pending);
    expect(session.qc.getQueriesData({ queryKey: ["inbound-address"] })).toEqual(addresses);
    expect(session.qc.getQueryState(["trusted-senders", demoMe.id])?.isInvalidated ?? false).toBe(false);
    expect(session.qc.getQueryState(["trusted-senders", ACCOUNT_B.id])?.isInvalidated).toBe(false);
    expect((screen.getByLabelText("Email address") as HTMLInputElement).value).toBe("new-b@example.test");
    expect(screen.getByText(B_ADDRESS.address)).toBeTruthy();
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it.each(["enable", "rotate", "disable", "add", "remove"] as const)("suppresses old-session %s error toasts", async (action) => {
    const { pending, mutation } = pendingAction(action);
    const session = await renderSessionCard(true);
    await startAction(action);
    await waitFor(() => expect(mutation).toHaveBeenCalledOnce());
    await session.signInB();
    await screen.findByText(B_ADDRESS.address);
    await settle(session.qc, pending, true);
    expect(screen.getByText(B_ADDRESS.address)).toBeTruthy();
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });
});

// Real controls, including same-version policy replacement and response loss.
describe("EmailInCard — processor consent", () => {
  it("requires an unchecked, labelled choice after disclosure and the policy link", async () => {
    api.getInboundAddress.mockResolvedValue(OFF);
    api.updateInboundAddress.mockResolvedValue(ON);
    renderCard();
    const checkbox = await screen.findByRole("checkbox", { name: CHECKBOX });
    expect((checkbox as HTMLInputElement).checked).toBe(false);
    expect(screen.getByRole("button", { name: ENABLE }).matches(":disabled")).toBe(true);
    expect(screen.getByText(POLICY.disclosure).compareDocumentPosition(checkbox) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const link = screen.getByRole("link", { name: "Email-processing policy" });
    expect(link.getAttribute("href")).toBe(POLICY.privacy_url);
    expect(link.compareDocumentPosition(checkbox) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(api.updateInboundAddress).not.toHaveBeenCalled();
    await agree();
    fireEvent.click(screen.getByRole("button", { name: ENABLE }));
    await waitFor(() => expect(api.updateInboundAddress).toHaveBeenCalledExactlyOnceWith({ action: "enable", processor_consent: CONSENT }));
  });

  it("Not now collapses setup without any write or sender email", async () => {
    api.getInboundAddress.mockResolvedValue(OFF);
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(api.updateInboundAddress).not.toHaveBeenCalled();
    expect(api.addTrustedSender).not.toHaveBeenCalled();
  });

  it.each([null, { ...POLICY, fingerprint: undefined }])("suppresses legacy addresses and activation for incomplete policy %s", async (processor_policy) => {
    api.getInboundAddress.mockResolvedValue({ ...ON, processor_policy });
    renderCard();
    await screen.findByText("Email-in receiving is unavailable on this deployment. Your existing Inbox items are still available.");
    expect(screen.queryByText(ON.address)).toBeNull();
    expect(screen.queryByRole("button", { name: ENABLE })).toBeNull();
    expect(screen.queryByRole("button", { name: "Get a new address" })).toBeNull();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("409 retires the cached address and checkbox and requires fresh same-version consent", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.updateInboundAddress.mockRejectedValue(new ApiError(409, "inbound_processor_consent_required"));
    const session = await renderSessionCard();
    await screen.findByText(ON.address);
    const replacement = { ...OFF, address_id: ON.address_id, processor_policy: { ...POLICY, fingerprint: "b".repeat(64), retention_days: 45, disclosure: "Current 45-day policy" } };
    api.getInboundAddress.mockResolvedValue(replacement);
    await startAction("rotate");
    expect(await screen.findByText("Current 45-day policy")).toBeTruthy();
    expect(screen.queryByText(ON.address)).toBeNull();
    await waitFor(() => expect((screen.getByRole("checkbox", { name: CHECKBOX }) as HTMLInputElement).checked).toBe(false));
    expect(screen.getByRole("button", { name: ENABLE }).matches(":disabled")).toBe(true);
    expect(session.qc.getQueryData(["inbound-address", demoMe.id])).toEqual(replacement);
    expect(api.updateInboundAddress).toHaveBeenCalledTimes(1);
  });

  it.each(["conflict", "response loss"] as const)("fences a background GET during rotate %s recovery", async (failure) => {
    const { pending, mutation } = pendingAction("rotate");
    const session = await renderSessionCard();
    await screen.findByText(ON.address);
    await startAction("rotate");
    await waitFor(() => expect(mutation).toHaveBeenCalledOnce());

    // A focus/reconnect read starts AFTER onMutate cancelled earlier reads.
    const background = deferred();
    const recovery = deferred();
    api.getInboundAddress.mockReturnValueOnce(background.promise).mockReturnValueOnce(recovery.promise);
    act(() => { void session.qc.refetchQueries({ queryKey: ["inbound-address", demoMe.id] }); });
    await waitFor(() => expect(api.getInboundAddress).toHaveBeenCalledTimes(2));
    await act(async () => {
      pending.reject(failure === "conflict"
        ? new ApiError(409, "inbound_processor_consent_required") : new NetworkError());
    });
    await waitFor(() => expect(toast.error).toHaveBeenCalledOnce());
    expect(screen.queryByText(ON.address)).toBeNull();
    expect(screen.queryByRole("button", { name: /Copy/ })).toBeNull();

    // Even a transport that ignores cancellation must not republish retired authority.
    await act(async () => { background.resolve(ON); });
    await waitFor(() => expect(session.qc.getQueryData(["inbound-address", demoMe.id])).toBeUndefined());
    expect(screen.queryByText(ON.address)).toBeNull();
    expect(screen.queryByRole("button", { name: /Copy/ })).toBeNull();
    expect(api.getInboundAddress).toHaveBeenCalledTimes(3);

    const replacement = failure === "conflict"
      ? { ...OFF, address_id: ON.address_id, processor_policy: { ...POLICY, fingerprint: "b".repeat(64), disclosure: "Current 45-day policy", retention_days: 45 } }
      : { ...ON, address_id: "address-b", address: "new@example.test" };
    await act(async () => { recovery.resolve(replacement); });
    await waitFor(() => expect(session.qc.getQueryData(["inbound-address", demoMe.id])).toEqual(replacement));
    if (failure === "conflict") {
      await screen.findByText("Current 45-day policy");
      expect((screen.getByRole("checkbox", { name: CHECKBOX }) as HTMLInputElement).checked).toBe(false);
      expect(screen.getByRole("button", { name: ENABLE }).matches(":disabled")).toBe(true);
      expect(screen.queryByRole("button", { name: /Copy/ })).toBeNull();
    } else {
      expect(await screen.findByText("new@example.test")).toBeTruthy();
      expect(screen.getByText("Your forwarding address has changed. Update any forwarding rules to use your new address.")).toBeTruthy();
    }
    expect(screen.queryByText(ON.address)).toBeNull();
    expect(api.updateInboundAddress).toHaveBeenCalledTimes(1);
  });

  it.each(["version", "fingerprint"] as const)("a refreshed %s clears acceptance before another submit", async (field) => {
    api.getInboundAddress.mockResolvedValue(OFF);
    const session = await renderSessionCard();
    await agree();
    expect(screen.getByRole("button", { name: ENABLE }).matches(":disabled")).toBe(false);
    await act(async () => { session.qc.setQueryData(["inbound-address", demoMe.id], { ...OFF, processor_policy: { ...POLICY, [field]: field === "version" ? "v2" : "b".repeat(64) } }); });
    await waitFor(() => expect((screen.getByRole("checkbox", { name: CHECKBOX }) as HTMLInputElement).checked).toBe(false));
    expect(screen.getByRole("button", { name: ENABLE }).matches(":disabled")).toBe(true);
    expect(api.updateInboundAddress).not.toHaveBeenCalled();
  });

  it("a late mutation cannot restore a retired policy or forwarding address", async () => {
    const { pending, mutation } = pendingAction("enable");
    const session = await renderSessionCard();
    await startAction("enable");
    await waitFor(() => expect(mutation).toHaveBeenCalledOnce());
    const next = { ...OFF, processor_policy: { ...POLICY, fingerprint: "b".repeat(64) } };
    api.getInboundAddress.mockResolvedValue(next);
    await act(async () => { session.qc.setQueryData(["inbound-address", demoMe.id], next); });
    await settle(session.qc, pending);
    expect(screen.queryByText(LATE_A_ADDRESS.address)).toBeNull();
    await waitFor(() => expect((screen.getByRole("checkbox", { name: CHECKBOX }) as HTMLInputElement).checked).toBe(false));
  });

  it("recovers a lost rotate response by GET without replaying and explains the new address", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.updateInboundAddress.mockRejectedValue(new NetworkError());
    renderCard();
    await screen.findByText(ON.address);
    api.getInboundAddress.mockResolvedValue({ ...ON, address_id: "address-b", address: "new@example.test" });
    await startAction("rotate");
    expect(await screen.findByText("new@example.test")).toBeTruthy();
    expect(screen.getByText("Your forwarding address has changed. Update any forwarding rules to use your new address.")).toBeTruthy();
    expect(api.updateInboundAddress).toHaveBeenCalledTimes(1);
    expect(api.getInboundAddress).toHaveBeenCalledTimes(2);
  });

  it("shows each sender's actual confirmation instructions", async () => {
    api.getInboundAddress.mockResolvedValue(ON);
    api.listTrustedSenders.mockResolvedValue([
      { id: "1", address: "maya+lab@example.test", origin: "own", confirmed: false },
      { id: "2", address: "confirmed@example.test", origin: "own", confirmed: true },
      { id: "3", address: "accepted@example.test", origin: "accepted", confirmed: false },
    ]);
    renderCard();
    expect(await screen.findByText("Check maya+lab@example.test for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval.")).toBeTruthy();
    expect(screen.getByText("Emails from this confirmed address can be processed automatically when sender checks pass.")).toBeTruthy();
    expect(screen.getByText("You chose to accept this sender. Emails can be processed automatically when sender checks pass.")).toBeTruthy();
  });
});

it("uses the operator disclosure and generic consent for a self-hosted route", async () => {
  api.getInboundAddress.mockResolvedValue({ ...OFF, processor_policy: { ...POLICY, processor: "operator-imap", processing_region: "eu", retention_days: 0, disclosure: "Operator mail policy" } });
  renderCard();
  expect(await screen.findByText("Operator mail policy")).toBeTruthy();
  expect(screen.getByRole("checkbox", { name: "I agree to the email processing described above, including health information." })).toBeTruthy();
  expect(screen.queryByText(POLICY.disclosure)).toBeNull();
});
