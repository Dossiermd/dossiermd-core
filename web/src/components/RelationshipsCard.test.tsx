import { vi } from "vitest";

// The shared setup Proxy-mocks every mutation-named api method ("deleteRelationship" included),
// so vi.spyOn can't reach them — spy on the real module instead.
vi.unmock("@/lib/api");

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, ApiError, NetworkError } from "@/lib/api";
import type { Member, Relationship } from "@/lib/types";
import { RelationshipsCard } from "./RelationshipsCard";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true, canManage: true }) }));

const person = (id: string, display_name: string): Member => ({
  id,
  display_name,
  relationship_label: null,
  sex: null,
  birth_year: null,
  birth_date: null,
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: false,
  user_id: null,
  has_photo: false,
  linked_unit_name: null,
});

const edge = (
  id: string,
  from: string,
  to: string,
  relation_type: Relationship["relation_type"],
  over: Partial<Relationship> = {},
): Relationship => ({
  id,
  from_member_id: from,
  to_member_id: to,
  relation_type,
  biological: true,
  half: false,
  note: null,
  ...over,
});

const alex = person("alex", "Alex");
const members = [alex, person("sam", "Sam"), person("mum", "Mum"), person("dad", "Dad")];
// Alex and Sam: an explicit sibling edge AND both recorded as children of Mum and Dad — the
// state creating a sibling with "share parents" on leaves behind.
const rels = [
  edge("sib", "alex", "sam", "sibling"),
  edge("mum-alex", "mum", "alex", "parent"),
  edge("dad-alex", "dad", "alex", "parent"),
  edge("mum-sam", "mum", "sam", "parent"),
  edge("dad-sam", "dad", "sam", "parent"),
];

const SHARED_PARENT_SENTENCE =
  /They['’]ll still be shown as siblings, and as blood relatives for family history, because both are recorded as children of Mum and Dad\. If one of these parent links is also wrong, tick it to remove it too:/;
const PARTIAL_TOAST =
  /^Removed the sibling link, but couldn['’]t remove every parent link — the list shows what['’]s still recorded\.$/;

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <RelationshipsCard familyId="f1" member={alex} />
    </QueryClientProvider>,
  );
  return qc;
}

async function clickSiblingTrash(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Remove Sibling relationship" }));
  const dialog = await screen.findByRole("dialog", { name: "Remove sibling link?" });
  return within(dialog);
}

async function openSiblingRemoval() {
  const user = userEvent.setup();
  const qc = mount();
  const dialog = await clickSiblingTrash(user);
  return { user, dialog, qc };
}

beforeEach(() => {
  vi.spyOn(api, "listRelationships").mockResolvedValue(rels);
  vi.spyOn(api, "listMembers").mockResolvedValue(members);
  vi.spyOn(api, "deleteRelationship").mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
});

/**
 * The trash deleted the stored edge on click, with no confirm,
 * while the shared parent edges kept the pair siblings and blood relatives — so the correction
 * only looked done. It must ask first and say what still relates them.
 */
describe("RelationshipsCard removal", () => {
  it("does not delete until Remove is confirmed", async () => {
    const { user, dialog } = await openSiblingRemoval();
    expect(
      dialog.getByText(/^Sam will no longer be recorded as Alex['’]s sibling\.$/),
    ).toBeTruthy();
    expect(api.deleteRelationship).not.toHaveBeenCalled();

    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(api.deleteRelationship).toHaveBeenCalledWith("f1", "sib"));
  });

  it("lists both people's shared parent links, all unchecked", async () => {
    const { dialog } = await openSiblingRemoval();
    expect(dialog.getByText(SHARED_PARENT_SENTENCE)).toBeTruthy();
    const boxes = dialog.getAllByRole("checkbox") as HTMLInputElement[];
    expect(boxes.map((b) => b.closest("label")?.textContent)).toEqual([
      "Mum — parent of Sam",
      "Dad — parent of Sam",
      "Mum — parent of Alex",
      "Dad — parent of Alex",
    ]);
    expect(boxes.every((b) => !b.checked)).toBe(true);
  });

  it("confirming deletes only the sibling link by default, then refreshes", async () => {
    const { user, dialog, qc } = await openSiblingRemoval();
    const invalidate = vi.spyOn(qc, "invalidateQueries");
    expect(api.listRelationships).toHaveBeenCalledTimes(1);
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Relationship removed"));
    expect(vi.mocked(api.deleteRelationship).mock.calls).toEqual([["f1", "sib"]]);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // The list re-reads what's stored, and family history stops counting the old kinship.
    await waitFor(() => expect(api.listRelationships).toHaveBeenCalledTimes(2));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["hereditary-risk", "f1"] });
  });

  it("a ticked parent link is deleted too, after the sibling link", async () => {
    const { user, dialog } = await openSiblingRemoval();
    await user.click(dialog.getByRole("checkbox", { name: "Mum — parent of Sam" }));
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Relationship removed"));
    expect(vi.mocked(api.deleteRelationship).mock.calls).toEqual([
      ["f1", "sib"],
      ["f1", "mum-sam"],
    ]);
  });

  it("says so when a ticked parent link couldn't be removed, and refreshes the list", async () => {
    vi.mocked(api.deleteRelationship).mockImplementation(async (_f, id) => {
      if (id === "mum-sam") throw new ApiError(500, "boom");
    });
    const { user, dialog } = await openSiblingRemoval();
    await user.click(dialog.getByRole("checkbox", { name: "Mum — parent of Sam" }));
    await user.click(dialog.getByRole("checkbox", { name: "Dad — parent of Alex" }));
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(PARTIAL_TOAST)),
    );
    // The remaining ticked link is still attempted; nothing claims full success.
    expect(vi.mocked(api.deleteRelationship).mock.calls).toEqual([
      ["f1", "sib"],
      ["f1", "mum-sam"],
      ["f1", "dad-alex"],
    ]);
    expect(toast.success).not.toHaveBeenCalled();
    // The toast says "the list shows what's still recorded" — only true if it re-reads.
    await waitFor(() => expect(api.listRelationships).toHaveBeenCalledTimes(2));
  });

  it("a failed sibling removal touches no parent link and claims nothing was removed", async () => {
    vi.mocked(api.deleteRelationship).mockImplementation(async (_f, id) => {
      if (id === "sib") throw new ApiError(500, "boom");
    });
    const { user, dialog } = await openSiblingRemoval();
    await user.click(dialog.getByRole("checkbox", { name: "Mum — parent of Sam" }));
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    expect((await dialog.findByRole("alert")).textContent).toMatch(/can't tell whether this was deleted/);
    expect(vi.mocked(api.deleteRelationship).mock.calls).toEqual([["f1", "sib"]]);
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("Cancel deletes nothing", async () => {
    const { user, dialog } = await openSiblingRemoval();
    await user.click(dialog.getByRole("checkbox", { name: "Mum — parent of Sam" }));
    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.deleteRelationship).not.toHaveBeenCalled();
  });

  it("a tick from a cancelled attempt doesn't come back when the dialog reopens", async () => {
    const { user, dialog } = await openSiblingRemoval();
    await user.click(dialog.getByRole("checkbox", { name: "Mum — parent of Sam" }));
    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const reopened = await clickSiblingTrash(user);
    const boxes = reopened.getAllByRole("checkbox") as HTMLInputElement[];
    expect(boxes).toHaveLength(4);
    expect(boxes.every((b) => !b.checked)).toBe(true);
    await user.click(reopened.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Relationship removed"));
    expect(vi.mocked(api.deleteRelationship).mock.calls).toEqual([["f1", "sib"]]);
  });

  it("a second try after a lost answer still removes the ticked parent link", async () => {
    vi.mocked(api.deleteRelationship)
      .mockRejectedValueOnce(new NetworkError())
      .mockRejectedValueOnce(new ApiError(404, "relationship not found", undefined, true))
      .mockResolvedValue(undefined as never);
    const { user, dialog } = await openSiblingRemoval();
    const [parentLink] = dialog.getAllByRole("checkbox");
    await user.click(parentLink);
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await dialog.findByRole("alert");
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Relationship removed"));
    const sent = vi.mocked(api.deleteRelationship).mock.calls.map((c) => c[1]);
    expect(sent).toHaveLength(3);
    expect(sent.slice(0, 2)).toEqual(["sib", "sib"]);
    expect(sent[2]).not.toBe("sib");
  });

  it("stays open while the removal runs, even on Escape", async () => {
    let finish: () => void = () => {};
    vi.mocked(api.deleteRelationship).mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          finish = () => resolve();
        }),
    );
    const { user, dialog } = await openSiblingRemoval();
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(api.deleteRelationship).toHaveBeenCalledWith("f1", "sib"));
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { name: "Remove sibling link?" })).toBeTruthy();

    finish();
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Relationship removed"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("a parent link gets the plain confirm, with no shared-parent list", async () => {
    const user = userEvent.setup();
    mount();
    const [mumTrash] = await screen.findAllByRole("button", { name: "Remove Parent relationship" });
    await user.click(mumTrash);
    const dialog = within(await screen.findByRole("dialog", { name: "Remove parent link?" }));
    expect(
      dialog.getByText(/^Mum will no longer be recorded as Alex['’]s parent\.$/),
    ).toBeTruthy();
    expect(dialog.queryAllByRole("checkbox")).toEqual([]);
    expect(api.deleteRelationship).not.toHaveBeenCalled();
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(api.deleteRelationship).toHaveBeenCalledWith("f1", "mum-alex"));
  });

  it("lists shared parents only for a sibling link, not a partner who shares one", async () => {
    // Alex and Jo are partners who are both recorded as Pat's (step-)children: the pair DO share
    // a parent, so only the sibling check keeps the list out of this dialog.
    vi.mocked(api.listMembers).mockResolvedValue([
      ...members,
      person("jo", "Jo"),
      person("pat", "Pat"),
    ]);
    vi.mocked(api.listRelationships).mockResolvedValue([
      ...rels,
      edge("partner", "alex", "jo", "partner"),
      edge("pat-alex", "pat", "alex", "parent", { biological: false }),
      edge("pat-jo", "pat", "jo", "parent", { biological: false }),
    ]);
    const user = userEvent.setup();
    mount();
    await user.click(await screen.findByRole("button", { name: "Remove Partner relationship" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Remove partner link?" }));
    expect(
      dialog.getByText(/^Jo will no longer be recorded as Alex['’]s partner\.$/),
    ).toBeTruthy();
    expect(dialog.queryByText(/still be shown as siblings/)).toBeNull();
    expect(dialog.queryAllByRole("checkbox")).toEqual([]);
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Relationship removed"));
    expect(vi.mocked(api.deleteRelationship).mock.calls).toEqual([["f1", "partner"]]);
  });
});

describe("RelationshipsCard refusal", () => {
  it("shows why two people can't be full siblings and keeps the form editable", async () => {
    const reason = "These two have different parents recorded, so they can't be full siblings.";
    // Through the real client, so the error has the shape a server answer gives it.
    const fetched = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      new Response(JSON.stringify({ detail: reason }), {
        status: 422, headers: { "content-type": "application/json" },
      }));
    const user = userEvent.setup();
    mount();
    await user.selectOptions(await screen.findByLabelText("Relation"), "sibling");
    await user.selectOptions(screen.getByLabelText("Person"), "mum");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(await screen.findByText(new RegExp(reason))).toBeTruthy();
    expect(fetched).toHaveBeenCalled();
    await waitFor(() => expect(screen.getByLabelText<HTMLSelectElement>("Person").disabled).toBe(false));
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Add" }).disabled).toBe(false);
  });
});

describe("RelationshipsCard over failed reads", () => {
  const trash = () => screen.getByRole("button", { name: "Remove Sibling relationship" }) as HTMLButtonElement;

  it("never says there are no relationships when the read failed", async () => {
    vi.mocked(api.listRelationships).mockRejectedValue(new Error("offline"));
    mount();
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.queryByText(/No relationships yet/)).toBeNull();
  });

  it("keeps remove off, and names nobody Unknown, until the people have loaded", async () => {
    vi.mocked(api.listMembers).mockRejectedValueOnce(new Error("offline")).mockResolvedValue(members);
    mount();
    await screen.findByRole("alert");
    expect(trash().disabled).toBe(true);
    expect(screen.queryByText("Unknown")).toBeNull();
    expect(screen.queryByText(/Add another person to this family/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /Try again/ }));
    await waitFor(() => expect(trash().disabled).toBe(false));
    expect(screen.getAllByText("Sam").length).toBeGreaterThan(0);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("a failed refresh keeps the listed relationships and says they may be out of date", async () => {
    const qc = mount();
    await screen.findByRole("button", { name: "Remove Sibling relationship" });
    vi.mocked(api.listRelationships).mockRejectedValue(new Error("offline"));
    await act(() => qc.refetchQueries({ queryKey: ["relationships"] }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(trash()).toBeTruthy();
  });

  it("a removal that failed keeps the dialog and its ticks, ready to try again", async () => {
    vi.mocked(api.deleteRelationship).mockRejectedValueOnce(new ApiError(422, "no", undefined, true));
    const { user, dialog } = await openSiblingRemoval();
    await user.click(dialog.getAllByRole("checkbox")[0]);
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    expect((await dialog.findByRole("alert")).textContent).toMatch("no");
    expect((dialog.getAllByRole("checkbox")[0] as HTMLInputElement).checked).toBe(true);
    await user.click(dialog.getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(vi.mocked(api.deleteRelationship).mock.calls.map((c) => c[1])).toEqual(["sib", "sib", "mum-sam"]);
  });
});
