import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import QRCode from "qrcode";
import { formatDateTime, setUserFormatPreferences, clearUserFormatPreferences } from "@/lib/utils";
import { useEffect } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { FORM_WRITE_TIMEOUT_MS, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import type { Connection } from "@/lib/types";
import { ConnectionsPage } from "./ConnectionsPage";

const state = vi.hoisted(() => ({ canManage: true, breakGlassUnmounts: 0, familyId: "family-1", userId: "user-1", epoch: 1, scan: "", camera: false, lateScan: null as null | ((raw: string) => void) }));

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: state.familyId } }),
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: state.userId ? { id: state.userId } : null }) }));
vi.mock("@/lib/featureFlags", () => ({ useFeatureFlags: () => () => true }));
vi.mock("@/lib/roles", () => ({
  useUnitRole: () => ({ canManage: state.canManage, canEdit: true }),
}));
// Stand-ins for the per-connection card and emergency panel: the real BreakGlassPanel keeps a
// one-time emergency link only in component state, so unmounting it loses that link.
vi.mock("@/components/ConnectionCard", () => ({
  ConnectionCard: ({ connection }: { connection: Connection }) => (
    <div data-testid={`card-${connection.id}`}>{connection.other_family_name}</div>
  ),
}));
vi.mock("@/components/BreakGlassPanel", () => ({
  BreakGlassPanel: ({ connection }: { connection: Connection }) => {
    useEffect(
      () => () => {
        state.breakGlassUnmounts += 1;
      },
      [],
    );
    return <div data-testid={`break-glass-${connection.id}`} />;
  },
}));
vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error { constructor(public status: number, message: string, public detail?: unknown, public isApiResponse = false, public requestId?: string, public retryAfterSeconds?: number, public retryDeadlineEpochSeconds?: number) { super(message); } },
  sessionEpoch: () => state.epoch,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  api: {
    connectionCodeStatus: vi.fn(),
    createConnectionCode: vi.fn(),
    deleteConnectionCode: vi.fn(),
    listConnections: vi.fn(),
    listMembers: vi.fn(),
    listBreakGlassRequests: vi.fn(),
    requestConnection: vi.fn(),
    vetoBreakGlassRequest: vi.fn(),
  },
}));
vi.mock("@/components/ConnectedFamilyCard", () => ({ ConnectedFamilyCard: () => null }));
vi.mock("@/components/UnitSwitcher", () => ({ UnitSwitcher: () => null }));
vi.mock("@/components/ScanQrDialog", async () => {
  const actual = await vi.importActual<typeof import("@/components/ScanQrDialog")>("@/components/ScanQrDialog");
  return { ScanQrDialog: (props: React.ComponentProps<typeof actual.ScanQrDialog>) => {
    state.lateScan = props.onResult;
    return state.camera ? <actual.ScanQrDialog {...props} /> : <button onClick={() => props.onResult(state.scan)}>Scan QR</button>;
  } };
});
vi.mock("qrcode", () => ({ default: { toDataURL: vi.fn().mockResolvedValue("data:image/png;base64,cXI=") } }));

const accepted: Connection = {
  id: "c1",
  created_at: "2026-09-01T10:00:00Z",
  direction: "outgoing",
  other_family_id: "family-2",
  other_family_name: "Smith family",
  relationship_label: null,
  status: "accepted",
};

let view: ReturnType<typeof render>;
function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ConnectionsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}

beforeEach(() => {
  state.canManage = true;
  state.familyId = "family-1"; state.userId = "user-1"; state.epoch = 1; state.camera = false;
  vi.mocked(api.connectionCodeStatus).mockReset().mockResolvedValue({ exists: false });
  vi.mocked(api.createConnectionCode).mockReset().mockResolvedValue({ code: CODE, expires_at: EXPIRY });
  vi.mocked(api.deleteConnectionCode).mockReset().mockResolvedValue(undefined);
  vi.mocked(api.requestConnection).mockReset().mockResolvedValue(accepted);
  state.breakGlassUnmounts = 0;
  vi.mocked(api.listConnections).mockReset().mockResolvedValue([]);
  vi.mocked(api.listMembers).mockReset().mockResolvedValue([]);
  vi.mocked(api.listBreakGlassRequests).mockReset().mockResolvedValue([]);
});

describe("ConnectionsPage", () => {
  it("shows what connecting shares before the Send request button", async () => {
    mount();
    const send = await screen.findByRole("button", { name: /send request/i });
    const note = screen.getByRole("note");
    expect(note.textContent).toMatch(/^Connecting shares no health records\./);
    expect(note.compareDocumentPosition(send) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  // Everyone in the family is covered by what a connection exposes, so everyone sees it — not
  // only the owner/admin who can send the request.
  it("shows what connecting shares to someone who can't send requests", async () => {
    state.canManage = false;
    mount();
    expect(await screen.findByText("Only a family admin can send connection requests.")).toBeTruthy();
    expect(screen.getByRole("note").textContent).toMatch(/^Connecting shares no health records\./);
    expect(screen.queryByRole("button", { name: /send request/i })).toBeNull();
  });

  it("says the connections couldn't load instead of showing none, and retries", async () => {
    const user = userEvent.setup();
    vi.mocked(api.listConnections)
      .mockReset()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue([]);
    mount();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load your connections/);
    expect(alert.textContent).toMatch(
      /We couldn['’]t fetch your connections or any requests waiting for you just now\./,
    );
    expect(screen.queryByText("No connections yet")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(api.listConnections).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("No connections yet")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  // A realtime event or a reconnect resync refetches in the background, and the app never
  // retries. A failed refresh must say so WITHOUT unmounting the cards it already shows:
  // an unopened one-time emergency link lives only in the BreakGlassPanel's state.
  it("keeps the connections it already shows when a refresh fails", async () => {
    const user = userEvent.setup();
    vi.mocked(api.listConnections)
      .mockReset()
      .mockResolvedValueOnce([accepted])
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue([accepted]);
    const qc = mount();
    expect(await screen.findByTestId("card-c1")).toBeTruthy();
    expect(screen.getByTestId("break-glass-c1")).toBeTruthy();

    await act(() => qc.invalidateQueries({ queryKey: ["connections", "family-1"] }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load your connections/);
    expect(screen.getByTestId("card-c1")).toBeTruthy();
    expect(screen.getByTestId("break-glass-c1")).toBeTruthy();
    expect(state.breakGlassUnmounts).toBe(0);
    expect(screen.queryByText("No connections yet")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(api.listConnections).toHaveBeenCalledTimes(3);
    expect(state.breakGlassUnmounts).toBe(0);
  });

  // A family with no connections refetches when its first request arrives (a realtime event).
  // An empty list loaded earlier is still a list, so a failed refresh must not leave
  // "No connections yet" on screen under the error.
  it("says the connections couldn't load when a refresh of an empty list fails", async () => {
    const user = userEvent.setup();
    vi.mocked(api.listConnections)
      .mockReset()
      .mockResolvedValueOnce([])
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue([]);
    const qc = mount();
    expect(await screen.findByText("No connections yet")).toBeTruthy();

    await act(() => qc.invalidateQueries({ queryKey: ["connections", "family-1"] }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load your connections/);
    expect(screen.queryByText("No connections yet")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("No connections yet")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(api.listConnections).toHaveBeenCalledTimes(3);
  });

  // Pending requests auto-release at their deadline unless declined — a failed read must not
  // look like "nothing to decline".
  it("says emergency access requests couldn't be checked instead of hiding them", async () => {
    const user = userEvent.setup();
    vi.mocked(api.listBreakGlassRequests)
      .mockReset()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue([]);
    mount();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t check for emergency-access requests\./);
    expect(alert.textContent).toMatch(
      /If one is open, its veto window is still running\./,
    );
    expect(screen.getByText("Emergency access requests")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(api.listBreakGlassRequests).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  // With nothing cached, a retrying query goes back to pending with no error, so the section must
  // not vanish while Try again runs (for up to the request timeout).
  it("keeps saying emergency requests couldn't be checked while Try again runs", async () => {
    const user = userEvent.setup();
    let settle!: (v: []) => void;
    vi.mocked(api.listBreakGlassRequests)
      .mockReset()
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(new Promise((r) => (settle = r)));
    mount();
    await screen.findByRole("alert");

    await user.click(screen.getByRole("button", { name: /Try again/ }));
    await waitFor(() => expect(api.listBreakGlassRequests).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("alert").textContent).toMatch(
      /Couldn['’]t check for emergency-access requests\./,
    );
    await act(async () => settle([]));
    await waitFor(() => expect(screen.queryByText("Emergency access requests")).toBeNull());
  });

  // Offline, TanStack PAUSES the retry (no error, isFetching false) instead of running it.
  it("keeps saying emergency requests couldn't be checked when Try again is paused offline", async () => {
    const user = userEvent.setup();
    vi.mocked(api.listBreakGlassRequests).mockReset().mockRejectedValue(new Error("offline"));
    mount();
    await screen.findByRole("alert");
    try {
      act(() => onlineManager.setOnline(false));
      await user.click(screen.getByRole("button", { name: /Try again/ }));
      await act(async () => {
        await new Promise((r) => setTimeout(r, 30));
      });
      expect(screen.getByRole("alert").textContent).toMatch(
        /Couldn['’]t check for emergency-access requests\./,
      );
    } finally {
      act(() => onlineManager.setOnline(true));
    }
  });
});


const CODE = "DC1-0123-4567-89AB-CDEF-GHJK";
const EXPIRY = "2099-10-25T01:30:00Z";
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe("one-response discovery", () => {
  it("does not mint on load or show discovery to nonadmins", async () => {
    state.canManage = false;
    mount();
    await screen.findByText("Only a family admin can send connection requests.");
    expect(api.connectionCodeStatus).not.toHaveBeenCalled();
    expect(api.createConnectionCode).not.toHaveBeenCalled();
    expect(screen.queryByText("Your connection code")).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy code" })).toBeNull();
  });
  it("reads metadata only until Create, then shows selectable code, expiry and named QR", async () => {
    const qc = mount();
    await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledWith("family-1"));
    expect(api.createConnectionCode).not.toHaveBeenCalled();
    await clickCreate();
    expect(await screen.findByText(CODE)).toBeTruthy();
    expect(screen.getByText(/^Expires /)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Copy code" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Show QR/ }));
    expect(await screen.findByRole("img", { name: "Your family's pairing QR code" })).toBeTruthy();
    expect(JSON.stringify(qc.getQueryCache().getAll().map(q => q.state))).not.toContain(CODE);
    expect(JSON.stringify(qc.getMutationCache().getAll().map(m => m.state))).not.toContain(CODE);
    expect(JSON.stringify(localStorage)).not.toContain(CODE);
    expect(JSON.stringify(sessionStorage)).not.toContain(CODE);
    expect(location.href).not.toContain(CODE);
  });
  it("revisits with metadata and no raw code", async () => {
    vi.mocked(api.connectionCodeStatus).mockResolvedValue({ exists: true, expires_at: EXPIRY });
    mount();
    expect(await screen.findByText("Create a new code to share. Earlier codes will stop working.")).toBeTruthy();
    expect(screen.queryByText(CODE)).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy code" })).toBeNull();
  });
  it.each([false, true])("typing and scanning canonicalize identically (scan=%s)", async scan => {
    mount();
    const raw = "dc1 oI23 4567 89ab cdef ghjk";
    if (scan) { state.scan = raw; fireEvent.click(await screen.findByRole("button", { name: "Scan QR" })); }
    else {
      fireEvent.change(await screen.findByLabelText("Connection code"), { target: { value: raw } });
      fireEvent.click(screen.getByRole("button", { name: /send request/i }));
    }
    await waitFor(() => expect(api.requestConnection).toHaveBeenCalledWith("family-1", CODE, undefined, { stepUp: undefined }));
  });
  it.each(["11111111-2222-3333-4444-555555555555", "https://example.test/" + CODE])("invalid entry or scan never submits %s", async raw => {
    mount();
    fireEvent.change(await screen.findByLabelText("Connection code"), { target: { value: raw } });
    fireEvent.click(screen.getByRole("button", { name: /send request/i }));
    state.scan = raw; fireEvent.click(screen.getByRole("button", { name: "Scan QR" }));
    expect(api.requestConnection).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toBeTruthy();
  });
  it.each(["family", "account", "role", "epoch", "lock", "unmount"])("discards late mint after %s", async boundary => {
    let settle!: (value: { code: string; expires_at: string }) => void;
    vi.mocked(api.createConnectionCode).mockReturnValue(new Promise(r => { settle = r; }));
    mount();
    await clickCreate();
    if (boundary === "family") state.familyId = "family-2";
    if (boundary === "account") state.userId = "user-2";
    if (boundary === "role") state.canManage = false;
    if (boundary === "epoch") state.epoch++;
    if (boundary === "lock") act(() => window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)));
    else if (boundary === "unmount") view.unmount();
    else view.rerender(<QueryClientProvider client={new QueryClient()}><MemoryRouter><ConnectionsPage /></MemoryRouter></QueryClientProvider>);
    await act(async () => settle({ code: CODE, expires_at: EXPIRY }));
    expect(screen.queryByText(CODE)).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy code" })).toBeNull();
  });
  it("unknown mint reads metadata and offers replacement without repeating mint", async () => {
    vi.mocked(api.createConnectionCode).mockRejectedValue(new Error("lost response"));
    mount();
    await clickCreate();
    expect(await screen.findByText("The code may have been created, but could not be shown. Create a new code to share; the earlier code will stop working.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Replace code" })).toBeTruthy();
    expect(api.createConnectionCode).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(2));
  });
  it.each(["Replace code", "Stop sharing this code"])("confirms %s and keeps accepted connections", async action => {
    vi.mocked(api.listConnections).mockResolvedValue([accepted]);
    mount();
    await clickCreate();
    await screen.findByText(CODE);
    fireEvent.click(screen.getByRole("button", { name: action }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain("immediately. Existing connections and requests stay in place.");
    expect(api.deleteConnectionCode).not.toHaveBeenCalled();
    fireEvent.click(Array.from(dialog.querySelectorAll("button")).find(b => b.textContent === action)!);
    await waitFor(() => expect(action === "Replace code" ? api.createConnectionCode : api.deleteConnectionCode).toHaveBeenCalledTimes(action === "Replace code" ? 2 : 1));
    expect(screen.getByTestId("card-c1")).toBeTruthy();
    if (action.startsWith("Stop")) await waitFor(() => expect(screen.queryByText(CODE)).toBeNull());
  });
  it.each([429, 503, 410])("a %s refusal retains the code and session", async status => {
    mount(); await clickCreate();
    await screen.findByText(CODE);
    vi.mocked(api.requestConnection).mockRejectedValue(new ApiError(status, "Wait before trying again.", { code: "security_store_unavailable", message: "Wait before trying again." }, true));
    fireEvent.change(screen.getByLabelText("Connection code"), { target: { value: CODE } });
    fireEvent.click(screen.getByRole("button", { name: /send request/i }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain(status === 410 ? "Update DossierMD" : "Wait before trying again.");
    expect(screen.getByText(CODE)).toBeTruthy(); expect(state.epoch).toBe(1);
  });
});

describe("connection-code outcome reconciliation", () => {
  const admission = { code: "security_store_unavailable", message: "Connection checks are temporarily unavailable." };
  const uncertain503s = [
    new ApiError(503, "Proxy unavailable"),
    new ApiError(503, "Proxy unavailable", admission, false),
    new ApiError(503, "Service unavailable", undefined, true),
    new ApiError(503, "Appliance unavailable", { code: "upstream_failed", message: "Unavailable" }, true),
  ];
  it.each(uncertain503s)("a non-admission 503 on Create refreshes metadata before another action (%j)", async failure => {
    let settle!: (value: { exists: boolean }) => void;
    mount();
    await waitFor(() => expect(screen.getByRole("button", { name: "Create code" }).hasAttribute("disabled")).toBe(false));
    vi.mocked(api.connectionCodeStatus).mockReturnValue(new Promise(r => { settle = r; }));
    vi.mocked(api.createConnectionCode).mockRejectedValue(failure);
    await clickCreate();
    expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
    await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("button", { name: "Replace code" }).hasAttribute("disabled")).toBe(true);
    expect(screen.getByRole("button", { name: "Stop sharing this code" }).hasAttribute("disabled")).toBe(true);
    await act(async () => settle({ exists: true }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Replace code" }).hasAttribute("disabled")).toBe(false));
    expect(api.createConnectionCode).toHaveBeenCalledTimes(1);
  });
  it("a proxy 503 after Replace clears the retired code and QR", async () => {
    mount(); await clickCreate(); await screen.findByText(CODE);
    fireEvent.click(screen.getByRole("button", { name: /Show QR/ }));
    await screen.findByRole("img", { name: "Your family's pairing QR code" });
    vi.mocked(api.createConnectionCode).mockRejectedValue(new ApiError(503, "Proxy unavailable"));
    vi.mocked(api.connectionCodeStatus).mockResolvedValue({ exists: true, expires_at: EXPIRY });
    await confirmCodeAction("Replace code");
    expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
    expect(screen.queryByText(CODE)).toBeNull();
    expect(screen.queryByRole("img", { name: "Your family's pairing QR code" })).toBeNull();
    expect(api.createConnectionCode).toHaveBeenCalledTimes(2);
  });
  it("only a typed JSON admission refusal retains the displayed code without reconciliation", async () => {
    mount(); await clickCreate(); await screen.findByText(CODE);
    await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(2));
    vi.mocked(api.createConnectionCode).mockRejectedValue(new ApiError(503, admission.message, admission, true));
    await confirmCodeAction("Replace code");
    expect(await screen.findByText(admission.message)).toBeTruthy();
    expect(screen.getByText(CODE)).toBeTruthy();
    expect(api.connectionCodeStatus).toHaveBeenCalledTimes(2);
    expect(state.epoch).toBe(1);
  });
  it.each([new Error("lost DELETE response"), new Error("The request timed out"), new ApiError(503, "Proxy unavailable")])("an uncertain Stop reconciles metadata and hides authority (%j)", async failure => {
    mount(); await clickCreate(); await screen.findByText(CODE);
    await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(2));
    let settle!: (value: { exists: boolean }) => void;
    vi.mocked(api.connectionCodeStatus).mockReturnValue(new Promise(r => { settle = r; }));
    vi.mocked(api.deleteConnectionCode).mockRejectedValue(failure);
    await confirmCodeAction("Stop sharing this code");
    expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
    expect(screen.queryByText(CODE)).toBeNull();
    await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(3));
    expect(screen.getByRole("button", { name: "Create code" }).hasAttribute("disabled")).toBe(true);
    await act(async () => settle({ exists: false }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Create code" }).hasAttribute("disabled")).toBe(false));
    expect(screen.queryByRole("button", { name: "Stop sharing this code" })).toBeNull();
    expect(api.deleteConnectionCode).toHaveBeenCalledTimes(1);
  });
  it("an uncertain Stop whose metadata still exists offers replacement with no redisplayed code", async () => {
    mount(); await clickCreate(); await screen.findByText(CODE);
    await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(2));
    vi.mocked(api.connectionCodeStatus).mockResolvedValue({ exists: true, expires_at: EXPIRY });
    vi.mocked(api.deleteConnectionCode).mockRejectedValue(new Error("lost DELETE response"));
    await confirmCodeAction("Stop sharing this code");
    expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
    await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(screen.getByRole("button", { name: "Replace code" }).hasAttribute("disabled")).toBe(false));
    expect(screen.queryByText(CODE)).toBeNull();
    expect(screen.getByText("Create a new code to share. Earlier codes will stop working.")).toBeTruthy();
    expect(api.deleteConnectionCode).toHaveBeenCalledTimes(1);
  });
  it("a Stop hitting the real request deadline refreshes metadata before enabling Create", async () => {
    const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
    mount(); await clickCreate(); await screen.findByText(CODE);
    await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(2));
    const deadline = new AbortController();
    const timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValue(deadline.signal);
    const fetch = vi.fn((_url: string, options?: RequestInit) => new Promise<Response>((_, reject) => {
      options?.signal?.addEventListener("abort", () => reject(new DOMException("deadline", "TimeoutError")), { once: true });
    }));
    vi.stubGlobal("fetch", fetch);
    try {
      vi.mocked(api.deleteConnectionCode).mockImplementationOnce(actual.api.deleteConnectionCode);
      vi.mocked(api.connectionCodeStatus).mockResolvedValue({ exists: false });
      await confirmCodeAction("Stop sharing this code");
      await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
      expect(timeout).toHaveBeenCalledWith(FORM_WRITE_TIMEOUT_MS);
      await act(async () => deadline.abort());
      expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
      await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(3));
      await waitFor(() => expect(screen.getByRole("button", { name: "Create code" }).hasAttribute("disabled")).toBe(false));
      expect(screen.queryByText(CODE)).toBeNull();
      expect(api.deleteConnectionCode).toHaveBeenCalledTimes(1);
    } finally { deadline.abort(); timeout.mockRestore(); vi.unstubAllGlobals(); }
  });
  it("keeps code actions disabled after an unreadable reconciliation until Retry succeeds", async () => {
    vi.mocked(api.createConnectionCode).mockRejectedValue(new ApiError(503, "Proxy unavailable"));
    mount();
    await waitFor(() => expect(screen.getByRole("button", { name: "Create code" }).hasAttribute("disabled")).toBe(false));
    vi.mocked(api.connectionCodeStatus).mockRejectedValue(new Error("lost metadata"));
    await clickCreate();
    await screen.findByText(UNCONFIRMED_WRITE_MESSAGE);
    await screen.findByText("Couldn't check your connection code");
    expect(screen.getByRole("button", { name: "Replace code" }).hasAttribute("disabled")).toBe(true);
    vi.mocked(api.connectionCodeStatus).mockResolvedValue({ exists: true });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Replace code" }).hasAttribute("disabled")).toBe(false));
  });
  it("a proxy 503 on Send request uses the shared unknown-outcome copy", async () => {
    vi.mocked(api.requestConnection).mockRejectedValue(new ApiError(503, "Proxy unavailable"));
    mount();
    fireEvent.change(await screen.findByLabelText("Connection code"), { target: { value: CODE } });
    fireEvent.click(screen.getByRole("button", { name: /send request/i }));
    expect((await screen.findByRole("alert")).textContent).toContain(UNCONFIRMED_WRITE_MESSAGE);
    expect(api.requestConnection).toHaveBeenCalledTimes(1);
  });
});

async function confirmCodeAction(action: string) {
  fireEvent.click(screen.getByRole("button", { name: action }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(Array.from(dialog.querySelectorAll("button")).find(b => b.textContent === action)!);
}

async function clickCreate() {
  const button = await screen.findByRole("button", { name: "Create code" });
  await waitFor(() => expect(button.hasAttribute("disabled")).toBe(false));
  fireEvent.click(button);
}


describe("disclosure lifetime and camera alternatives", () => {
  it("drops the code and QR at expiry", async () => {
    vi.mocked(api.createConnectionCode).mockResolvedValue({ code: CODE, expires_at: new Date(Date.now() + 500).toISOString() });
    mount(); await clickCreate(); await screen.findByText(CODE);
    await waitFor(() => expect(screen.queryByText(CODE)).toBeNull(), { timeout: 2000 });
    expect(screen.queryByRole("button", { name: "Copy code" })).toBeNull();
  });
  it("does not clear the code on routine metadata refetch", async () => {
    const qc = mount(); await clickCreate(); await screen.findByText(CODE);
    await act(() => qc.invalidateQueries({ queryKey: ["connection-code", "family-1"] }));
    expect(screen.getByText(CODE)).toBeTruthy();
    expect(api.createConnectionCode).toHaveBeenCalledTimes(1);
  });
  it("discards a QR render which resolves after lock", async () => {
    let resolve!: (value: string) => void;
    vi.mocked(QRCode.toDataURL).mockImplementationOnce(() => new Promise<string>(r => { resolve = r; }) as never);
    mount(); await clickCreate(); await screen.findByText(CODE);
    fireEvent.click(screen.getByRole("button", { name: /Show QR/ }));
    act(() => window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)));
    await act(async () => resolve("data:image/png;base64,bGF0ZQ=="));
    expect(screen.queryByRole("img", { name: "Your family's pairing QR code" })).toBeNull();
  });
  it.each([["Europe/London", "01:30"], ["Asia/Kathmandu", "07:15"]])("expiry honors configured date and time in %s", async (zone, time) => {
    setUserFormatPreferences({ timezone: zone, date_style: "dmy", time_style: "h24" });
    // Keep the historical DST fixture visible while exercising the real formatter.
    const now = vi.spyOn(Date, "now").mockReturnValue(new Date("2026-10-19T00:00:00Z").getTime());
    try {
      vi.mocked(api.createConnectionCode).mockResolvedValue({ code: CODE, expires_at: "2026-10-25T01:30:00Z" });
      mount(); await clickCreate(); await screen.findByText(CODE);
      expect(screen.getByText("Expires " + formatDateTime("2026-10-25T01:30:00Z")).textContent).toContain(time);
      expect(screen.getByText(/^Expires /).textContent).toContain("25/10/2026");
    } finally { now.mockRestore(); act(() => clearUserFormatPreferences()); }
  });
  it("updates a displayed code expiry when account formatting changes", async () => {
    setUserFormatPreferences({ timezone: "Europe/London", date_style: "dmy", time_style: "h24" });
    const now = vi.spyOn(Date, "now").mockReturnValue(new Date("2026-10-19T00:00:00Z").getTime());
    try {
      vi.mocked(api.createConnectionCode).mockResolvedValue({ code: CODE, expires_at: "2026-10-25T01:30:00Z" });
      mount(); await clickCreate(); await screen.findByText(CODE);
      expect(screen.getByText(/^Expires /).textContent).toContain("25/10/2026");
      act(() => setUserFormatPreferences({ timezone: "Asia/Kathmandu", date_style: "ymd", time_style: "h24" }));
      expect(screen.getByText(/^Expires /).textContent).toContain("2026-10-25");
      expect(screen.getByText(/^Expires /).textContent).toContain("07:15");
      expect(api.createConnectionCode).toHaveBeenCalledTimes(1);
    } finally { now.mockRestore(); act(() => clearUserFormatPreferences()); }
  });
  it.each(["unavailable", "denied"])("camera %s keeps a labeled type/paste alternative", async reason => {
    state.camera = true;
    const original = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
    Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: reason === "unavailable" ? undefined : { getUserMedia: vi.fn().mockRejectedValue(new Error("denied")) } });
    try {
      mount(); fireEvent.click(await screen.findByRole("button", { name: "Scan QR" }));
      await screen.findByRole("dialog", { name: "Scan a connection QR" });
      fireEvent.click(await screen.findByRole("button", { name: "Type or paste code" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      fireEvent.change(screen.getByLabelText("Connection code"), { target: { value: CODE } });
      fireEvent.click(screen.getByRole("button", { name: /send request/i }));
      await waitFor(() => expect(api.requestConnection).toHaveBeenCalledWith("family-1", CODE, undefined, { stepUp: undefined }));
    } finally { if (original) Object.defineProperty(navigator, "mediaDevices", original); else Reflect.deleteProperty(navigator, "mediaDevices"); }
  });
});

it("an old scanner callback cannot dispatch after local authority is cleared", async () => {
  mount(); await screen.findByRole("button", { name: "Scan QR" });
  const previous = state.lateScan!;
  act(() => window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)));
  await act(async () => previous(CODE));
  expect(api.requestConnection).not.toHaveBeenCalled();
});

it("hides discovery and stops metadata reads when the signed-in user leaves", async () => {
  const qc = mount();
  await waitFor(() => expect(api.connectionCodeStatus).toHaveBeenCalledTimes(1));
  state.userId = "";
  view.rerender(<QueryClientProvider client={qc}><MemoryRouter><ConnectionsPage /></MemoryRouter></QueryClientProvider>);
  expect(screen.queryByText("Your connection code")).toBeNull();
  expect(api.connectionCodeStatus).toHaveBeenCalledTimes(1);
});

it("a lost request response reports an unknown outcome without replaying it", async () => {
  vi.mocked(api.requestConnection).mockRejectedValue(new Error("lost reply"));
  mount();
  fireEvent.change(await screen.findByLabelText("Connection code"), { target: { value: CODE } });
  fireEvent.click(screen.getByRole("button", { name: /send request/i }));
  expect((await screen.findByRole("alert")).textContent).toContain("we can't tell whether this went through");
  expect(api.requestConnection).toHaveBeenCalledTimes(1);
});
