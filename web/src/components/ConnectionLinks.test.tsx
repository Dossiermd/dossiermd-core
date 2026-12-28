import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Connection, Member, MemberLink } from "@/lib/types";
import { bridgeLinkStatus, ConnectionLinks, ConnectionLinksSummary } from "./ConnectionLinks";

const state = vi.hoisted(() => ({ canManage: true }));
vi.mock("@/lib/roles", () => ({
  useUnitRole: () => ({ canManage: state.canManage, canEdit: true }),
}));

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  ApiError: class ApiError extends Error {},
  api: {
    listLinks: vi.fn(),
    proposeLink: vi.fn(),
    confirmLink: vi.fn(),
    // AddMemberDialog (rendered as a trigger inside the panel) reads the relationships.
    listRelationships: vi.fn(),
  },
}));

const connection: Connection = {
  id: "c1",
  created_at: "2026-09-01T10:00:00Z",
  direction: "outgoing",
  other_family_id: "f2",
  other_family_name: "Smith family",
  relationship_label: null,
  status: "accepted",
};

const members = [
  { id: "m1", display_name: "Grandma Rose", relationship_label: "Grandmother" },
] as Member[];

// They proposed: their person, suggested to be our Grandma Rose — we confirm.
const incoming: MemberLink = {
  id: "l1",
  connection_id: "c1",
  status: "pending",
  a_family_id: "f2",
  a_member_id: "t1",
  a_member_name: "Rose Smith",
  a_member_birth_year: 1941,
  b_family_id: "f1",
  b_member_id: null,
  b_member_name: null,
  suggested_member_id: "m1",
  suggested_member_name: "Grandma Rose",
};

// A read we settle by hand, to hold a load or a Try again open mid-flight.
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

const retryButton = () => screen.getByRole("button", { name: /Try again/ }) as HTMLButtonElement;

function mount(
  ui: ReactNode = (
    <ConnectionLinks connection={connection} familyId="f1" members={members} defaultOpen />
  ),
) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}

beforeEach(() => {
  state.canManage = true;
  vi.mocked(api.listLinks).mockReset().mockResolvedValue([incoming]);
  vi.mocked(api.proposeLink).mockReset().mockResolvedValue(incoming);
  vi.mocked(api.confirmLink).mockReset().mockResolvedValue({ ...incoming, status: "confirmed" });
  vi.mocked(api.listRelationships).mockReset().mockResolvedValue([]);
});

describe("ConnectionLinks", () => {
it("keeps a suggested person pending until the local confirmer acts", async () => {
  mount(<ConnectionLinksSummary connection={connection} familyId="f1" />);
  expect(await screen.findByText("Needs your confirmation")).toBeTruthy();
  expect(screen.queryByText("Linked")).toBeNull();
  expect(api.confirmLink).not.toHaveBeenCalled();
});

  it("offers one of your people and leaves who it is to the other family", async () => {
    vi.mocked(api.listLinks).mockResolvedValue([]);
    mount();
    await userEvent.selectOptions(await screen.findByRole("combobox", { name: "Your person" }), "m1");
    expect(screen.getAllByRole("combobox")).toHaveLength(1);
    expect(screen.getByText(/^Smith family will see this person's name and birth year/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Propose" }));
    await waitFor(() => expect(api.proposeLink).toHaveBeenCalledWith("f1", "c1", "m1"));
  });

  it("names the offered person, with their birth year, before asking to confirm", async () => {
    mount();
    const question = (await screen.findByText("Rose Smith")).closest("p");
    expect(question?.textContent).toBe(
      "They want to link their Rose Smith (born 1941) to one of your people.",
    );
  });

  it("never offers Confirm for someone it can't name", async () => {
    vi.mocked(api.listLinks).mockResolvedValue([{ ...incoming, a_member_name: null }]);
    mount();
    expect(await screen.findByText(/^We can't show who this is, so you can't confirm it/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /confirm/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Dismiss" })).toBeTruthy();
    cleanup();
    mount(<ConnectionLinksSummary connection={connection} familyId="f1" />);
    expect(await screen.findByText("Relative from Smith family")).toBeTruthy();
  });

  it("shows a linked person whose name can't be read as a relative from their family", async () => {
    vi.mocked(api.listLinks).mockResolvedValue([
      { ...incoming, status: "confirmed", a_member_name: null, b_member_id: "m1", b_member_name: "Grandma Rose" },
    ]);
    mount();
    expect(await screen.findByText("Grandma Rose ↔ Relative from Smith family")).toBeTruthy();
  });

  it("offers no picker of your people before they have loaded", async () => {
    mount(<ConnectionLinks connection={connection} familyId="f1" members={undefined} defaultOpen />);
    expect(await screen.findByText("You can confirm this once your people have loaded.")).toBeTruthy();
    expect(screen.queryByText("Link a new person")).toBeNull();
    expect(screen.queryByRole("button", { name: /confirm/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Dismiss" })).toBeTruthy();
  });

  it("shows someone who can't manage links the notice, and no controls", async () => {
    state.canManage = false;
    mount();
    expect(await screen.findByText("Only a family admin can confirm this link.")).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    // What linking exposes covers everyone in the family, so everyone sees it.
    expect(screen.getByRole("note").textContent).toMatch(/^While your families are linked/);
  });

  it("states what linking shows instead of the old blood-relatives claim", async () => {
    mount();
    const note = await screen.findByRole("note");
    expect(note.textContent).toMatch(
      /^While your families are linked, your family tree shows everyone in Smith family/,
    );
    expect(screen.queryByText(/their blood relatives appear/i)).toBeNull();
  });

  it("shows the notice before the Confirm button of an incoming link", async () => {
    mount();
    const confirm = await screen.findByRole("button", { name: /confirm/i });
    const note = screen.getByRole("note");
    expect(note.compareDocumentPosition(confirm) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  // A link change must refresh every view built from links, and cancel any read already
  // in flight so a response requested before the change can't land afterwards as fresh.
  it("cancels then refreshes links, the connected tree and family history after confirming", async () => {
    const user = userEvent.setup();
    const qc = mount();
    const cancel = vi.spyOn(qc, "cancelQueries");
    const invalidate = vi.spyOn(qc, "invalidateQueries");
    await user.click(await screen.findByRole("button", { name: /confirm/i }));
    await waitFor(() => expect(api.confirmLink).toHaveBeenCalledWith("f1", "l1", "m1"));
    for (const queryKey of [
      ["links", "f1"],
      ["connected-tree", "f1"],
      ["family-history", "f1"],
    ]) {
      await waitFor(() => expect(cancel).toHaveBeenCalledWith({ queryKey }));
      await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey }));
    }
  });

  it("says linked people couldn't load instead of showing none on the connection card", async () => {
    const user = userEvent.setup();
    vi.mocked(api.listLinks)
      .mockReset()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue([]);
    mount(<ConnectionLinksSummary connection={connection} familyId="f1" />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load linked people/);
    expect(screen.queryByText(/No linked people yet/)).toBeNull();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/No linked people yet/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says linked people couldn't load in the full panel", async () => {
    vi.mocked(api.listLinks).mockReset().mockRejectedValue(new Error("offline"));
    mount();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load linked people/);
  });

  // A cached empty list is still data: when the realtime refresh after the other family proposes
  // a link fails, the card must not go on saying nobody is linked while that link waits.
  it("says linked people couldn't load when a refresh of an empty list fails on the card", async () => {
    const user = userEvent.setup();
    vi.mocked(api.listLinks)
      .mockReset()
      .mockResolvedValueOnce([])
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue([incoming]);
    const qc = mount(<ConnectionLinksSummary connection={connection} familyId="f1" />);
    expect(await screen.findByText(/No linked people yet/)).toBeTruthy();

    await act(() => qc.invalidateQueries({ queryKey: ["links", "f1"] }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load linked people/);
    expect(screen.queryByText(/No linked people yet/)).toBeNull();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Needs your confirmation")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("keeps the cached linked people on the card and says a refresh failed", async () => {
    vi.mocked(api.listLinks)
      .mockReset()
      .mockResolvedValueOnce([incoming])
      .mockRejectedValue(new Error("offline"));
    const qc = mount(<ConnectionLinksSummary connection={connection} familyId="f1" />);
    expect(await screen.findByText("Needs your confirmation")).toBeTruthy();

    await act(() => qc.invalidateQueries({ queryKey: ["links", "f1"] }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load linked people/);
    expect(screen.getByText("Rose Smith")).toBeTruthy();
    expect(screen.getByText("Needs your confirmation")).toBeTruthy();
  });

  it("keeps the cached links in the full panel and says a refresh failed", async () => {
    vi.mocked(api.listLinks)
      .mockReset()
      .mockResolvedValueOnce([incoming])
      .mockRejectedValue(new Error("offline"));
    const qc = mount();
    expect(await screen.findByRole("button", { name: /confirm/i })).toBeTruthy();

    await act(() => qc.invalidateQueries({ queryKey: ["links", "f1"] }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load linked people/);
    // The incoming link stays actionable while the list can't be refreshed.
    expect(screen.getByRole("button", { name: /confirm/i })).toBeTruthy();
  });

  // With nothing cached, TanStack puts a retrying query back to pending (no error): the alert
  // must stay up, with its spinner, rather than the card claiming nobody is linked for up to 30 s.
  it("keeps saying linked people couldn't load on the card while Try again runs", async () => {
    const user = userEvent.setup();
    const retry = deferred<MemberLink[]>();
    vi.mocked(api.listLinks)
      .mockReset()
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(retry.promise);
    mount(<ConnectionLinksSummary connection={connection} familyId="f1" />);
    await screen.findByRole("alert");

    await user.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(retryButton().disabled).toBe(true));
    expect(screen.getByRole("alert").textContent).toMatch(/Couldn['’]t load linked people/);
    expect(screen.queryByText(/No linked people yet/)).toBeNull();

    await act(async () => retry.resolve([]));
    expect(await screen.findByText(/No linked people yet/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows the card is loading, not 'No linked people yet', while the first read is pending", async () => {
    const first = deferred<MemberLink[]>();
    vi.mocked(api.listLinks).mockReset().mockReturnValueOnce(first.promise);
    mount(<ConnectionLinksSummary connection={connection} familyId="f1" />);

    expect(await screen.findByRole("status")).toBeTruthy();
    expect(screen.queryByText(/No linked people yet/)).toBeNull();

    await act(async () => first.resolve([]));
    expect(await screen.findByText(/No linked people yet/)).toBeTruthy();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("keeps the alert in the full panel while Try again runs after a failed first read", async () => {
    const user = userEvent.setup();
    const retry = deferred<MemberLink[]>();
    vi.mocked(api.listLinks)
      .mockReset()
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(retry.promise);
    mount();
    await screen.findByRole("alert");

    await user.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(retryButton().disabled).toBe(true));
    expect(screen.getByRole("alert").textContent).toMatch(/Couldn['’]t load linked people/);

    await act(async () => retry.resolve([incoming]));
    expect(await screen.findByRole("button", { name: /confirm/i })).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  // Offline, TanStack PAUSES a refetch instead of running it: status goes back to pending with
  // no error and isFetching stays false, so a Try again pressed offline must not drop the alert.
  it("keeps the alert on the card and in the panel when Try again is paused offline", async () => {
    for (const ui of [
      <ConnectionLinksSummary key="card" connection={connection} familyId="f1" />,
      undefined,
    ]) {
      const user = userEvent.setup();
      vi.mocked(api.listLinks).mockReset().mockRejectedValue(new Error("offline"));
      mount(ui);
      try {
        await screen.findByRole("alert");
        act(() => onlineManager.setOnline(false));
        await user.click(screen.getByRole("button", { name: /Try again/ }));
        await act(async () => {
          await new Promise((r) => setTimeout(r, 30));
        });
        expect(screen.getByRole("alert").textContent).toMatch(/Couldn['’]t load linked people/);
        expect(screen.queryByText(/No linked people yet/)).toBeNull();
      } finally {
        act(() => onlineManager.setOnline(true));
        cleanup();
      }
    }
  });

  // An earlier failure must not turn every later background refresh of healthy rows into a
  // failure: errorUpdateCount never resets, so the "still failing" branch needs "nothing cached".
  it("shows no alert while a later refresh of cached links runs after an earlier failure", async () => {
    const user = userEvent.setup();
    const later = deferred<MemberLink[]>();
    vi.mocked(api.listLinks)
      .mockReset()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce([incoming])
      .mockReturnValueOnce(later.promise);
    const qc = mount(<ConnectionLinksSummary connection={connection} familyId="f1" />);
    await screen.findByRole("alert");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Rose Smith")).toBeTruthy();

    void act(() => qc.invalidateQueries({ queryKey: ["links", "f1"] }));
    await waitFor(() => expect(api.listLinks).toHaveBeenCalledTimes(3));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });

    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText("Rose Smith")).toBeTruthy();
    await act(async () => later.resolve([incoming]));
  });
});



// ↔ BridgeAuthorityTest.kt / BridgeAuthorityTests.swift.
it("labels bilateral link authority independently from a suggestion", () => {
  expect(bridgeLinkStatus("pending", "f1", "f1")).toBe("Needs your confirmation");
  expect(bridgeLinkStatus("pending", "f2", "f1")).toBe("Waiting to confirm");
  expect(bridgeLinkStatus("confirmed", "f1", "f1")).toBe("Linked");
});
