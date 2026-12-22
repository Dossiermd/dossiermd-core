import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { ConnectedTree, ConnectedTreeNode } from "@/lib/types";
import { ConnectedFamilyCard, ConnectedFamilyList, treeReadFailed } from "./ConnectedFamilyCard";

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {
    constructor(
      public status: number,
      message: string,
    ) {
      super(message);
    }
  },
  api: { connectedTree: vi.fn() },
}));
// The SVG layout is irrelevant here; the card only has to get past its lazy import.
vi.mock("@/components/FamilyTreeGraph", () => ({ FamilyTreeGraph: () => null }));

type Rep = ConnectedTreeNode["representations"][number];
const rep = (family_id: string, member_id: string): Rep => ({
  family_id,
  member_id,
  is_self: false,
  has_photo: false,
});
function node(
  logical_id: string,
  display_name: string,
  fields: Pick<ConnectedTreeNode, "degree" | "generation" | "relation" | "representations">,
): ConnectedTreeNode {
  return { logical_id, display_name, sex: null, birth_year: null, is_deceased: false, ...fields };
}

const tree: ConnectedTree = {
  root_logical_id: "root",
  units: [
    { family_id: "fam-mine", name: "Rivera family" },
    { family_id: "fam-vale", name: "Vale family" },
  ],
  nodes: [
    node("root", "Jamie Rivera", {
      degree: 0,
      generation: 0,
      relation: null,
      representations: [rep("fam-mine", "m-jamie")],
    }),
    // Lives in this family (and is linked into the Vale family too).
    node("nora", "Nora Rivera", {
      degree: 1,
      generation: -1,
      relation: "Mother",
      representations: [rep("fam-mine", "m-nora"), rep("fam-vale", "v-nora")],
    }),
    // Lives only in the directly linked Vale family.
    node("pat", "Pat Vale", {
      degree: 2,
      generation: -2,
      relation: "Grandfather",
      representations: [rep("fam-vale", "v-pat")],
    }),
    // A blood relative who lives only in a farther household: the server never sends that
    // household's id, so no representation arrives at all.
    node("quinn", "Quinn Hale", {
      degree: 3,
      generation: 0,
      relation: "Cousin",
      representations: [],
    }),
    // No recorded relationship reaches them at all. Listed BEFORE Alex on purpose: the List
    // must still put "Not yet connected" last, whatever order the server sends.
    node("casey", "Casey Morgan", {
      degree: null,
      generation: null,
      relation: null,
      representations: [rep("fam-mine", "m-casey")],
    }),
    // Reached by a recorded path, but no blood degree and no derivable kinship label.
    node("alex", "Alex Vale", {
      degree: null,
      generation: 0,
      relation: null,
      representations: [rep("fam-vale", "v-alex")],
    }),
  ],
  edges: [],
};

function renderList() {
  render(
    <MemoryRouter>
      <ConnectedFamilyList tree={tree} familyId="fam-mine" />
    </MemoryRouter>,
  );
}

/** The chip that carries `name` (a link or a plain span). */
const chip = (name: string) => screen.getByText(name).closest("a, span") as HTMLElement;

describe("ConnectedFamilyList", () => {
  it("a relative with a record in this family opens their profile; one who lives only in another family is not a link", () => {
    renderList();
    const nora = screen.getByRole("link", { name: /Nora Rivera/ });
    expect(nora.getAttribute("href")).toBe("/people/m-nora");
    expect(nora.className).toContain("focus-visible:ring-2");

    expect(screen.queryByRole("link", { name: /Pat Vale/ })).toBeNull();
    expect(within(chip("Pat Vale")).getByText("Vale family")).toBeTruthy();
    // Only people in THIS family are links — never an id from another unit.
    const hrefs = screen.getAllByRole("link").map((a) => a.getAttribute("href"));
    expect(hrefs.sort()).toEqual(["/people/m-casey", "/people/m-nora"]);
  });

  it("a relative with no representation is not a link and is badged 'another family'", () => {
    renderList();
    expect(screen.queryByRole("link", { name: /Quinn Hale/ })).toBeNull();
    expect(within(chip("Quinn Hale")).getByText("another family")).toBeTruthy();
  });

  it("an unlinked person is never labelled an in-law", () => {
    renderList();
    expect(screen.queryByText("In-laws & partners")).toBeNull();
    const unlinked = screen.getByText("Not yet connected").parentElement!;
    expect(within(unlinked).getByText("Casey Morgan")).toBeTruthy();
    expect(within(unlinked).queryByText("Alex Vale")).toBeNull();
    const family = screen.getByText("Other family").parentElement!;
    expect(within(family).getByText("Alex Vale")).toBeTruthy();
    expect(within(family).queryByText("Casey Morgan")).toBeNull();
  });

  it("each group is a region named by its heading", () => {
    renderList();
    const names = ["Mother", "Grandfather", "Cousin", "Other family", "Not yet connected"];
    expect(screen.getAllByRole("region")).toHaveLength(names.length);
    for (const name of names) expect(screen.getByRole("region", { name })).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "Mother" })).getByText("Nora Rivera")).toBeTruthy();
  });

  it("group labels are headings, blood relatives nearest first and 'Not yet connected' last", () => {
    renderList();
    const headings = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(headings).toEqual(["Mother", "Grandfather", "Cousin", "Other family", "Not yet connected"]);
  });
});

// Verbatim.
const PARTIAL_NOTE =
  "Only the closest linked families are shown, so some more distant relatives are missing from this tree.";

// Both /tree and /tree/connected resolve their root from the caller's own person row, so a login
// with no person in the family (a nameless invite before claim-self) gets a 400 from BOTH — an
// answer, not a failed read. People & tree and this card read both through this one helper.
describe("treeReadFailed", () => {
  it("a 400 (no person record to root the tree at) is not a failed read", () => {
    const error = new ApiError(400, "no person record for caller in this unit; pass root_member_id explicitly");
    expect(treeReadFailed({ isError: true, error })).toBe(false);
  });

  // Guard: only that answer is exempt — every other failure still says so.
  it("any other failure is a failed read", () => {
    expect(treeReadFailed({ isError: true, error: new Error("offline") })).toBe(true);
    expect(treeReadFailed({ isError: true, error: new ApiError(500, "boom") })).toBe(true);
    expect(treeReadFailed({ isError: true, error: new ApiError(422, "bad query") })).toBe(true);
    expect(treeReadFailed({ isError: true, error: new ApiError(403, "no access") })).toBe(true);
    expect(treeReadFailed({ isError: false, error: null })).toBe(false);
  });
});

describe("ConnectedFamilyCard", () => {
  function mountCard() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ConnectedFamilyCard familyId="fam-mine" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    /** Resolves once the connected-tree read has settled AND the card has re-rendered, so an
     *  "renders nothing" assertion can't pass merely because nothing has arrived yet. */
    const settled = async () => {
      await waitFor(() =>
        expect(qc.getQueryState(["connected-tree", "fam-mine"])?.status).not.toBe("pending"),
      );
      await act(async () => {});
    };
    return { ...view, settled };
  }

  beforeEach(() => {
    vi.mocked(api.connectedTree).mockReset();
  });

  // The server stopped at its linked-family budget, so the tree is partial — say so,
  // without ever counting what was left out.
  it("says the tree is partial when the server cut it at its linked-family budget", async () => {
    vi.mocked(api.connectedTree).mockResolvedValue({ ...tree, truncated: true });
    mountCard();
    const note = await screen.findByRole("note");
    expect(note.textContent).toBe(PARTIAL_NOTE);
    expect(note.textContent).not.toMatch(/\d/);
    // It closes the card content, after the graph …
    expect(note.nextElementSibling).toBeNull();
    // … and after the list.
    await userEvent.click(screen.getByRole("button", { name: /List/ }));
    const listNote = await screen.findByRole("note");
    expect(listNote.textContent).toBe(PARTIAL_NOTE);
    expect(listNote.nextElementSibling).toBeNull();
    const lastGroup = screen.getByRole("heading", { name: "Not yet connected" });
    expect(lastGroup.compareDocumentPosition(listNote) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  // Guard: a complete tree carries no partial-tree note.
  it("shows no partial-tree note when the tree is complete", async () => {
    vi.mocked(api.connectedTree).mockResolvedValue({ ...tree, truncated: false });
    mountCard();
    expect(await screen.findByText("Connected family")).toBeTruthy();
    expect(screen.queryByRole("note")).toBeNull();
  });

  // A failed read must never look like "not connected" (an absent card).
  it("a failed read says so and Try again refetches", async () => {
    vi.mocked(api.connectedTree)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ ...tree, truncated: false });
    mountCard();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load the combined family tree/);
    expect(alert.textContent).not.toMatch(/offline/);
    await userEvent.click(screen.getByRole("button", { name: /Try again/ }));
    expect(await screen.findByText("Connected family")).toBeTruthy();
    expect(api.connectedTree).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  // Guard: a login with no person record in this family (joined through an invite that named
  // nobody) gets a 400 — there is no tree to root, which is an answer, not a failed read.
  it("a caller with no person record to root the tree at gets no card and no error", async () => {
    vi.mocked(api.connectedTree).mockRejectedValue(
      new ApiError(400, "no person record for caller; pass root_member_id"),
    );
    const { container, settled } = mountCard();
    await settled();
    expect(container.textContent).toBe("");
  });

  // Guard: a family linked to nobody still gets no card at all.
  it("renders nothing when the family isn't linked to another", async () => {
    vi.mocked(api.connectedTree).mockResolvedValue({ ...tree, units: [tree.units[0]] });
    const { container, settled } = mountCard();
    await settled();
    expect(container.textContent).toBe("");
  });
});
