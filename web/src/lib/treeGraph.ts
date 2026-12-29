import { relativeName } from "@/lib/linkedNames";
import type { ConnectedTree, RelationType, TreeResponse } from "@/lib/types";

/**
 * Normalised input to {@link FamilyTreeGraph} so the SAME layout + rendering serves
 * both the single-unit tree (`/tree`) and the cross-unit connected tree
 * (`/tree/connected`). These adapters live in their own module (no React/heavy
 * imports) so call sites can map their data without eagerly loading the lazy graph
 * chunk. `ownMemberId` is the person's member id in the *viewing* unit (drives the
 * photo avatar + person-page link); cross-unit people have none → generated avatar,
 * no link, and a badge with their family's name (or "another family" when none is sent).
 */
export interface GraphNode {
  id: string; // unique node key (member id, or logical id for the connected tree)
  display_name: string;
  generation: number | null;
  degree: number | null;
  relation: string | null;
  relationshipLabel: string | null;
  birthYear: number | null;
  sex: string | null; // biological sex — drives the pedigree symbol (square/circle/diamond)
  isDeceased: boolean;
  isRoot: boolean;
  ownMemberId: string | null;
  hasPhoto: boolean;
  badge: string | null;
}
export interface GraphEdge {
  from: string;
  to: string;
  relation_type: RelationType;
}
export interface GraphData {
  rootId: string;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

/** Adapt the single-unit `/tree` response to the shared graph shape. */
export function treeToGraphData(tree: TreeResponse): GraphData {
  return {
    rootId: tree.root_member_id,
    nodes: tree.nodes.map((n) => ({
      id: n.id,
      display_name: n.display_name,
      generation: n.generation,
      degree: n.degree,
      relation: n.relation,
      relationshipLabel: n.relationship_label,
      birthYear: n.birth_year,
      sex: n.sex,
      isDeceased: n.is_deceased,
      isRoot: n.id === tree.root_member_id,
      ownMemberId: n.id,
      hasPhoto: n.has_photo,
      badge: null,
    })),
    edges: tree.edges.map((e) => ({
      from: e.from_member_id,
      to: e.to_member_id,
      relation_type: e.relation_type,
    })),
  };
}

/** Adapt the cross-unit `/tree/connected` response to the shared graph shape. A node
 *  with a record in the viewing unit shows that person's photo + links to their page;
 *  a relative who lives only in another unit shows a generated avatar + a badge with
 *  their family's name. */
export function connectedTreeToGraphData(tree: ConnectedTree, familyId: string): GraphData {
  const unitName = (id: string) =>
    tree.units.find((u) => u.family_id === id)?.name ?? "another family";
  return {
    rootId: tree.root_logical_id,
    nodes: tree.nodes.map((n) => {
      const mine = n.representations.find((r) => r.family_id === familyId);
      const other = n.representations.find((r) => r.family_id !== familyId);
      const family = other ? unitName(other.family_id) : "another family";
      return {
        id: n.logical_id,
        display_name: relativeName(n.display_name, family),
        generation: n.generation,
        degree: n.degree,
        relation: n.relation,
        relationshipLabel: null,
        birthYear: n.birth_year,
        sex: n.sex,
        isDeceased: n.is_deceased,
        isRoot: n.logical_id === tree.root_logical_id,
        ownMemberId: mine?.member_id ?? null,
        hasPhoto: mine?.has_photo ?? false,
        // The server sends no representation for a blood relative who lives only in a
        // farther household (whose identity is withheld), so "no row here and
        // none elsewhere" still means another family — never guess which one.
        // The stand-in for a name already says the family.
        badge: mine || !n.display_name ? null : family,
      };
    }),
    edges: tree.edges.map((e) => ({
      from: e.from_logical_id,
      to: e.to_logical_id,
      relation_type: e.relation_type,
    })),
  };
}

/**
 * Which List group a tree person belongs to. `degree` is a BLOOD degree within
 * the server's max_degree; `generation` is set whenever some recorded relationship path
 * (parent, sibling or partner edges) reaches the root. So a person with a generation but no
 * degree is family — a partner, in-law, step-relative, or a blood relative beyond max_degree —
 * and one with neither simply has no relationship recorded yet. Never present anyone as
 * unrelated: the data can't tell "not related" from "not recorded" or "beyond the cap".
 * Twin: Android/iOS TreeList group degree-less people by `relation` today (tracked as an issue).
 */
export type TreeGroup = { kind: "blood"; degree: number } | { kind: "family" } | { kind: "unlinked" };

export function treeGroup(n: { degree: number | null; generation: number | null }): TreeGroup {
  if (n.degree != null) return { kind: "blood", degree: n.degree };
  if (n.generation != null) return { kind: "family" };
  return { kind: "unlinked" };
}

/** Headings + notes for the two non-blood List groups (blood groups use `degreeLabel`). */
export const TREE_GROUP_COPY: {
  readonly family: { title: string; note: string };
  readonly unlinked: { title: string; note: string };
} = {
  family: {
    title: "Other family",
    note: "In your tree, but not counted as blood relatives — so their conditions don't change your hereditary picture.",
  },
  unlinked: {
    title: "Not yet connected",
    note: "Not linked to you in the tree yet. Open their profile to add how they're related.",
  },
};
