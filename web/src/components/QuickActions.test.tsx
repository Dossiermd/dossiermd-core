import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Link, MemoryRouter, useLocation } from "react-router-dom";
import type { Member } from "@/lib/types";
import { notePendingFamilyKeys } from "@/lib/vaultCustody";
import { QuickActionsProvider, useQuickActionLoading, useQuickActions, type QuickAction } from "./QuickActions";
import { RouteFocusFallback, RouteFocusProvider } from "./RouteFocus";
import { PageHeader } from "./PageHeader";

const state = vi.hoisted(() => ({
  canEdit: true,
  sleep: true,
  cycle: true,
  activeMemberId: "m2",
  navigate: vi.fn(),
  listMembers: vi.fn(),
  listSupplements: vi.fn(),
  createSleep: vi.fn(),
}));

vi.mock("@/lib/api", async (original) => ({
  ...await original<typeof import("@/lib/api")>(),
  api: {
    listMembers: state.listMembers,
    listSupplements: state.listSupplements,
    createSleep: state.createSleep,
    listMeasurements: async () => [],
    getMeasurementBounds: async () => [],
  },
}));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "u1", unit_system: "metric" } }),
}));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f1" } }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: state.canEdit }) }));
vi.mock("@/lib/featureFlags", () => ({
  useFeatureFlags: () => (key: string) =>
    (key !== "sleep" || state.sleep) && (key !== "cycle" || state.cycle),
}));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({ activeMemberId: state.activeMemberId }),
}));
vi.mock("react-router-dom", async (orig) => ({
  ...(await orig<typeof import("react-router-dom")>()),
  useNavigate: () => state.navigate,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// Flows this suite doesn't exercise: a stub that says who it was opened for.
vi.mock("@/components/LogIntimacyDialog", () => ({
  LogIntimacyDialog: ({ open, member }: { open: boolean; member: Member }) =>
    open ? <div role="dialog" aria-label="Log intimacy">{member.display_name}</div> : null,
}));
vi.mock("@/components/AddMemberDialog", () => ({ AddMemberDialog: () => null }));
vi.mock("@/components/UploadDocumentDialog", () => ({ UploadDocumentDialog: () => null }));
vi.mock("@/components/AddEventDialog", () => ({ AddEventDialog: () => null }));

// Quick add follows the header's active
// person (what every page shows), not always the caller's own; intimacy stays the caller's.

const mia = { id: "m1", display_name: "Mia", user_id: "u1", is_self: true } as Member;
const sam = { id: "m2", display_name: "Sam", user_id: null, is_self: false } as Member;

function Opener() {
  const openAction = useQuickActions();
  const loading = useQuickActionLoading();
  const actions: QuickAction[] = ["measurement", "dose", "medication", "intimacy", "sleep", "cycle"];
  return (
    <>
      {actions.map((a) => (
        <button key={a} type="button" disabled={loading(a)} onClick={() => openAction(a)}>
          {`open ${a}`}
        </button>
      ))}
    </>
  );
}

async function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}><MemoryRouter>
      <QuickActionsProvider>
        <Opener />
      </QuickActionsProvider>
    </MemoryRouter></QueryClientProvider>,
  );
  // The member-scoped flows mount once the roster has loaded.
  await waitFor(() => expect(state.listMembers).toHaveBeenCalled());
  await screen.findByRole("button", { name: "open dose" });
}
const openAction = (a: QuickAction) =>
  fireEvent.click(screen.getByRole("button", { name: `open ${a}` }));

beforeEach(() => {
  state.listMembers.mockResolvedValue([mia, sam]);
  state.listSupplements.mockResolvedValue([]);
});

afterEach(() => {
  cleanup();
  state.canEdit = true;
  state.sleep = true;
  state.cycle = true;
  state.activeMemberId = "m2";
  state.navigate.mockReset();
  state.listMembers.mockReset();
  state.listSupplements.mockReset();
  state.createSleep.mockReset();
  vi.mocked(toast.error).mockReset();
});

describe("QuickActionsProvider", () => {
  it("releases an unmounted launch owner without discarding the next route's focus request", async () => {
    function Routes() {
      const { pathname } = useLocation();
      return <RouteFocusProvider><RouteFocusFallback />{pathname === "/" ? (
        <QuickActionsProvider><Opener /><Link to="/next">Leave launch owner</Link></QuickActionsProvider>
      ) : <PageHeader title="Next page" />}</RouteFocusProvider>;
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(["members", "f1"], [mia, sam]);
    render(<QueryClientProvider client={qc}><MemoryRouter><Routes /></MemoryRouter></QueryClientProvider>);
    openAction("cycle");
    expect(state.navigate).toHaveBeenCalledWith("/cycle/m2?do=log-day");
    fireEvent.click(screen.getByRole("link", { name: "Leave launch owner" }));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Next page" })));
  });

  it("shows every action about a person as not ready until the people have loaded", async () => {
    let arrive!: (people: Member[]) => void;
    state.listMembers.mockReturnValueOnce(new Promise<Member[]>((resolve) => { arrive = resolve; }));
    await mount();
    const buttons = screen.getAllByRole("button") as HTMLButtonElement[];
    expect(buttons.map((b) => b.disabled)).toEqual(buttons.map(() => true));
    await act(async () => arrive([mia, sam]));
    await waitFor(() => expect(buttons.map((b) => b.disabled)).toEqual(buttons.map(() => false)));
    openAction("dose");
    expect(await screen.findByRole("heading", { name: "Log a dose" })).toBeTruthy();
  });

  it("says so when the people couldn't be loaded, and reads them again", async () => {
    state.listMembers.mockRejectedValueOnce(new Error("offline"));
    await mount();
    await waitFor(() => expect((screen.getByRole("button", { name: "open dose" }) as HTMLButtonElement).disabled).toBe(false));
    openAction("dose");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith("Couldn't load your people. Check your connection and try again.");
    expect(screen.queryByRole("dialog")).toBeNull();
    await act(async () => { await new Promise((done) => setTimeout(done, 20)); });
    openAction("dose");
    expect(await screen.findByRole("heading", { name: "Log a dose" })).toBeTruthy();
    expect(toast.error).toHaveBeenCalledOnce();
  });

  it("records a reading for the header's active person", async () => {
    await mount();
    openAction("measurement");
    const picker = (await screen.findByLabelText("Person")) as HTMLSelectElement;
    expect(picker.value).toBe("m2");
    expect(picker.selectedOptions[0].textContent).toBe("Sam");
  });

  it("opens nothing new for a family whose key isn't here, and keeps what is open", async () => {
    await mount();
    const missing = (families: string[]) => act(() => notePendingFamilyKeys({
      pending_family_keys: families.map((family_id) => ({ family_id, key_epoch: 1, code: "awaiting_family_key" })),
    }));
    try {
      missing(["f1"]);
      openAction("dose");
      expect(screen.queryByRole("dialog")).toBeNull();
      missing([]);
      openAction("dose");
      expect(await screen.findByRole("heading", { name: "Log a dose" })).toBeTruthy();
      missing(["f1"]);
      expect(screen.getByRole("heading", { name: "Log a dose" })).toBeTruthy();
    } finally { missing([]); }
  });

  it("logs a tracked dose for the header's active person", async () => {
    await mount();
    openAction("dose");
    expect(await screen.findByRole("heading", { name: "Log a dose" })).toBeTruthy();
    expect((screen.getByLabelText("Person") as HTMLSelectElement).value).toBe("m2");
    await waitFor(() =>
      expect(state.listSupplements).toHaveBeenCalledWith("f1", { member_id: "m2" }),
    );
  });

  it("falls back to the caller's own person when the active one isn't in the roster", async () => {
    state.activeMemberId = "gone";
    await mount();
    openAction("measurement");
    expect(((await screen.findByLabelText("Person")) as HTMLSelectElement).value).toBe("m1");
  });

  it("sends Add a medication to the active person's Medications page", async () => {
    await mount();
    openAction("medication");
    expect(state.navigate).toHaveBeenCalledWith("/medications/m2?do=add-supplement");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  // Unlike intimacy, a cycle day follows the header's person: it is the way to log another
  // adult's day (intimacy included) without signing in as them.
  it("sends Cycle day to the active person's Cycle page with the day logger requested", async () => {
    await mount();
    openAction("cycle");
    expect(state.navigate).toHaveBeenCalledWith("/cycle/m2?do=log-day");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not send Cycle day anywhere when Cycle is disabled", async () => {
    state.cycle = false;
    await mount();
    openAction("cycle");
    expect(state.navigate).not.toHaveBeenCalled();
  });

  it("keeps intimacy on the caller's own person", async () => {
    await mount();
    openAction("intimacy");
    expect((await screen.findByRole("dialog", { name: "Log intimacy" })).textContent).toBe("Mia");
  });

  it("opens nothing for a read-only viewer", async () => {
    state.canEdit = false;
    await mount();
    openAction("dose");
    openAction("medication");
    openAction("cycle");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(state.navigate).not.toHaveBeenCalled();
  });
});

describe("Sleep quick action", () => {
  it("opens the canonical sleep form for the header's active person without saving", async () => {
    await mount();
    openAction("sleep");
    expect(await screen.findByRole("dialog", { name: "How did you sleep?" })).toBeTruthy();
    expect(screen.getByText("For Sam. Times and notes are encrypted.")).toBeTruthy();
    expect(state.createSleep).not.toHaveBeenCalled();
  });

  it("does not open for a viewer", async () => {
    state.canEdit = false;
    await mount();
    openAction("sleep");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not open when Sleep is disabled", async () => {
    state.sleep = false;
    await mount();
    openAction("sleep");
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
