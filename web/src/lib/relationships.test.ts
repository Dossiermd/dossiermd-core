import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/family_relationships_v1.json";
import {
  NO_RELATIONSHIP,
  NO_RELATIONSHIP_LABEL,
  newMemberRelationship,
  RELATION_OPTIONS,
  RELATIONSHIP_ANCHOR_PLACEHOLDER,
  RELATIONSHIP_PLACEHOLDER,
  relationshipChoiceReady,
  relationshipPreview,
  sharedParentLinks,
  siblingIdsOf,
  UNSELECTED_RELATIONSHIP,
  type RelationOption,
} from "@/lib/relationships";
import type { Relationship } from "@/lib/types";

// Removing a sibling edge alone left the pair siblings — the tree
// infers siblings from any common parent — so the correction only looked done. The confirm
// dialog lists the stored parent links that keep them related; this is the helper it reads.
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

const ids = (rels: Relationship[]) => rels.map((r) => r.id);

// The "Also a parent of …" preview must name exactly who the server will touch
// (tests/test_tree_service.py pins the same cases on shared_parent_edges).
describe("siblingIdsOf", () => {
  const sharedDad = [edge("1", "dad", "kid1", "parent"), edge("2", "dad", "kid2", "parent")];

  it("names a sibling through one shared parent and a recorded full sibling", () => {
    expect(siblingIdsOf(sharedDad, "kid1")).toEqual(["kid2"]);
    expect(siblingIdsOf([edge("1", "a", "b", "sibling")], "b")).toEqual(["a"]);
  });

  it("leaves out a recorded half-sibling, an adoptive one and anyone with two parents", () => {
    expect(siblingIdsOf([...sharedDad, edge("3", "kid1", "kid2", "sibling", { half: true })], "kid1")).toEqual([]);
    expect(siblingIdsOf([edge("1", "a", "b", "sibling", { biological: false })], "a")).toEqual([]);
    expect(siblingIdsOf([...sharedDad, edge("3", "mum1", "kid1", "parent")], "kid2")).toEqual([]);
  });

  it("leaves out a half-sibling's own full siblings and anyone it would split from a full sibling", () => {
    const dad = ["kid1", "kid2", "kid3"].map((kid) => edge(`d-${kid}`, "dad", kid, "parent"));
    const full = edge("full", "kid2", "kid3", "sibling");
    expect(siblingIdsOf([...dad, full, edge("half", "kid1", "kid2", "sibling", { half: true })], "kid1")).toEqual([]);
    // kid3 has Mum too, so a new parent of kid1 can't also be kid2's.
    expect(siblingIdsOf([...dad, full, edge("m", "mum", "kid3", "parent")], "kid1")).toEqual([]);
    // The half link recorded on kid1's full sibling speaks for kid1.
    expect(siblingIdsOf([...dad, edge("f", "kid1", "kid2", "sibling"),
      edge("half", "kid2", "kid3", "sibling", { half: true })], "kid1")).toEqual(["kid2"]);
    // kid2 and kid3 are each other's half-siblings, so neither can be guessed.
    expect(siblingIdsOf([...dad, edge("half", "kid2", "kid3", "sibling", { half: true })], "kid1")).toEqual([]);
    // Also when the half link runs through a guess's full sibling.
    expect(siblingIdsOf([...dad, edge("d4", "dad", "kid4", "parent"), full,
      edge("half", "kid3", "kid4", "sibling", { half: true })], "kid1")).toEqual([]);
    // A third parent for kid1 is kid1's own.
    expect(siblingIdsOf([...dad, edge("m", "mum", "kid1", "parent")], "kid1")).toEqual([]);
    // kid3's parents already disagree with kid2's: still no guess.
    expect(siblingIdsOf([...dad.slice(0, 2), full, edge("x", "x", "kid3", "parent"),
      edge("y", "y", "kid3", "parent")], "kid1")).toEqual([]);
  });
});

describe("sharedParentLinks", () => {
  it("is empty when the two people have no parent in common", () => {
    const rels = [
      edge("s", "alex", "sam", "sibling"),
      edge("p1", "mum", "alex", "parent"),
      edge("p2", "dad", "sam", "parent"),
    ];
    expect(sharedParentLinks(rels, "alex", "sam")).toEqual([]);
  });

  it("lists one common parent's links into both people (a half-sibling pair)", () => {
    const rels = [
      edge("s", "alex", "sam", "sibling", { half: true }),
      edge("p1", "mum", "alex", "parent"),
      edge("p2", "dad", "alex", "parent"),
      edge("p3", "mum", "sam", "parent"),
    ];
    // Dad is only Alex's parent, so his link is not what keeps them related.
    expect(ids(sharedParentLinks(rels, "alex", "sam"))).toEqual(["p3", "p1"]);
  });

  it("lists both common parents' links, the second person's first", () => {
    const rels = [
      edge("s", "alex", "sam", "sibling"),
      edge("p1", "mum", "alex", "parent"),
      edge("p2", "dad", "alex", "parent"),
      edge("p3", "mum", "sam", "parent"),
      edge("p4", "dad", "sam", "parent"),
    ];
    expect(ids(sharedParentLinks(rels, "alex", "sam"))).toEqual(["p3", "p4", "p1", "p2"]);
    // Swapping the pair swaps whose links come first.
    expect(ids(sharedParentLinks(rels, "sam", "alex"))).toEqual(["p1", "p2", "p3", "p4"]);
  });

  it("includes adoptive (non-biological) parent links — they still make the pair siblings", () => {
    const rels = [
      edge("s", "alex", "sam", "sibling"),
      edge("p1", "mum", "alex", "parent"),
      edge("p3", "mum", "sam", "parent", { biological: false }),
    ];
    expect(ids(sharedParentLinks(rels, "alex", "sam"))).toEqual(["p3", "p1"]);
  });

  it("ignores non-parent edges and a common parent's links to anyone else", () => {
    const rels = [
      edge("s", "alex", "sam", "sibling"),
      // A partner or sibling of both is not a parent of either.
      edge("x1", "jo", "alex", "partner"),
      edge("x2", "jo", "sam", "partner"),
      edge("x3", "kim", "alex", "sibling"),
      edge("x4", "kim", "sam", "sibling"),
      edge("p1", "mum", "alex", "parent"),
      edge("p3", "mum", "sam", "parent"),
      // Mum's link to a third child is not part of this pair's correction.
      edge("p5", "mum", "robin", "parent"),
    ];
    expect(ids(sharedParentLinks(rels, "alex", "sam"))).toEqual(["p3", "p1"]);
  });
});

// Adding a person then relating them took two requests, so a
// failed relationship left an unlinked person behind a success toast. POST /members now takes the
// relationship in the same request; this builds its body for every option the forms offer.
describe("newMemberRelationship", () => {
  const option = (label: string): RelationOption => {
    const found = RELATION_OPTIONS.find((o) => o.label === label);
    if (!found) throw new Error(`no relation option ${label}`);
    return found;
  };
  const flags = { shareParents: true, biological: true };

  it.each([
    ["Father", "parent", true],
    ["Mother", "parent", true],
    ["Parent", "parent", true],
    ["Son", "parent", false],
    ["Daughter", "parent", false],
    ["Child", "parent", false],
    ["Brother", "sibling", true],
    ["Sister", "sibling", true],
    ["Sibling", "sibling", true],
    ["Husband", "partner", true],
    ["Wife", "partner", true],
    ["Partner", "partner", true],
  ] as const)("%s relates the new person to the chosen one", (label, relation, newIsParent) => {
    expect(newMemberRelationship(option(label), "me", flags)).toEqual({
      other_member_id: "me",
      relation_type: relation,
      new_is_parent: newIsParent,
      link_shared_parents: true,
      half: false,
      biological: true,
    });
  });

  it("covers every relation option the add forms offer (guard)", () => {
    expect(RELATION_OPTIONS.map((o) => o.label)).toEqual([
      "Father",
      "Mother",
      "Parent",
      "Son",
      "Daughter",
      "Child",
      "Brother",
      "Sister",
      "Sibling",
      "Husband",
      "Wife",
      "Partner",
    ]);
  });

  it("records a sibling added without shared parents as a half-sibling", () => {
    const body = newMemberRelationship(option("Sister"), "me", {
      shareParents: false,
      biological: true,
    });
    expect(body).toMatchObject({ link_shared_parents: false, half: true });
  });

  it("never marks a parent or child as a half relation", () => {
    for (const label of ["Mother", "Son"]) {
      const body = newMemberRelationship(option(label), "me", {
        shareParents: false,
        biological: true,
      });
      expect(body).toMatchObject({ link_shared_parents: false, half: false });
    }
  });

  it("carries an adoptive or step parent/sibling as non-biological", () => {
    for (const label of ["Father", "Daughter", "Brother"]) {
      expect(
        newMemberRelationship(option(label), "me", { shareParents: true, biological: false })
          .biological,
      ).toBe(false);
    }
  });

  it("always sends a partner as biological (a partner edge is non-genetic already)", () => {
    expect(
      newMemberRelationship(option("Wife"), "me", { shareParents: true, biological: false })
        .biological,
    ).toBe(true);
  });
});

// The relationship choice/copy contract shared with Android `ui/Relationships.kt` and
// iOS `UI/Relationships.swift`. Every expected value comes from the hand-written fixture, never
// from the production mapper.
describe("family_relationships_v1 fixture", () => {
  it("is version 1", () => {
    expect(fixture.version).toBe(1);
  });

  it("pins the sentinels and copy", () => {
    expect(UNSELECTED_RELATIONSHIP).toBe(fixture.unselected);
    expect(NO_RELATIONSHIP).toBe(fixture.no_edge);
    expect(RELATIONSHIP_PLACEHOLDER).toBe(fixture.copy.placeholder);
    expect(NO_RELATIONSHIP_LABEL).toBe(fixture.copy.no_edge_label);
    expect(RELATIONSHIP_ANCHOR_PLACEHOLDER).toBe(fixture.copy.anchor_placeholder);
    expect(relationshipPreview("", "Father", "Alex", true)).toBe(
      `${fixture.copy.empty_name} will be added as your father`,
    );
  });

  it("lists the twelve choices in order with their type, direction and sex", () => {
    expect(
      RELATION_OPTIONS.map((o) => ({
        label: o.label,
        relation_type: o.relation,
        new_is_parent: o.relation === "parent" ? (o.newIsParent ?? null) : null,
        sex: o.sex ?? null,
      })),
    ).toEqual(fixture.choices);
  });

  it.each(fixture.payloads.map((p) => [p.choice, p.share_parents, p.biological, p] as const))(
    "builds the atomic payload for %s (share parents %s, biological %s)",
    (_c, _s, _b, p) => {
      const opt = RELATION_OPTIONS.find((o) => o.label === p.choice)!;
      expect(
        newMemberRelationship(opt, p.target, { shareParents: p.share_parents, biological: p.biological }),
      ).toEqual(p.expected);
    },
  );

  it.each(fixture.previews.map((p) => [p.expected, p] as const))("previews %s", (_e, p) => {
    expect(relationshipPreview(p.name, p.term, p.anchor, p.anchor_is_you)).toBe(p.expected);
  });

  it.each(fixture.ready.map((r) => [r.choice, r.anchor, r.expected, r] as const))(
    "choice %j with anchor %j is ready: %s",
    (_c, _a, _e, r) => {
      expect(relationshipChoiceReady(r.choice, r.anchor, r.members)).toBe(r.expected);
    },
  );

  it("requires an intentional relationship and valid anchor", () => {
    expect(relationshipChoiceReady("", "alex", ["alex"])).toBe(false);
    expect(relationshipChoiceReady("Father", "foreign", ["alex"])).toBe(false);
    expect(relationshipChoiceReady("Father", "alex", ["alex"])).toBe(true);
    expect(relationshipChoiceReady("none", "", ["alex"])).toBe(true);
  });
});
