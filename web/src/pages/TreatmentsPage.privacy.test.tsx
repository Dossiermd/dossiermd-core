import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TreatmentsPage } from "./TreatmentsPage";

// A new treatment follows the family's "Private by default", read afresh when the form opens.
// TWIN: Android TreatmentActionRetryTest, iOS CreateFormWriteRetryTests.
const api = vi.hoisted(() => ({
  listMembers: vi.fn(), listTreatmentCycles: vi.fn(), unitUsage: vi.fn(),
  createTreatmentCycle: vi.fn(), updateTreatmentCycle: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({ ...(await original<object>()), api }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", display_name: "Fictional", role: "owner" }, activeUnitId: "f1", loading: false }),
}));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1", setMember: vi.fn() }) }));
vi.mock("@/components/WriteGate", () => ({ WriteGate: ({ children }: { children: React.ReactNode }) => <>{children}</> }));

const toggle = () => screen.getByRole("switch", { name: "Keep private" }) as HTMLButtonElement;
const save = () => within(screen.getByRole("dialog")).getByRole("button", { name: "Add treatment" }) as HTMLButtonElement;

async function openForm(cached?: { default_private: boolean }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  if (cached) client.setQueryData(["usage", "f1"], cached);
  render(<QueryClientProvider client={client}><MemoryRouter><TreatmentsPage /></MemoryRouter></QueryClientProvider>);
  fireEvent.click((await screen.findAllByRole("button", { name: "Add treatment" }))[0]);
  fireEvent.change(screen.getByLabelText("Regimen"), { target: { value: "Fictional regimen" } });
}
async function sent() {
  await waitFor(() => expect(save().disabled).toBe(false));
  fireEvent.click(save());
  await waitFor(() => expect(api.createTreatmentCycle).toHaveBeenCalledOnce());
  return JSON.parse(JSON.stringify(api.createTreatmentCycle.mock.calls[0][1]));
}

describe("Keep private on a new treatment", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.listMembers.mockResolvedValue([{ id: "m1", is_self: true, display_name: "Maya" }]);
    api.listTreatmentCycles.mockResolvedValue([]);
    api.createTreatmentCycle.mockResolvedValue({ id: "t1" });
  });
  afterEach(cleanup);

  it("holds, private, until the setting answers, whatever was cached", async () => {
    let answer!: (usage: { default_private: boolean }) => void;
    api.unitUsage.mockReturnValue(new Promise((ok) => { answer = ok; }));
    await openForm({ default_private: false });
    expect([toggle().getAttribute("aria-checked"), toggle().disabled, save().disabled]).toEqual(["true", true, true]);
    await act(async () => answer({ default_private: true }));
    expect(await sent()).toMatchObject({ exclude_from_processing: true });
  });

  it("leaves an \"off\" nobody chose to the server", async () => {
    api.unitUsage.mockResolvedValue({ default_private: false });
    await openForm();
    await waitFor(() => expect(toggle().getAttribute("aria-checked")).toBe("false"));
    expect(await sent()).not.toHaveProperty("exclude_from_processing");
  });

  it("sends an \"off\" the person chose", async () => {
    api.unitUsage.mockResolvedValue({ default_private: true });
    await openForm();
    await waitFor(() => expect(toggle().disabled).toBe(false));
    fireEvent.click(toggle());
    expect(await sent()).toMatchObject({ exclude_from_processing: false });
  });

  it("stays private when the setting can't be read", async () => {
    api.unitUsage.mockRejectedValue(new Error("offline"));
    await openForm({ default_private: false });
    expect(await sent()).toMatchObject({ exclude_from_processing: true });
  });

  it("keeps showing what a lost save sent", async () => {
    api.unitUsage.mockResolvedValue({ default_private: false });
    api.createTreatmentCycle.mockRejectedValue(new Error("offline"));
    await openForm();
    await sent();
    await screen.findByRole("button", { name: "Retry" });
    expect(toggle().getAttribute("aria-checked")).toBe("false");
  });
});
