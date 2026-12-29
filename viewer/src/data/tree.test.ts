/**
 * The tree walk, ported from `app/services/tree.py`.
 *
 * The three rules worth pinning are the ones a port gets wrong: a spouse is not a blood
 * relative, partners share a generation row anyway, and kinship is named closest-first.
 */
import type { Relationship } from "@/lib/types";
import { treeToGraphData } from "@/lib/treeGraph";
import { describe, expect, it } from "vitest";
import { FIXTURES, MAYA, THEO } from "~/test/fixtures";
import blended from "../../../tests/fixtures/blended_family_degrees_v1.json";
import hereditary from "../../../tests/fixtures/hereditary_report_v1.json";
import type { MemberRow } from "./datasets";
import { buildTreeResponse, hereditaryRisk } from "./tree";

let seq = 0;
function rel(
  from: string,
  to: string,
  relation_type: Relationship["relation_type"],
  over: Partial<Relationship> = {},
): Relationship {
  seq += 1;
  return {
    id: `rel-${seq}`,
    from_member_id: from,
    to_member_id: to,
    relation_type,
    note: null,
    half: false,
    biological: true,
    ...over,
  };
}

function member(id: string, over: Partial<MemberRow> = {}): MemberRow {
  return {
    id,
    display_name: id,
    relationship_label: null,
    sex: null,
    birth_year: null,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    is_self: false,
    journal_visibility: "private",
    slug: id,
    photo_path: null,
    photo_content_type: null,
    ...over,
  };
}

describe("the archive's family tree", () => {
  it("roots on the archive's own person and names the relation", () => {
    const tree = buildTreeResponse(FIXTURES.members, FIXTURES.relationships);
    expect(tree.root_member_id).toBe(MAYA);
    const theo = tree.nodes.find((n) => n.id === THEO);
    expect(theo?.relation).toBe("Son");
    expect(theo?.degree).toBe(1);
    expect(theo?.generation).toBe(1);
    // The root is generation 0 and degree 0 — the row everyone else is placed against.
    const maya = tree.nodes.find((n) => n.id === MAYA);
    expect([maya?.degree, maya?.generation]).toEqual([0, 0]);
  });

  it("carries the archive's own answer for a photo, since no archive exports has_photo", () => {
    const tree = buildTreeResponse(FIXTURES.members, FIXTURES.relationships);
    expect(tree.nodes.find((n) => n.id === MAYA)?.has_photo).toBe(true);
    expect(tree.nodes.find((n) => n.id === THEO)?.has_photo).toBe(false);
  });

  it("never counts a spouse or an in-law as a blood relative", () => {
    const members = [
      member("me", { is_self: true }),
      member("spouse", { sex: "female" }),
      member("child"),
      member("mother-in-law", { sex: "female" }),
    ];
    const tree = buildTreeResponse(members, [
      rel("me", "child", "parent"),
      rel("spouse", "child", "parent"),
      rel("me", "spouse", "partner"),
      rel("mother-in-law", "spouse", "parent"),
    ]);
    const by = (id: string) => tree.nodes.find((n) => n.id === id);
    expect(by("child")?.degree).toBe(1);
    // Reaching the spouse would mean descending to the shared child and climbing back up.
    expect(by("spouse")?.degree).toBeNull();
    expect(by("mother-in-law")?.degree).toBeNull();
    // …but they are still NAMED, and still placed on a row.
    expect(by("spouse")?.relation).toBe("Wife");
    expect(by("mother-in-law")?.relation).toBe("Mother-in-law");
    expect(by("spouse")?.generation).toBe(0);
    expect(by("mother-in-law")?.generation).toBe(-1);
  });

  it("names half and adoptive links as what they are", () => {
    const members = [
      member("me", { is_self: true }),
      member("half", { sex: "male" }),
      member("step-dad", { sex: "male" }),
    ];
    const tree = buildTreeResponse(members, [
      rel("me", "half", "sibling", { half: true }),
      rel("step-dad", "me", "parent", { biological: false }),
    ]);
    const by = (id: string) => tree.nodes.find((n) => n.id === id);
    expect(by("half")?.relation).toBe("Half-brother");
    expect(by("step-dad")?.relation).toBe("Adoptive father");
    // A non-biological edge is drawn and placed, but carries no blood.
    expect(by("step-dad")?.degree).toBeNull();
    expect(by("step-dad")?.generation).toBe(-1);
  });

  it("names a blended family: children of a shared step-parent are siblings", () => {
    // Mirrors `classify_relations` in app/services/tree.py, which builds `children_of` from
    // EVERY parent row (bio or not) and then infers "children of one parent are siblings".
    // So a step-parent's own child is named a plain sibling — only an EXPLICIT
    // non-biological sibling row reads "Adopted sister" — while carrying no blood.
    const members = [
      member("me", { is_self: true }),
      member("mum", { sex: "female" }),
      member("step-dad", { sex: "male" }),
      member("step-sis", { sex: "female" }),
      member("step-aunt", { sex: "female" }),
    ];
    const tree = buildTreeResponse(members, [
      rel("mum", "me", "parent"),
      rel("step-dad", "me", "parent", { biological: false }),
      rel("step-dad", "step-sis", "parent"),
      rel("step-aunt", "step-dad", "sibling"),
    ]);
    const by = (id: string) => tree.nodes.find((n) => n.id === id);
    expect(by("step-sis")?.relation).toBe("Sister");
    expect(by("step-dad")?.relation).toBe("Adoptive father");
    // Naming reaches through the step link the same way the backend does.
    expect(by("step-aunt")?.relation).toBe("Aunt");
    // …and none of it is blood: only the biological mother is a relative.
    expect(by("mum")?.degree).toBe(1);
    expect(by("step-sis")?.degree).toBeNull();
    expect(by("step-dad")?.degree).toBeNull();
    expect(by("step-aunt")?.degree).toBeNull();
    // The step-sister still sits on the reader's own row.
    expect(by("step-sis")?.generation).toBe(0);
  });

  it("keeps a real half-sibling as blood while naming them as half", () => {
    const members = [
      member("me", { is_self: true }),
      member("dad", { sex: "male" }),
      member("half-bro", { sex: "male" }),
    ];
    const tree = buildTreeResponse(members, [
      rel("dad", "me", "parent"),
      rel("dad", "half-bro", "parent"),
      rel("me", "half-bro", "sibling", { half: true }),
    ]);
    const half = tree.nodes.find((n) => n.id === "half-bro");
    expect(half?.relation).toBe("Half-brother");
    expect(half?.degree).toBe(1);
  });

  it("prefers the closest kinship when two paths describe the same person", () => {
    const members = [member("me", { is_self: true }), member("mum", { sex: "female" }), member("gran", { sex: "female" })];
    const tree = buildTreeResponse(members, [
      rel("mum", "me", "parent"),
      rel("gran", "mum", "parent"),
    ]);
    expect(tree.nodes.find((n) => n.id === "mum")?.relation).toBe("Mother");
    expect(tree.nodes.find((n) => n.id === "gran")?.relation).toBe("Grandmother");
    expect(tree.nodes.find((n) => n.id === "gran")?.generation).toBe(-2);
  });

  it("drops an edge to somebody this archive doesn't list", () => {
    const tree = buildTreeResponse([member("me", { is_self: true })], [
      rel("me", "not-in-this-archive", "parent"),
    ]);
    expect(tree.edges).toEqual([]);
  });

  it("collapses a symmetric edge recorded from both sides", () => {
    const members = [member("me", { is_self: true }), member("sis", { sex: "female" })];
    const tree = buildTreeResponse(members, [
      rel("me", "sis", "sibling"),
      rel("sis", "me", "sibling"),
    ]);
    expect(tree.edges).toHaveLength(1);
  });

  // The backend's `compute_tree` reads the same vectors (tests/test_tree_service.py): a half
  // sibling is degree 1, but the walk never climbs into the half-sibling's OTHER parent.
  describe.each(blended.cases)("blended family: $name", (c) => {
    it("gives the backend's degrees", () => {
      const edges = c.edges.map((e) =>
        rel(e.from, e.to, e.type as Relationship["relation_type"], {
          half: "half" in e ? Boolean(e.half) : false,
          biological: "biological" in e ? Boolean(e.biological) : true,
        }),
      );
      const tree = buildTreeResponse(
        c.people.map((id) => member(id, { is_self: id === c.root })),
        edges,
        c.root,
      );
      const got = Object.fromEntries(tree.nodes.map((n) => [n.id, n.degree]));
      expect(got).toEqual(c.degrees);
    });
  });

  it("feeds web's own graph adapter without a single change to it", () => {
    const graph = treeToGraphData(buildTreeResponse(FIXTURES.members, FIXTURES.relationships));
    expect(graph.rootId).toBe(MAYA);
    expect(graph.nodes.map((n) => n.id).sort()).toEqual([MAYA, THEO].sort());
    expect(graph.edges).toEqual([
      { from: MAYA, to: THEO, relation_type: "parent" },
    ]);
    expect(graph.nodes.find((n) => n.id === MAYA)?.isRoot).toBe(true);
  });
});

describe("hereditary conditions for the report", () => {
  it("lists what the server's report lists for the shared family", () => {
    const items = hereditaryRisk(
      hereditary.members.map((m) => member(m.key, { sex: m.sex as MemberRow["sex"] })),
      hereditary.relationships.map((r) =>
        rel(r.from, r.to, r.type as Relationship["relation_type"], { half: r.half ?? false, biological: r.biological ?? true }),
      ),
      hereditary.records.map(({ member: person, ...fields }, i) => ({
        ...FIXTURES.records[1], id: `rec-${i}`, member_id: person, is_hereditary: true, exclude_from_processing: false,
        inheritance_pattern: null, occurred_on: null, date_precision: fields.occurred_on ? "day" : "unknown", occurred_year: null,
        onset_age_years: null, onset_age_precision: "unknown", ...fields,
      }) as (typeof FIXTURES.records)[number]),
      hereditary.subject,
    );
    const keys = Object.keys(hereditary.expected[0]) as (keyof (typeof items)[number])[];
    expect(items.map((item) => Object.fromEntries(keys.map((k) => [k, item[k]])))).toEqual(hereditary.expected);
    expect(items.every((item) => item.relative_name === null)).toBe(true);
  });
});
