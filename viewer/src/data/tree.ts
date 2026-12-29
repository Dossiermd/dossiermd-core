/**
 * The family tree, computed from the archive instead of asked for.
 *
 * `GET /families/{id}/tree` is a SERVER endpoint (`app/services/tree.py`) — it walks the
 * relationship edges and hands the client each person's degree of relatedness, their
 * generation row, and a derived kinship label. An archive carries the edges but not the walk,
 * so this is that walk, ported, producing exactly the `TreeResponse` web's `treeToGraphData`
 * already knows how to adapt for `FamilyTreeGraph`. Rendering the relationships an export has
 * always contained is the whole point; recomputing them is the only way to do it offline.
 *
 * PORT OF `app/services/tree.py` — keep these rules identical when that file changes:
 *
 * 1. **Degree** (`_adjacency` + `compute_tree`) walks BLOOD ONLY, as a phased BFS over
 *    `(person, canAscend)`: up to a parent only while still ascending, sideways to an explicit
 *    full sibling, down to a child — and descending locks ascent OFF. That one rule is what
 *    stops a path running down to a shared child and back up to a co-parent, so spouses and
 *    in-laws are never counted as blood relatives. Half siblings DO count (they are degree-1),
 *    but a HALF sibling move (an explicit `half` row, or an implicit sibling through one shared
 *    parent) is "up to the shared parent, then down": taken only while ascending, it lands
 *    descending, so the walk never climbs into the half-sibling's OTHER parent. Pinned with
 *    the backend by `tests/fixtures/blended_family_degrees_v1.json`.
 * 2. **Kinship** (`classify_relations`) walks EVERY recorded edge, blood or not. This is the
 *    distinction the first version of this port got wrong: an adoptive/step parent link is
 *    excluded from relatedness but is still a parent for NAMING — and, because Python infers
 *    "children of one parent are siblings" over that same all-rows child map, two children of
 *    a shared step-parent are siblings (labelled plainly "Brother"/"Sister", since only an
 *    EXPLICIT non-biological sibling row makes an "Adopted brother"). Assignment is
 *    first-write in closeness order, so "parent" is never overwritten by "grandparent".
 * 3. **Generation** is a third BFS that crosses partner edges too (a spouse shares your row)
 *    — layout, not relatedness.
 */
import type { HereditaryRiskItem, Member, Relationship, TreeEdge, TreeNode, TreeResponse } from "@/lib/types";
import type { DatasetRows, MemberRow } from "./datasets";

/** How far the backend's tree walk reaches (`DEFAULT_MAX_DEGREE`). */
const MAX_DEGREE = 4;

type Adjacency = Map<string, Set<string>>;

function link(map: Adjacency, from: string, to: string): void {
  const set = map.get(from);
  if (set) set.add(to);
  else map.set(from, new Set([to]));
}

function neighbours(map: Adjacency, id: string): Iterable<string> {
  return map.get(id) ?? [];
}

/** A relationship carries blood unless it explicitly says otherwise (the column's default). */
function isBiological(r: Relationship): boolean {
  return r.biological !== false;
}

const pairKey = (a: string, b: string) => (a < b ? `${a}|${b}` : `${b}|${a}`);

/** Children of one parent are siblings of each other — Python's `combinations(kids, 2)`. */
function inferSiblings(childrenOf: Adjacency, siblings: Adjacency): void {
  for (const kids of childrenOf.values()) {
    const list = [...kids];
    for (let i = 0; i < list.length; i += 1) {
      for (let j = i + 1; j < list.length; j += 1) {
        link(siblings, list[i], list[j]);
        link(siblings, list[j], list[i]);
      }
    }
  }
}

/** Blood-only adjacency for the degree walk. `siblings` holds explicit FULL sibling rows;
 *  `halfSiblings` holds explicit `half` rows and implicit (shared-parent) pairs, minus any pair
 *  that also has an explicit full row. */
interface Blood {
  parentsOf: Adjacency;
  childrenOf: Adjacency;
  siblings: Adjacency;
  halfSiblings: Adjacency;
}

/** Blood-only adjacency + the deduped display edges. Mirror of `_adjacency`. */
function bloodGraph(relationships: Relationship[]): Blood & { edges: TreeEdge[] } {
  const parentsOf: Adjacency = new Map();
  const childrenOf: Adjacency = new Map();
  const siblings: Adjacency = new Map();
  const halfSiblings: Adjacency = new Map();
  const edges: TreeEdge[] = [];
  const seen = new Set<string>();

  for (const r of relationships) {
    const blood = isBiological(r);
    // Symmetric edges collapse: A-B and B-A are one line.
    const key =
      r.relation_type === "parent"
        ? `parent:${r.from_member_id}:${r.to_member_id}`
        : `${r.relation_type}:${pairKey(r.from_member_id, r.to_member_id)}`;
    if (!seen.has(key)) {
      seen.add(key);
      edges.push({
        from_member_id: r.from_member_id,
        to_member_id: r.to_member_id,
        relation_type: r.relation_type,
      });
    }
    if (r.relation_type === "parent" && blood) {
      link(childrenOf, r.from_member_id, r.to_member_id);
      link(parentsOf, r.to_member_id, r.from_member_id);
    } else if (r.relation_type === "sibling" && blood) {
      const sideways = r.half ? halfSiblings : siblings;
      link(sideways, r.from_member_id, r.to_member_id);
      link(sideways, r.to_member_id, r.from_member_id);
    }
  }
  // Implicit siblings walk as HALF siblings; an explicit full row wins over them.
  inferSiblings(childrenOf, halfSiblings);
  for (const [id, full] of siblings) {
    const half = halfSiblings.get(id);
    if (half) for (const s of full) half.delete(s);
  }
  return { parentsOf, childrenOf, siblings, halfSiblings, edges };
}

/**
 * ALL-EDGES adjacency for naming — the maps `classify_relations` builds.
 *
 * Non-biological parent and sibling rows are INCLUDED here (they are still relationships;
 * they just carry no blood), which is what lets a blended family be named at all.
 */
interface Kin {
  parentsOf: Adjacency;
  childrenOf: Adjacency;
  siblings: Adjacency;
  partners: Adjacency;
  /** `${parent}|${child}` → is that parent link biological. */
  parentBio: Map<string, boolean>;
  /** Sibling pairs recorded as half. */
  sibHalf: Set<string>;
  /** Sibling pairs recorded EXPLICITLY, and whether that row was biological. An INFERRED
   *  sibling (a shared parent) has no entry, and Python's `.get(key, True)` then names it a
   *  plain sibling — so step-siblings read "Brother", not "Adopted brother". */
  sibBio: Map<string, boolean>;
}

function kinGraph(relationships: Relationship[]): Kin {
  const kin: Kin = {
    parentsOf: new Map(),
    childrenOf: new Map(),
    siblings: new Map(),
    partners: new Map(),
    parentBio: new Map(),
    sibHalf: new Set(),
    sibBio: new Map(),
  };
  for (const r of relationships) {
    const bio = isBiological(r);
    if (r.relation_type === "parent") {
      link(kin.parentsOf, r.to_member_id, r.from_member_id);
      link(kin.childrenOf, r.from_member_id, r.to_member_id);
      kin.parentBio.set(`${r.from_member_id}|${r.to_member_id}`, bio);
    } else if (r.relation_type === "sibling") {
      link(kin.siblings, r.from_member_id, r.to_member_id);
      link(kin.siblings, r.to_member_id, r.from_member_id);
      const key = pairKey(r.from_member_id, r.to_member_id);
      if (r.half) kin.sibHalf.add(key);
      kin.sibBio.set(key, bio);
    } else if (r.relation_type === "partner") {
      link(kin.partners, r.from_member_id, r.to_member_id);
      link(kin.partners, r.to_member_id, r.from_member_id);
    }
  }
  inferSiblings(kin.childrenOf, kin.siblings);
  return kin;
}

/** Degree of consanguinity from the root — the phased BFS (rule 1 in the module comment). */
function degrees(blood: Blood, rootId: string): Map<string, number> {
  const out = new Map<string, number>([[rootId, 0]]);
  const best = new Map<string, number>([[`${rootId}|up`, 0]]);
  const queue: { id: string; canAscend: boolean; d: number }[] = [
    { id: rootId, canAscend: true, d: 0 },
  ];
  for (let head = 0; head < queue.length; head += 1) {
    const { id, canAscend, d } = queue[head];
    if (d >= MAX_DEGREE) continue;
    const next = d + 1;
    const moves: { id: string; canAscend: boolean }[] = [];
    if (canAscend) {
      for (const p of neighbours(blood.parentsOf, id)) moves.push({ id: p, canAscend: true });
    }
    for (const s of neighbours(blood.siblings, id)) moves.push({ id: s, canAscend });
    if (canAscend) {
      // A half sibling is "via the shared parent", so it locks ascent too.
      for (const s of neighbours(blood.halfSiblings, id)) moves.push({ id: s, canAscend: false });
    }
    for (const c of neighbours(blood.childrenOf, id)) moves.push({ id: c, canAscend: false });
    for (const move of moves) {
      const state = `${move.id}|${move.canAscend ? "up" : "down"}`;
      if ((best.get(state) ?? Infinity) <= next) continue;
      best.set(state, next);
      if ((out.get(move.id) ?? Infinity) > next) out.set(move.id, next);
      queue.push({ id: move.id, canAscend: move.canAscend, d: next });
    }
  }
  return out;
}

/** Generation row relative to the root — parents −1, children +1, partners/siblings level. */
function generations(relationships: Relationship[], rootId: string): Map<string, number> {
  const adj = new Map<string, [string, number][]>();
  const add = (from: string, to: string, delta: number) => {
    const list = adj.get(from);
    if (list) list.push([to, delta]);
    else adj.set(from, [[to, delta]]);
  };
  for (const r of relationships) {
    if (r.relation_type === "parent") {
      add(r.from_member_id, r.to_member_id, +1);
      add(r.to_member_id, r.from_member_id, -1);
    } else {
      add(r.from_member_id, r.to_member_id, 0);
      add(r.to_member_id, r.from_member_id, 0);
    }
  }
  const out = new Map<string, number>([[rootId, 0]]);
  const queue = [rootId];
  for (let head = 0; head < queue.length; head += 1) {
    const id = queue[head];
    const g = out.get(id) as number;
    for (const [next, delta] of adj.get(id) ?? []) {
      if (out.has(next)) continue;
      out.set(next, g + delta);
      queue.push(next);
    }
  }
  return out;
}

/** Sex-neutral kinship kind per person, closest relation first — mirror of
 *  `classify_relations`, in the same order (the order IS the priority). */
function classifyRelations(kin: Kin, rootId: string): Map<string, string> {
  const out = new Map<string, string>();
  const put = (id: string, kind: string) => {
    if (id !== rootId && !out.has(id)) out.set(id, kind);
  };
  const parentsOf = (id: string) => neighbours(kin.parentsOf, id);
  const childrenOf = (id: string) => neighbours(kin.childrenOf, id);
  const siblingsOf = (id: string) => neighbours(kin.siblings, id);
  const partnersOf = (id: string) => neighbours(kin.partners, id);

  for (const p of parentsOf(rootId)) {
    put(p, kin.parentBio.get(`${p}|${rootId}`) === false ? "adoptive_parent" : "parent");
  }
  for (const c of childrenOf(rootId)) {
    put(c, kin.parentBio.get(`${rootId}|${c}`) === false ? "adoptive_child" : "child");
  }
  for (const s of siblingsOf(rootId)) {
    const key = pairKey(rootId, s);
    if (kin.sibHalf.has(key)) put(s, "half_sibling");
    else if (kin.sibBio.get(key) === false) put(s, "adoptive_sibling");
    else put(s, "sibling");
  }
  for (const pa of partnersOf(rootId)) put(pa, "partner");
  for (const p of parentsOf(rootId)) for (const gp of parentsOf(p)) put(gp, "grandparent");
  for (const c of childrenOf(rootId)) for (const gc of childrenOf(c)) put(gc, "grandchild");
  for (const p of parentsOf(rootId)) for (const au of siblingsOf(p)) put(au, "aunt_uncle");
  for (const s of siblingsOf(rootId)) for (const nn of childrenOf(s)) put(nn, "niece_nephew");
  for (const pa of partnersOf(rootId)) {
    for (const pil of parentsOf(pa)) put(pil, "parent_in_law");
  }
  for (const pa of partnersOf(rootId)) {
    for (const sil of siblingsOf(pa)) put(sil, "sibling_in_law");
  }
  for (const s of siblingsOf(rootId)) {
    for (const sil of partnersOf(s)) put(sil, "sibling_in_law");
  }
  return out;
}

/** (kind → male/female/neutral). Mirror of `_RELATION_LABELS` in `app/services/tree.py`. */
const RELATION_LABELS: Record<string, [string, string, string]> = {
  parent: ["Father", "Mother", "Parent"],
  adoptive_parent: ["Adoptive father", "Adoptive mother", "Adoptive parent"],
  child: ["Son", "Daughter", "Child"],
  adoptive_child: ["Adopted son", "Adopted daughter", "Adopted child"],
  sibling: ["Brother", "Sister", "Sibling"],
  half_sibling: ["Half-brother", "Half-sister", "Half-sibling"],
  adoptive_sibling: ["Adopted brother", "Adopted sister", "Adopted sibling"],
  partner: ["Husband", "Wife", "Partner"],
  grandparent: ["Grandfather", "Grandmother", "Grandparent"],
  grandchild: ["Grandson", "Granddaughter", "Grandchild"],
  parent_in_law: ["Father-in-law", "Mother-in-law", "Parent-in-law"],
  sibling_in_law: ["Brother-in-law", "Sister-in-law", "Sibling-in-law"],
  aunt_uncle: ["Uncle", "Aunt", "Aunt/Uncle"],
  niece_nephew: ["Nephew", "Niece", "Niece/Nephew"],
};

export function relationLabel(kind: string | undefined, sex: string | null): string | null {
  const labels = kind ? RELATION_LABELS[kind] : undefined;
  if (!labels) return null;
  return sex === "male" ? labels[0] : sex === "female" ? labels[1] : labels[2];
}

/** The archive's member row as the app's `Member`: the two fields no archive carries are
 *  answered from what it DOES carry (`photo_path` is the honest "has a photo"). */
function toMember(row: MemberRow): Member {
  return {
    id: row.id,
    display_name: row.display_name,
    relationship_label: row.relationship_label,
    sex: row.sex,
    birth_year: row.birth_year,
    birth_date: row.birth_date ?? null,
    is_deceased: row.is_deceased,
    deceased_on: row.deceased_on ?? null,
    deceased_on_approximate: row.deceased_on_approximate,
    blood_type: row.blood_type ?? null,
    is_self: row.is_self,
    user_id: null,
    has_photo: row.photo_path != null,
    linked_unit_name: null,
  };
}

/**
 * The tree, rooted on `rootId` (default: the archive's own person). Shaped exactly like
 * `GET /tree`, so `treeToGraphData` + `FamilyTreeGraph` render it unchanged.
 */
export function buildTreeResponse(
  members: MemberRow[],
  relationships: Relationship[],
  rootId?: string,
): TreeResponse {
  const root = rootId ?? members.find((m) => m.is_self)?.id ?? members[0]?.id ?? "";
  const known = new Set(members.map((m) => m.id));
  // An edge to someone this archive doesn't list would place a node with no card.
  const edges = relationships.filter(
    (r) => known.has(r.from_member_id) && known.has(r.to_member_id),
  );
  const blood = bloodGraph(edges);
  const degree = degrees(blood, root);
  const generation = generations(edges, root);
  const kinds = classifyRelations(kinGraph(edges), root);

  const nodes: TreeNode[] = members.map((row) => ({
    ...toMember(row),
    degree: degree.get(row.id) ?? null,
    generation: generation.get(row.id) ?? null,
    relation: relationLabel(kinds.get(row.id), row.sex),
  }));
  return { root_member_id: root, nodes, edges: blood.edges };
}

/**
 * The hereditary conditions of a person's blood relatives, closest first. Port of
 * `compute_hereditary_risk(..., include_relative_names=False)` in `app/services/hereditary.py`,
 * which fills the live report: private records stay out, and a relative is named by relationship
 * only. Pinned with the server by `tests/fixtures/hereditary_report_v1.json`.
 */
export function hereditaryRisk(
  members: MemberRow[],
  relationships: Relationship[],
  records: DatasetRows["records"][],
  subjectId: string,
): HereditaryRiskItem[] {
  const nodes = new Map(buildTreeResponse(members, relationships, subjectId).nodes.map((n) => [n.id, n]));
  return records
    .filter((r) => r.is_hereditary && !r.exclude_from_processing && (nodes.get(r.member_id)?.degree ?? 0) >= 1)
    .map((r) => ({
      title: r.title,
      relative_id: r.member_id,
      relative_name: null,
      relation: nodes.get(r.member_id)?.relation ?? null,
      degree: nodes.get(r.member_id)?.degree ?? null,
      inheritance_pattern: r.inheritance_pattern ?? null,
      occurred_on: r.occurred_on ?? null,
      occurred_on_approximate: r.occurred_on_approximate ?? false,
      date_precision: r.date_precision ?? null,
      occurred_year: r.occurred_year ?? null,
      onset_age_years: r.onset_age_years ?? null,
      onset_age_precision: r.onset_age_precision ?? "unknown",
    }))
    .sort((a, b) => (a.degree ?? 99) - (b.degree ?? 99) || (a.title < b.title ? -1 : a.title > b.title ? 1 : 0));
}

/** Whether the archive lists anyone related to this person by blood. A person exported on their
 *  own has nobody, which must not read as "no hereditary conditions". */
export function hasBloodRelatives(members: MemberRow[], relationships: Relationship[], subjectId: string): boolean {
  return buildTreeResponse(members, relationships, subjectId).nodes.some((n) => (n.degree ?? 0) >= 1);
}
