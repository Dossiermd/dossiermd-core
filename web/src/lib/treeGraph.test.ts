import { describe, expect, it } from "vitest";
import { connectedTreeToGraphData, TREE_GROUP_COPY, treeGroup } from "@/lib/treeGraph";
import type { ConnectedTree, ConnectedTreeNode } from "@/lib/types";

describe("treeGroup", () => {
  it("files anyone with a blood degree by that degree, the root included", () => {
    expect(treeGroup({ degree: 0, generation: 0 })).toEqual({ kind: "blood", degree: 0 });
    expect(treeGroup({ degree: 1, generation: -1 })).toEqual({ kind: "blood", degree: 1 });
    expect(treeGroup({ degree: 3, generation: null })).toEqual({ kind: "blood", degree: 3 });
  });

  it("files partners, in-laws and step-relatives a recorded path reaches as family", () => {
    for (const generation of [-1, 0, 1]) {
      expect(treeGroup({ degree: null, generation })).toEqual({ kind: "family" });
    }
  });

  it("files someone no recorded relationship reaches as unlinked", () => {
    expect(treeGroup({ degree: null, generation: null })).toEqual({ kind: "unlinked" });
  });

  it("uses the frozen headings and never calls anyone unrelated", () => {
    expect(TREE_GROUP_COPY.family.title).toBe("Other family");
    expect(TREE_GROUP_COPY.unlinked.title).toBe("Not yet connected");
    expect(TREE_GROUP_COPY.family.note).toMatch(
      /^In your tree, but not counted as blood relatives — so their conditions don['’]t change your hereditary picture\.$/,
    );
    expect(TREE_GROUP_COPY.unlinked.note).toMatch(
      /^Not linked to you in the tree yet\. Open their profile to add how they['’]re related\.$/,
    );
    const copy = JSON.stringify(TREE_GROUP_COPY);
    expect(copy).not.toMatch(/unrelated/i);
  });
});

describe("connectedTreeToGraphData badges", () => {
  const node = (logical_id: string, representations: ConnectedTreeNode["representations"]) =>
    ({
      logical_id,
      display_name: logical_id,
      sex: null,
      birth_year: null,
      is_deceased: false,
      degree: 2,
      generation: -2,
      relation: null,
      representations,
    }) satisfies ConnectedTreeNode;
  const tree: ConnectedTree = {
    root_logical_id: "root",
    units: [
      { family_id: "fam-mine", name: "Rivera family" },
      { family_id: "fam-direct", name: "Vale family" },
    ],
    nodes: [
      node("root", [{ family_id: "fam-mine", member_id: "m-root", is_self: true, has_photo: false }]),
      node("direct", [{ family_id: "fam-direct", member_id: "m-d", is_self: false, has_photo: false }]),
      // A blood relative who lives only in a farther household: the server never sends that
      // household's id, so they arrive with no representation at all.
      node("farther", []),
      { ...node("sealed", [{ family_id: "fam-direct", member_id: "m-s", is_self: false, has_photo: false }]), display_name: null },
      { ...node("sealed-farther", []), display_name: null },
    ],
    edges: [],
  };
  const byId = (id: string) => connectedTreeToGraphData(tree, "fam-mine").nodes.find((n) => n.id === id)!;

  it("guard: a person in this family has no badge and links to their own member id", () => {
    expect(byId("root").badge).toBeNull();
    expect(byId("root").ownMemberId).toBe("m-root");
  });

  it("guard: a person in a linked family carries that family's name", () => {
    expect(byId("direct").badge).toBe("Vale family");
    expect(byId("direct").ownMemberId).toBeNull();
  });

  it("a person with no representation still reads as from another family", () => {
    expect(byId("farther").badge).toBe("another family");
    expect(byId("farther").ownMemberId).toBeNull();
  });

  it("says whose relative someone is when their name can't be read, once", () => {
    expect([byId("sealed").display_name, byId("sealed").badge]).toEqual(["Relative from Vale family", null]);
    expect([byId("sealed-farther").display_name, byId("sealed-farther").badge]).toEqual([
      "Relative from another family",
      null,
    ]);
  });
});
