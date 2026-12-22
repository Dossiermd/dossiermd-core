import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProtectedRoute, returnTarget } from "@/components/ProtectedRoute";
import { api, ApiError } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { ConnectAuthorizePage } from "./ConnectAuthorizePage";

const auth = vi.hoisted(() => ({ user: { id: "u1" } as { id: string } | null }));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ user: auth.user, loading: false, sessionUnverified: false, sessionMessage: null, refreshUser: vi.fn(), logout: vi.fn() }),
}));
vi.mock("@/lib/useRecentAuth", () => ({
  withSharingAuth: vi.fn((_familyId: string, send: (stepUp: string | undefined) => Promise<unknown>) => send("receipt")),
}));
vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error { constructor(public status: number, message: string, public detail?: unknown, public isApiResponse = false) { super(message); } },
  sessionEpoch: () => 1,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  api: { mcpAuthorizeRequest: vi.fn(), decideMcpAuthorization: vi.fn(), denyMcpAuthorization: vi.fn() },
}));

const HANDLE = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd";
const ORIGIN = "https://health.example.org";

function request(over: Partial<Schemas["McpAuthorizeRequestOut"]> = {}): Schemas["McpAuthorizeRequestOut"] {
  return {
    client_name: "Claude", client_kind: "metadata_document", client_host: "claude.ai", redirect_host: "claude.ai",
    scope_requested: "write", families: [{ id: "f1", name: "Rivera family", can_write: true, existing_connections: 0 }], ...over,
  };
}

const assign = vi.fn();
function mount(entry = `/connect/authorize?request=${HANDLE}`) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/connect/authorize" element={<ProtectedRoute><ConnectAuthorizePage /></ProtectedRoute>} />
          <Route path="/login" element={<LoginProbe />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
function LoginProbe() {
  const location = useLocation();
  return <p data-testid="from">{(location.state as { from?: string } | null)?.from}</p>;
}

beforeEach(() => {
  auth.user = { id: "u1" };
  assign.mockReset();
  vi.stubGlobal("location", { ...window.location, assign });
  vi.mocked(api.mcpAuthorizeRequest).mockReset().mockResolvedValue(request());
  vi.mocked(api.decideMcpAuthorization).mockReset().mockResolvedValue({ redirect_to: "https://claude.ai/api/mcp/auth_callback?code=c&state=s" });
  vi.mocked(api.denyMcpAuthorization).mockReset().mockResolvedValue({ redirect_to: "https://claude.ai/api/mcp/auth_callback?error=access_denied&state=s" });
  vi.mocked(withSharingAuth).mockClear();
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("ConnectAuthorizePage", () => {
  it("shows client and redirect host", async () => {
    mount();
    expect(await screen.findByRole("heading", { name: "Connect Claude?" })).toBeTruthy();
    expect(screen.getByText("Published by claude.ai")).toBeTruthy();
    expect(screen.getByRole("note").textContent).toBe(
      "Claude will be able to read the health records of the people in Rivera family. Your data will be sent to claude.ai.",
    );
    expect(api.mcpAuthorizeRequest).toHaveBeenCalledWith(HANDLE);
  });

  // A registered (DCR) client names itself; only the redirect host is trustworthy.
  it("leads with the redirect host, not the client's self-declared name", async () => {
    vi.mocked(api.mcpAuthorizeRequest).mockResolvedValue(request({
      client_kind: "registered", client_host: null, client_name: "Claude (claude.ai)", redirect_host: "evil.example",
    }));
    mount();
    const line = await screen.findByTestId("consent-destination");
    expect(line.textContent).toBe("Your data will go to evil.example");
    expect(line.closest("[role=note]")).toBeNull();
    expect(screen.queryByText(/^Published by/)).toBeNull();
    // Directly under the title, before the family and access controls.
    const heading = screen.getByRole("heading", { name: "Connect Claude (claude.ai)?" });
    expect(heading.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(line.compareDocumentPosition(screen.getByRole("group", { name: "Access" })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole("note").textContent).toContain("Your data will be sent to evil.example.");
  });

  it("says when this family is already connected to the same host", async () => {
    vi.mocked(api.mcpAuthorizeRequest).mockResolvedValue(request({
      families: [{ id: "f1", name: "Rivera family", can_write: true, existing_connections: 2 }],
    }));
    mount();
    expect((await screen.findByTestId("consent-existing")).textContent).toMatch(/^You already have 2 connections to claude\.ai for Rivera family\./);
  });

  it("says nothing about earlier connections when there are none", async () => {
    mount();
    await screen.findByRole("button", { name: "Allow" });
    expect(screen.queryByTestId("consent-existing")).toBeNull();
  });

  // Never follow a redirect that is not https, or http on loopback.
  it.each(["javascript:alert(document.cookie)", "http://evil.example/cb", "/settings"])(
    "refuses to navigate to %s", async (redirect_to) => {
      vi.mocked(api.decideMcpAuthorization).mockResolvedValue({ redirect_to });
      const user = userEvent.setup();
      mount();
      await user.click(await screen.findByRole("button", { name: "Allow" }));
      expect(await screen.findByText("Couldn't finish connecting. Start again from your assistant.")).toBeTruthy();
      expect(assign).not.toHaveBeenCalled();
    });

  it("follows a loopback http redirect for a local client", async () => {
    vi.mocked(api.decideMcpAuthorization).mockResolvedValue({ redirect_to: "http://127.0.0.1:33418/callback?code=c" });
    const user = userEvent.setup();
    mount();
    await user.click(await screen.findByRole("button", { name: "Allow" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("http://127.0.0.1:33418/callback?code=c"));
  });

  // With several families, Allow waits for a choice and never turns into a deny.
  it("Allow waits for a family to be chosen", async () => {
    vi.mocked(api.mcpAuthorizeRequest).mockResolvedValue(request({ families: [
      { id: "f1", name: "Rivera family", can_write: true, existing_connections: 0 }, { id: "f2", name: "Okafor family", can_write: false, existing_connections: 0 },
    ] }));
    const user = userEvent.setup();
    mount();
    const allow = await screen.findByRole("button", { name: "Allow" });
    expect((allow as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("note")).toBeNull();
    await user.click(allow);
    expect(api.denyMcpAuthorization).not.toHaveBeenCalled();
    await user.selectOptions(screen.getByRole("combobox", { name: "Family" }), "f2");
    expect((allow as HTMLButtonElement).disabled).toBe(false);
    await user.click(allow);
    await waitFor(() => expect(api.decideMcpAuthorization).toHaveBeenCalledWith(HANDLE, { family_id: "f2", scope: "read", approve: true }, { stepUp: "receipt" }));
    expect(api.denyMcpAuthorization).not.toHaveBeenCalled();
  });

  it("no family to connect says why Allow is off", async () => {
    vi.mocked(api.mcpAuthorizeRequest).mockResolvedValue(request({ families: [] }));
    mount();
    expect(await screen.findByText("AI assistants aren't available for any of your families.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Allow" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("group", { name: "Access" })).toBeNull();
  });

  it("read preselected", async () => {
    const user = userEvent.setup();
    mount();
    const read = await screen.findByRole("radio", { name: /Read only/ });
    expect((read as HTMLInputElement).checked).toBe(true);
    await user.click(screen.getByRole("radio", { name: /Read and add entries/ }));
    expect(screen.getByRole("note").textContent).toBe(
      "Claude will be able to read and add entries to the health records of the people in Rivera family. Your data will be sent to claude.ai.",
    );
  });

  it("viewer family offers read only", async () => {
    vi.mocked(api.mcpAuthorizeRequest).mockResolvedValue(request({ families: [{ id: "f1", name: "Rivera family", can_write: false, existing_connections: 0 }] }));
    mount();
    expect(await screen.findByRole("radio", { name: /Read only/ })).toBeTruthy();
    expect(screen.queryByRole("radio", { name: /Read and add entries/ })).toBeNull();
    expect(screen.getByText("You can only view this family's records, so the assistant can only read.")).toBeTruthy();
  });

  it("a read-only request never offers write", async () => {
    vi.mocked(api.mcpAuthorizeRequest).mockResolvedValue(request({ scope_requested: "read" }));
    mount();
    expect(await screen.findByRole("radio", { name: /Read only/ })).toBeTruthy();
    expect(screen.queryByRole("radio", { name: /Read and add entries/ })).toBeNull();
  });

  it("approve navigates to redirect_to", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(await screen.findByRole("radio", { name: /Read and add entries/ }));
    await user.click(screen.getByRole("button", { name: "Allow" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://claude.ai/api/mcp/auth_callback?code=c&state=s"));
    expect(withSharingAuth).toHaveBeenCalledWith("f1", expect.any(Function));
    expect(api.decideMcpAuthorization).toHaveBeenCalledWith(HANDLE, { family_id: "f1", scope: "write", approve: true }, { stepUp: "receipt" });
  });

  it("deny navigates", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(await screen.findByRole("button", { name: "Don't allow" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://claude.ai/api/mcp/auth_callback?error=access_denied&state=s"));
    expect(api.denyMcpAuthorization).toHaveBeenCalledWith(HANDLE, "f1");
    expect(withSharingAuth).not.toHaveBeenCalled();
  });

  it("an expired request says so and never redirects", async () => {
    vi.mocked(api.mcpAuthorizeRequest).mockRejectedValue(new ApiError(404, "authorization request not found", undefined, true));
    mount();
    expect(await screen.findByText("This sign-in request has expired. Start again from your assistant.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Allow" })).toBeNull();
    expect(assign).not.toHaveBeenCalled();
  });

  it("a request spent while open says so and never redirects", async () => {
    vi.mocked(api.decideMcpAuthorization).mockRejectedValue(new ApiError(404, "authorization request not found", undefined, true));
    const user = userEvent.setup();
    mount();
    await user.click(await screen.findByRole("button", { name: "Allow" }));
    expect(await screen.findByText("This sign-in request has expired. Start again from your assistant.")).toBeTruthy();
    expect(assign).not.toHaveBeenCalled();
  });

  it("a missing or malformed handle never asks the server", async () => {
    mount("/connect/authorize?request=a%2Fb");
    expect(await screen.findByText("This sign-in request has expired. Start again from your assistant.")).toBeTruthy();
    expect(api.mcpAuthorizeRequest).not.toHaveBeenCalled();
  });

  it("a signed-out visitor signs in and comes back with the request", async () => {
    auth.user = null;
    mount(`/connect/authorize?request=${HANDLE}&next=evil`);
    expect((await screen.findByTestId("from")).textContent).toBe(`/connect/authorize?request=${HANDLE}`);
  });
});

describe("returnTarget", () => {
  it("keeps only the query the return policy registers", () => {
    expect(returnTarget("/connect/authorize", `?request=${HANDLE}&token=x`, ORIGIN)).toBe(`/connect/authorize?request=${HANDLE}`);
    expect(returnTarget("/measurements", "?member=alex&secret=1", ORIGIN)).toBe("/measurements?member=alex");
  });

  it("falls back to the bare path, as before", () => {
    expect(returnTarget("/settings", "", ORIGIN)).toBe("/settings");
    expect(returnTarget("/not-registered", "?a=1", ORIGIN)).toBe("/not-registered");
  });
});
