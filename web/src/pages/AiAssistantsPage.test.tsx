import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { AiAssistantsPage, AiAssistantsPointerCard } from "./AiAssistantsPage";

const state = vi.hoisted(() => ({ flag: true, canEdit: true, familyId: "family-1", epoch: 1 }));

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: state.familyId, role: state.canEdit ? "owner" : "viewer" } }),
}));
vi.mock("@/lib/featureFlags", () => ({ useOperatorFlag: () => (key: string) => key === "mcp_connector" && state.flag }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: state.canEdit, canManage: state.canEdit }) }));
vi.mock("@/lib/useRecentAuth", () => ({
  withSharingAuth: vi.fn((_familyId: string, send: (stepUp: string | undefined) => Promise<unknown>) => send("receipt")),
}));
vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error { constructor(public status: number, message: string, public detail?: unknown, public isApiResponse = false) { super(message); } },
  sessionEpoch: () => state.epoch,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  api: { mcpOverview: vi.fn(), createMcpToken: vi.fn(), revokeMcpGrant: vi.fn() },
}));

const ENDPOINT = "https://health.example.org/api/v1/mcp";
const TOKEN = "dmc_secret_token_value";

function grant(over: Partial<Schemas["McpGrantOut"]> = {}): Schemas["McpGrantOut"] {
  return {
    id: "g1", family_id: "family-1", family_name: "Rivera family", name: "Claude", client_name: "Claude",
    redirect_host: "claude.ai", scope: "read", kind: "oauth", created_at: "2026-11-01T10:00:00Z",
    last_used_at: null, expires_at: null, ...over,
  };
}

let qc: QueryClient;
function mount(node = <AiAssistantsPage />) {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);
}

beforeEach(() => {
  state.flag = true; state.canEdit = true; state.epoch = 1;
  vi.mocked(api.mcpOverview).mockReset().mockResolvedValue({ endpoint_url: ENDPOINT, grants: [grant()], available: true });
  vi.mocked(api.createMcpToken).mockReset().mockResolvedValue({ grant: grant({ id: "g2", kind: "connector", name: "Laptop" }), token: TOKEN });
  vi.mocked(api.revokeMcpGrant).mockReset().mockResolvedValue(undefined);
  vi.mocked(withSharingAuth).mockClear();
});
afterEach(cleanup);

async function openMint(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Create a token" }));
  return within(await screen.findByRole("dialog"));
}

describe("AiAssistantsPage", () => {
  it("hidden when flag off", async () => {
    state.flag = false;
    const view = mount(<><AiAssistantsPage /><AiAssistantsPointerCard /></>);
    await new Promise((r) => setTimeout(r, 0));
    expect(view.container.textContent).toBe("");
    expect(api.mcpOverview).not.toHaveBeenCalled();
  });

  it("the Settings pointer shows when the flag is on", () => {
    mount(<AiAssistantsPointerCard />);
    expect(screen.getByRole("link", { name: /Open AI assistants/ }).getAttribute("href")).toBe("/ai-assistants");
  });

  it("shows the endpoint and each connection with where its data goes", async () => {
    mount();
    expect(await screen.findByText(ENDPOINT)).toBeTruthy();
    expect(screen.getByText("Claude")).toBeTruthy();
    expect(screen.getByText("Data goes to claude.ai")).toBeTruthy();
    expect(screen.getByText(/Signed in .+ · Read only · Rivera family · Never used/)).toBeTruthy();
  });

  it("does not repeat a host the grant's name already carries", async () => {
    vi.mocked(api.mcpOverview).mockResolvedValue({ endpoint_url: ENDPOINT, grants: [grant({ name: "Claude (claude.ai)" })], available: true });
    mount();
    expect(await screen.findByText("Claude (claude.ai)")).toBeTruthy();
    expect(screen.queryByText("Data goes to claude.ai")).toBeNull();
  });

  it("mint goes through sharing auth", async () => {
    const user = userEvent.setup();
    mount();
    const dialog = await openMint(user);
    await user.type(dialog.getByLabelText(/Name/), "  Laptop  ");
    await user.click(dialog.getByRole("radio", { name: /Read and add entries/ }));
    await user.click(dialog.getByRole("button", { name: "Create token" }));
    await waitFor(() => expect(api.createMcpToken).toHaveBeenCalledTimes(1));
    expect(withSharingAuth).toHaveBeenCalledWith("family-1", expect.any(Function));
    expect(api.createMcpToken).toHaveBeenCalledWith(
      { family_id: "family-1", name: "Laptop", scope: "write", expires_in: "90d" }, { stepUp: "receipt", idempotencyKey: expect.any(String) });
  });

  it("a retry of one form keeps its key, even edited, and the next form has a new one", async () => {
    const user = userEvent.setup();
    vi.mocked(api.createMcpToken).mockRejectedValueOnce(new Error("lost answer"));
    mount();
    let dialog = await openMint(user);
    await user.type(dialog.getByLabelText(/Name/), "Laptop");
    await user.click(dialog.getByRole("button", { name: "Create token" }));
    await dialog.findByRole("alert");
    await user.type(dialog.getByLabelText(/Name/), " two");
    await user.click(dialog.getByRole("button", { name: "Create token" }));
    await user.click(await dialog.findByRole("button", { name: "Done, I've saved it" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    dialog = await openMint(user);
    await user.type(dialog.getByLabelText(/Name/), "Laptop");
    await user.click(dialog.getByRole("button", { name: "Create token" }));
    await waitFor(() => expect(api.createMcpToken).toHaveBeenCalledTimes(3));
    const [first, second, third] = vi.mocked(api.createMcpToken).mock.calls.map(([, opts]) => opts?.idempotencyKey);
    expect(first).toBeTruthy();
    expect(second).toBe(first);
    expect(third).toBeTruthy();
    expect(third).not.toBe(first);
  });

  it("token shown once", async () => {
    const user = userEvent.setup();
    mount();
    let dialog = await openMint(user);
    await user.type(dialog.getByLabelText(/Name/), "Laptop");
    await user.click(dialog.getByRole("button", { name: "Create token" }));
    expect(await dialog.findByText(TOKEN)).toBeTruthy();
    expect(dialog.getByText(`claude mcp add --transport http dossiermd '${ENDPOINT}' --header 'Authorization: Bearer ${TOKEN}'`)).toBeTruthy();
    expect(dialog.getByText(/"DOSSIERMD_MCP_TOKEN":"dmc_secret_token_value"/)).toBeTruthy();
    expect(dialog.getByText(/where you saved the bridge script/)).toBeTruthy();
    // Never in a query cache, storage or the URL.
    expect(JSON.stringify(qc.getQueryCache().getAll().map((q) => q.state.data))).not.toContain(TOKEN);
    expect(JSON.stringify(qc.getMutationCache().getAll().map((m) => m.state.data))).not.toContain(TOKEN);
    expect(JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }) + window.location.href).not.toContain(TOKEN);
    await user.click(dialog.getByRole("button", { name: "Done, I've saved it" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(document.body.textContent).not.toContain(TOKEN);
    dialog = await openMint(user);
    expect(dialog.queryByText(TOKEN)).toBeNull();
    expect(dialog.getByLabelText(/Name/)).toHaveProperty("value", "");
  });

  it("a session boundary drops a minted token", async () => {
    const user = userEvent.setup();
    mount();
    const dialog = await openMint(user);
    await user.type(dialog.getByLabelText(/Name/), "Laptop");
    await user.click(dialog.getByRole("button", { name: "Create token" }));
    expect(await dialog.findByText(TOKEN)).toBeTruthy();
    window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT));
    await waitFor(() => expect(document.body.textContent).not.toContain(TOKEN));
  });

  it("a viewer is offered read only", async () => {
    state.canEdit = false;
    const user = userEvent.setup();
    mount();
    const dialog = await openMint(user);
    expect(dialog.queryByRole("radio", { name: /Read and add entries/ })).toBeNull();
    expect(dialog.getByText("You can only view this family's records, so the assistant can only read.")).toBeTruthy();
    await user.type(dialog.getByLabelText(/Name/), "Laptop");
    await user.click(dialog.getByRole("button", { name: "Create token" }));
    await waitFor(() => expect(api.createMcpToken).toHaveBeenCalledWith(expect.objectContaining({ scope: "read" }), { stepUp: "receipt", idempotencyKey: expect.any(String) }));
  });

  it("hides minting when the family can't use assistants", async () => {
    vi.mocked(api.mcpOverview).mockResolvedValue({ endpoint_url: ENDPOINT, grants: [], available: false });
    mount();
    expect(await screen.findByText("AI assistants aren't available for any of your families.")).toBeTruthy();
    expect(screen.getByText("No AI assistants are connected.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Create a token" })).toBeNull();
  });

  it("revoke grant", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(await screen.findByRole("button", { name: /^Disconnect Claude, signed in / }));
    const confirm = within(await screen.findByRole("dialog"));
    expect(confirm.getByText("Disconnect “Claude”?")).toBeTruthy();
    vi.mocked(api.mcpOverview).mockResolvedValue({ endpoint_url: ENDPOINT, grants: [], available: true });
    await user.click(confirm.getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(api.revokeMcpGrant).toHaveBeenCalledWith("g1"));
    expect(await screen.findByText("No AI assistants are connected.")).toBeTruthy();
  });

  // a screen reader can tell several Disconnect buttons apart.
  it("names each Disconnect button after its grant", async () => {
    vi.mocked(api.mcpOverview).mockResolvedValue({
      endpoint_url: ENDPOINT, available: true,
      grants: [grant(), grant({ id: "g2", kind: "connector", name: "Laptop", redirect_host: null, client_name: null })],
    });
    mount();
    expect(await screen.findByRole("button", { name: /^Disconnect Claude, signed in / })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Disconnect Laptop" })).toBeTruthy();
  });

  // `available` covers any family; the mint is for the active one, so its 404 says so.
  it("a mint for a family that can't connect says which family", async () => {
    vi.mocked(api.createMcpToken).mockRejectedValue(new ApiError(404, "feature not available", undefined, true));
    const user = userEvent.setup();
    mount();
    const dialog = await openMint(user);
    await user.type(dialog.getByLabelText(/Name/), "Laptop");
    await user.click(dialog.getByRole("button", { name: "Create token" }));
    expect(await dialog.findByText("AI assistants aren't available for this family.")).toBeTruthy();
  });
});
