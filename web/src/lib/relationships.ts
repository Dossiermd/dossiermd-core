import { ApiError } from "./api";
import type { Schemas } from "./schema";
import type { BiologicalSex, Relationship, RelationType } from "./types";

/**
 * Direct relationships you can set while adding a person, relative to a chosen
 * member. Only parent / sibling / partner are edges in the model — indirect
 * relations (grandparent, aunt, niece, …) are expressed by relating to the right
 * person (e.g. add a grandmother as "Mother of <your parent>"). Gendered terms
 * pre-fill sex at birth.
 */
export interface RelationOption {
  label: string;
  relation: RelationType;
  // For a parent edge: is the NEW person the parent (true) or the child (false)?
  newIsParent?: boolean;
  sex?: BiologicalSex; // inferred, pre-selected, still editable
}

export const RELATION_OPTIONS: RelationOption[] = [
  { label: "Father", relation: "parent", newIsParent: true, sex: "male" },
  { label: "Mother", relation: "parent", newIsParent: true, sex: "female" },
  { label: "Parent", relation: "parent", newIsParent: true },
  { label: "Son", relation: "parent", newIsParent: false, sex: "male" },
  { label: "Daughter", relation: "parent", newIsParent: false, sex: "female" },
  { label: "Child", relation: "parent", newIsParent: false },
  { label: "Brother", relation: "sibling", sex: "male" },
  { label: "Sister", relation: "sibling", sex: "female" },
  { label: "Sibling", relation: "sibling" },
  { label: "Husband", relation: "partner", sex: "male" },
  { label: "Wife", relation: "partner", sex: "female" },
  { label: "Partner", relation: "partner" },
];

/**
 * The `relationship` of a POST /members body: relates the person being created to `targetId`
 * in the SAME request, so a failure saves nothing — never a person without the link they were
 * added for. The server resolves the direction from `new_is_parent`.
 */
export function newMemberRelationship(
  opt: RelationOption,
  targetId: string,
  flags: { shareParents: boolean; biological: boolean },
): Schemas["NewMemberRelationship"] {
  return {
    other_member_id: targetId,
    relation_type: opt.relation,
    new_is_parent: opt.newIsParent ?? true,
    link_shared_parents: flags.shareParents,
    // A sibling added without sharing parents is recorded as a half-sibling, so parents added
    // later skip them too.
    half: opt.relation === "sibling" && !flags.shareParents,
    // Parent/sibling links can be adoptive or step; a partner link is non-genetic already.
    biological: opt.relation === "partner" ? true : flags.biological,
  };
}

/**
 * The relationship choice/copy contract. Twin: Android `ui/Relationships.kt` ↔ iOS
 * `UI/Relationships.swift`, all three pinned by `tests/fixtures/family_relationships_v1.json`.
 * A choice is `UNSELECTED_RELATIONSHIP` (nothing picked yet — never a silent first option),
 * `NO_RELATIONSHIP` (deliberately "No relationship recorded", which sends no relationship
 * object), or a `RELATION_OPTIONS` label.
 */
export const UNSELECTED_RELATIONSHIP = "";
export const NO_RELATIONSHIP = "none";
export const RELATIONSHIP_PLACEHOLDER = "Choose relationship";
export const NO_RELATIONSHIP_LABEL = "No relationship recorded";
/** The "Of" picker's placeholder: nobody is preselected as the anchor of a direct choice. */
export const RELATIONSHIP_ANCHOR_PLACEHOLDER = "Choose person";

/** The sentence shown once a direct choice or the explicit no-edge choice is made. */
export function relationshipPreview(
  name: string,
  term: string,
  anchorName: string,
  anchorIsYou: boolean,
): string {
  const person = name.trim() || "This person";
  if (term === NO_RELATIONSHIP) return `${person} will be added with no relationship recorded`;
  const possessive = anchorIsYou ? "your" : `${anchorName}'s`;
  return `${person} will be added as ${possessive} ${term.toLowerCase()}`;
}

/**
 * True once the choice can be saved: the explicit no-edge choice always can; a direct choice
 * needs a known option AND an anchor from the current family roster.
 */
export function relationshipChoiceReady(
  choice: string,
  anchorId: string,
  memberIds: readonly string[],
): boolean {
  if (choice === NO_RELATIONSHIP) return true;
  if (!RELATION_OPTIONS.some((o) => o.label === choice)) return false;
  return anchorId !== "" && memberIds.includes(anchorId);
}

/** Ids of a member's parents (stored parent edges where they are the child). */
export function parentIdsOf(rels: Relationship[], memberId: string): string[] {
  return rels
    .filter((r) => r.relation_type === "parent" && r.biological !== false && r.to_member_id === memberId)
    .map((r) => r.from_member_id);
}

/** The server's own sentence for a relationship it refuses as a correctable 422 (full siblings
 *  with different parents), or null. A validation list is not a sentence for the person. */
export function relationshipRefusal(error: unknown): string | null {
  return error instanceof ApiError && error.isApiResponse && error.status === 422
    && typeof error.detail === "string" ? error.detail : null;
}

/**
 * Ids of the siblings a new parent of `memberId` also reaches: explicit sibling edges plus
 * implicit ones (anyone sharing a parent). Never a recorded half-sibling of the child or of the
 * child's full siblings (nor that person's own full siblings), someone who already has two
 * parents, or someone whose recorded full sibling's parents rule it out. Mirrors the backend's `shared_parent_edges` so the "shared parents" prompt
 * previews exactly who the change will touch.
 */
export function siblingIdsOf(all: Relationship[], memberId: string): string[] {
  const rels = all.filter((r) => r.biological !== false);
  const siblings = (id: string, half: boolean) => rels
    .filter((r) => r.relation_type === "sibling" && !!r.half === half && [r.from_member_id, r.to_member_id].includes(id))
    .map((r) => (r.from_member_id === id ? r.to_member_id : r.from_member_id));
  const withFullSiblings = (ids: string[]) => {
    const group = new Set(ids);
    for (const id of group) for (const sib of siblings(id, false)) group.add(sib);
    return group;
  };
  const recordedHalf = siblings(memberId, true);
  const otherSide = (id: string) =>
    withFullSiblings([...withFullSiblings([id])].flatMap((sib) => siblings(sib, true)));
  const halfSide = otherSide(memberId);
  const out = new Set(siblings(memberId, false).filter((id) => !recordedHalf.includes(id)));
  const myParents = new Set(parentIdsOf(rels, memberId));
  if (myParents.size >= 2) return [];  // a third parent is this child's own
  const guessed = rels
    .filter((r) => r.relation_type === "parent" && myParents.has(r.from_member_id)
      && r.to_member_id !== memberId && !halfSide.has(r.to_member_id))
    .map((r) => r.to_member_id);
  for (const id of guessed) {
    if (![...otherSide(id)].some((sib) => guessed.includes(sib))) out.add(id);
  }
  const NEW = "";  // the parent being added, who has no id yet
  const stepParentsOf = (id: string) => all
    .filter((r) => r.relation_type === "parent" && r.biological === false && r.to_member_id === id)
    .map((r) => r.from_member_id);
  return [...out].filter((id) => {
    const parentsAfter = (who: string) =>
      [...parentIdsOf(rels, who), ...(who === id || who === memberId ? [NEW] : [])];
    if (parentsAfter(id).length > 2) return false;
    // TWIN: `full_siblings_clash` in app/services/tree.py.
    const group = [...withFullSiblings([id])];
    const blood = group.map(parentsAfter);
    const everyone = new Set(blood.flat());
    const without = new Set(blood.filter((p) => p.length < everyone.size).flat());
    return without.size <= 2 && !group.some((m, i) =>
      siblings(m, true).some((sib) => group.includes(sib))
      || stepParentsOf(m).some((p) => everyone.has(p) && !blood[i].includes(p)));
  });
}

/**
 * The stored parent links that keep `a` and `b` related even after their sibling edge is
 * removed: every parent edge from someone who is a parent of BOTH, into `a` or `b` — `b`'s
 * links first. Any `biological` value counts, because the tree's kinship label reads every
 * parent edge. Auto-created shared-parent links carry no marker, so both people's are listed
 * and the user picks which (if any) are wrong. TWINS: `sharedParentLinks` in Android ui/Relationships.kt
 * and iOS UI/Relationships.swift.
 */
export function sharedParentLinks(
  rels: readonly Relationship[],
  a: string,
  b: string,
): Relationship[] {
  const parentEdges = rels.filter((r) => r.relation_type === "parent");
  const parentsOf = (id: string) =>
    new Set(parentEdges.filter((r) => r.to_member_id === id).map((r) => r.from_member_id));
  const parentsOfA = parentsOf(a);
  const parentsOfB = parentsOf(b);
  const sharedInto = (id: string) =>
    parentEdges.filter(
      (r) =>
        r.to_member_id === id &&
        parentsOfA.has(r.from_member_id) &&
        parentsOfB.has(r.from_member_id),
    );
  return [...sharedInto(b), ...sharedInto(a)];
}

// A finite, curated set of relationship labels (legacy free-text descriptor).
export const RELATIONSHIP_LABELS = [
  "Mother",
  "Father",
  "Parent",
  "Daughter",
  "Son",
  "Child",
  "Sister",
  "Brother",
  "Sibling",
  "Grandmother",
  "Grandfather",
  "Granddaughter",
  "Grandson",
  "Aunt",
  "Uncle",
  "Niece",
  "Nephew",
  "Cousin",
  "Wife",
  "Husband",
  "Partner",
  "Other",
] as const;
