"""Family-tree graph assembly and degree-of-relatedness.

Pure, side-effect-free graph logic so it is trivial to test and to reuse when we
extend traversal across linked units. Today it operates on one unit's
members + relationships; the same functions will take the *merged* member set
once ``MemberLink`` identity collapsing is wired in.

Degree of relatedness is the genetic distance between two people along
**consanguineous** paths only — the paths a heritable variant can actually
travel. A valid path ascends to a common ancestor and then descends (siblings
are the degree-1 sideways case via a shared parent). Crucially it must **not**
descend into a child and then ascend to that child's *other* parent: co-parents
(spouses) are not blood relatives, so a condition in one of them is irrelevant to
the other's lineage. Concretely: your Factor V Leiden reaches your children,
parents, and siblings — but not your spouse or their siblings (your in-laws);
your spouse's diagnosis reaches *their* blood relatives, not yours.

Implicit sibling edges are derived from a shared parent. A half-sibling (an
explicit ``half=True`` edge, or an implicit sibling through one shared parent) is
still degree 1, but the walk never continues from them into THEIR other parent: a
half-sibling move is taken only while ascending and lands in the descending state,
so it reaches only the shared parent's line (blended-family vectors in
``tests/fixtures/blended_family_degrees_v1.json``, shared with the offline viewer's
port in ``viewer/src/data/tree.ts``). Half-relations still count as degree 1 rather
than 2, and consanguineous loops aren't specially handled — a pragmatic
approximation, but in-laws and a half-sibling's other parent are correctly excluded.
"""

from __future__ import annotations

import uuid
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import combinations
from typing import Any, cast

from app.models.relationship import MemberRelationship, RelationType

# Genetic relatives beyond this are rarely actionable; bounding keeps traversal
# cheap as the tree scales across many connected units.
DEFAULT_MAX_DEGREE = 4


@dataclass
class TreeGraph:
    degrees: dict[uuid.UUID, int]  # member_id -> degree from root (0 == root)
    edges: list[tuple[uuid.UUID, uuid.UUID, RelationType]]  # deduped, for display
    # member_id -> generation relative to the root: 0 == root's level (partners +
    # siblings share it), -1 == parents, -2 == grandparents, +1 == children, …
    generations: dict[uuid.UUID, int]


@dataclass
class _Genetic:
    parents_of: dict[uuid.UUID, set[uuid.UUID]]  # child -> parents (ascend)
    children_of: dict[uuid.UUID, set[uuid.UUID]]  # parent -> children (descend)
    siblings: dict[uuid.UUID, set[uuid.UUID]]  # node -> explicit FULL siblings (sideways)
    # node -> half siblings: an explicit ``half=True`` edge, or an implicit sibling through
    # a shared biological parent, minus any pair that also has an explicit full edge.
    half_siblings: dict[uuid.UUID, set[uuid.UUID]]


def _bio(r: object) -> bool:
    """A relationship carries blood unless explicitly marked non-biological. A missing or
    ``None`` ``biological`` (e.g. an unflushed ``MemberRelationship`` before its column
    default applies, or an edge from an older import) counts as biological — that's the
    column's semantic default. (``getattr(r, "biological", True)`` is wrong here: when the
    attribute is *present but None* it returns None, which is falsy.)"""
    return getattr(r, "biological", None) is not False


def _adjacency(
    relationships: Iterable[MemberRelationship],
) -> tuple[_Genetic, list[tuple[uuid.UUID, uuid.UUID, RelationType]]]:
    parents_of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    children_of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    siblings: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    half_siblings: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    seen: set[tuple] = set()
    display: list[tuple[uuid.UUID, uuid.UUID, RelationType]] = []

    def add_display(a: uuid.UUID, b: uuid.UUID, t: RelationType) -> None:
        # Canonicalise symmetric edges so A-B and B-A collapse to one.
        key = (t, frozenset((a, b))) if t.is_symmetric else (t, a, b)
        if key not in seen:
            seen.add(key)
            display.append((a, b, t))

    for r in relationships:
        # Adoptive/step links are real relationships (shown in the tree) but carry no
        # blood, so they never enter the genetic maps that drive relatedness.
        genetic = _bio(r)
        if r.relation_type == RelationType.parent:
            if genetic:
                children_of[r.from_member_id].add(r.to_member_id)
                parents_of[r.to_member_id].add(r.from_member_id)
            add_display(r.from_member_id, r.to_member_id, RelationType.parent)
        elif r.relation_type == RelationType.sibling:
            if genetic:
                # ``half`` may be None on an unflushed row: that's the column default, full.
                sideways = half_siblings if getattr(r, "half", False) else siblings
                sideways[r.from_member_id].add(r.to_member_id)
                sideways[r.to_member_id].add(r.from_member_id)
            add_display(r.from_member_id, r.to_member_id, RelationType.sibling)
        elif r.relation_type == RelationType.partner:
            add_display(r.from_member_id, r.to_member_id, RelationType.partner)

    # Implicit siblings: children sharing a parent are first-degree to each other. They
    # walk as HALF siblings (only through the shared parent): a pair who also share the
    # other parent gets identical degrees either way, because that parent is already
    # one of the root-side sibling's own parents.
    for kids in children_of.values():
        for a, b in combinations(kids, 2):
            half_siblings[a].add(b)
            half_siblings[b].add(a)
    # An explicit full-sibling edge wins over an implicit or half pairing.
    for node, full in siblings.items():
        if node in half_siblings:
            half_siblings[node] -= full

    genetic = _Genetic(
        parents_of=parents_of,
        children_of=children_of,
        siblings=siblings,
        half_siblings=half_siblings,
    )
    return genetic, display


MAX_BLOOD_PARENTS = 2


def full_siblings_clash(relationships: Iterable[Any], member: uuid.UUID) -> bool:
    """Whether what is recorded rules out that everyone linked to ``member`` as a full
    sibling, directly or through another, really is one: two of them are recorded as
    half-siblings, one's blood parent is another's step- or adoptive parent, or together they
    have more than two blood parents. One person's own extra parent is not a disagreement, so
    whoever has every recorded parent is left out of that count."""
    parents: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    step_parents: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    full: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    half: list[set[uuid.UUID]] = []
    for r in relationships:
        if r.relation_type == RelationType.parent:
            (parents if _bio(r) else step_parents)[r.to_member_id].add(r.from_member_id)
        elif r.relation_type == RelationType.sibling and _bio(r):
            if r.half:
                half.append({r.from_member_id, r.to_member_id})
            else:
                full[r.from_member_id].add(r.to_member_id)
                full[r.to_member_id].add(r.from_member_id)
    group = _reachable(member, full) | {member}
    if any(pair <= group for pair in half):
        return True
    blood = [parents.get(m, set()) for m in group]
    everyone = set().union(*blood)
    if any(step_parents.get(m, set()) & everyone - parents.get(m, set()) for m in group):
        return True
    return len(set().union(*(p for p in blood if p != everyone))) > MAX_BLOOD_PARENTS


def splits_full_siblings(existing: Iterable[Any], new: Any) -> bool:
    """Whether the ``new`` edge is what makes full siblings clash, whichever edge came last.
    An old clash is not reported, so it never blocks an unrelated edit, but nobody new can
    be linked into it as a full sibling."""
    if new.relation_type == RelationType.partner:
        return False
    before = list(existing)
    ends = [new.to_member_id]
    if new.relation_type == RelationType.sibling and _bio(new) and not new.half:
        ends.append(new.from_member_id)
    return full_siblings_clash([*before, new], new.to_member_id) and not all(
        full_siblings_clash(before, end) for end in ends
    )


def shared_parent_edges(
    relationships: Iterable[MemberRelationship],
    *,
    new_from: uuid.UUID,
    new_to: uuid.UUID,
    relation_type: RelationType,
    new_is_half: bool = False,
    new_is_biological: bool = True,
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Parent edges ``(parent_id, child_id)`` to add so **full** siblings share parents.

    The stored-edge counterpart to the parent→sibling inference, run the *other*
    direction so a sibling actually sits under the shared parents:

    * a new **sibling** edge ``(a, b)`` unions their parent sets — each parent of
      one becomes a parent of the other;
    * a new **parent** edge ``(p, c)`` (``new_from`` is the parent ``p``) makes
      ``p`` a parent of every **full** sibling of ``c`` — explicit (non-half), or
      implicit via a shared parent — so a parent added later reaches them too.
      An implicit sibling is a guess (they may share only that one parent), which is
      why the person adding the parent can turn it off (``link_shared_parents``).

    What the family has recorded beats the guess: nobody is given a third blood
    parent, or one their recorded full siblings rule out (``full_siblings_clash``). A
    person recorded as a half-sibling of the child or of the child's full siblings (or
    that person's own full siblings) is never treated as full because they also share a
    parent.

    Half-/step-siblings are excluded both ways: a half ``new`` edge
    (``new_is_half``) produces nothing, and a stored ``MemberRelationship.half``
    sibling edge never carries a parent to the other person. This is why the flag
    lives on the edge, not just the create request — propagation honours it
    *permanently*, not only at creation time. Half-siblings remain degree-1
    relatives in ``compute_tree`` (relatedness uses ``_adjacency``, which counts
    them, but walks on from a half-sibling only downwards, never into their other
    parent); only propagation/layout treats them as not-full.

    Pure and idempotent: returns only parent edges not already present, never a
    self-edge, deduped. ``relationships`` is the unit's edges *before* the new one;
    the caller persists the result. A new partner edge yields nothing.
    """
    # Adoptive/step edges carry no blood, so they never propagate shared parentage
    # (an adopted child doesn't inherit the adoptive parent's other children as
    # genetic siblings, and a step-parent doesn't become a parent of blood siblings).
    if new_is_half or not new_is_biological:
        return []

    relationships = list(relationships)
    # Full-sibling-only adjacency (half + non-biological sibling edges excluded, and
    # non-biological parent edges excluded), computed locally so relatedness in
    # compute_tree is unaffected.
    parents_of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    children_of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    full_siblings: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    implicit_siblings: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    recorded_half: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    linked: set[tuple[uuid.UUID, uuid.UUID]] = set()  # every parent edge, blood or not
    for r in relationships:
        if r.relation_type == RelationType.parent:
            linked.add((r.from_member_id, r.to_member_id))
        if not _bio(r):
            continue
        if r.relation_type == RelationType.parent:
            children_of[r.from_member_id].add(r.to_member_id)
            parents_of[r.to_member_id].add(r.from_member_id)
        elif r.relation_type == RelationType.sibling:
            sideways = recorded_half if r.half else full_siblings
            sideways[r.from_member_id].add(r.to_member_id)
            sideways[r.to_member_id].add(r.from_member_id)
    for kids in children_of.values():  # implicit full siblings: shared parent
        for a, b in combinations(kids, 2):
            implicit_siblings[a].add(b)
            implicit_siblings[b].add(a)

    out: list[tuple[uuid.UUID, uuid.UUID]] = []

    def share(parents: set[uuid.UUID], child: uuid.UUID) -> None:
        known = parents_of.get(child, set())
        if child in parents or len(known | parents) > MAX_BLOOD_PARENTS:
            return  # a self-edge, or the two aren't full siblings after all
        out.extend((p, child) for p in parents if (p, child) not in linked)

    if relation_type == RelationType.sibling:
        share(parents_of.get(new_from, set()), new_to)
        share(parents_of.get(new_to, set()), new_from)
    elif relation_type == RelationType.parent and len(parents_of[new_to] - {new_from}) < (
        MAX_BLOOD_PARENTS  # a third parent is this child's own, not a shared one
    ):

        def other_side(m: uuid.UUID) -> set[uuid.UUID]:
            """The recorded half-siblings of ``m`` and of their full siblings, each with
            their own full siblings."""
            group = _reachable(m, full_siblings) | {m}
            halves: set[uuid.UUID] = set().union(*(recorded_half.get(g, set()) for g in group))
            return halves.union(*(_reachable(h, full_siblings) for h in halves))

        recorded = full_siblings.get(new_to, set()) - recorded_half.get(new_to, set())
        guessed = implicit_siblings.get(new_to, set()) - other_side(new_to)
        # Guesses on two sides of a half link can't both be full siblings.
        guessed = {s for s in guessed if not other_side(s) & guessed}
        for sib in recorded | guessed:
            share({new_from}, sib)
    known: list[Any] = [*relationships, ParentEdge(new_from, new_to, relation_type)]
    fits: list[tuple[uuid.UUID, uuid.UUID]] = []
    for child in dict.fromkeys(c for _, c in out):  # all of a child's new parents, or none
        pairs = [(p, c) for p, c in out if c == child]
        after = [*known, *(ParentEdge(p, c) for p, c in pairs)]
        if not full_siblings_clash(after, child):
            known = after
            fits.extend(pairs)
    return fits


FULL_SIBLINGS_CLASH = (
    "Full siblings share both parents, but the parents or half-sibling links recorded for these "
    "people or their full siblings don't agree. Correct the wrong link on the person's page "
    "first. There you can also add a half-sibling (turn off sharing parents) or an adopted or "
    "step-sibling (turn off Biological relative)."
)
ANCESTRY_LOOP = (
    "That would make someone their own ancestor — check which person is the parent "
    "and which is the child."
)
SIBLING_IS_ANCESTOR = (
    "One of these people is already recorded as the other's ancestor, so they can't also be "
    "siblings. Remove the wrong relationship first."
)
PARENT_IS_SIBLING = (
    "That would make two people who are recorded as siblings ancestor and descendant. "
    "Remove the wrong relationship first."
)


def _reachable(start: uuid.UUID, step: dict[uuid.UUID, set[uuid.UUID]]) -> set[uuid.UUID]:
    """Everyone reached from ``start`` by one or more steps (``start`` only on a loop)."""
    seen: set[uuid.UUID] = set()
    stack = [start]
    while stack:
        for nxt in step.get(stack.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


class EdgeGuard:
    """One family's relationships, refusing additions that contradict them. Every path that
    writes edges asks it: the API, the importers, shared parentage and disconnect-keep.

    Refused:

    * a parent edge that makes someone their own ancestor. EVERY parent edge counts,
      biological or not: generations span adoptive/step edges too, so a cycle through one is
      as impossible as a blood one. Pedigree collapse (two paths to one ancestor) is fine;
    * blood siblings who are also blood ancestor and descendant, whichever edge comes
      second. Adoption makes both true at once (a grandparent adopts, a sister adopts), so a
      non-biological edge on either side is allowed.

    Only a contradiction running THROUGH a new edge is reported, so a family already carrying
    a legacy one can still be edited. Per family only: checking across connected families
    would reveal another family's edges. Pure."""

    def __init__(self, relationships: Iterable[Any] = ()) -> None:
        self._parents: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        self._blood_parents: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        self._blood_children: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        self._blood_siblings: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        for r in relationships:
            for step, node, other in self._steps(r):
                step[node].add(other)

    def _steps(self, r: Any) -> list[tuple[dict[uuid.UUID, set[uuid.UUID]], uuid.UUID, uuid.UUID]]:
        a, b = r.from_member_id, r.to_member_id
        if r.relation_type == RelationType.parent:
            blood = [(self._blood_parents, b, a), (self._blood_children, a, b)]
            return [(self._parents, b, a), *(blood if _bio(r) else [])]
        if r.relation_type == RelationType.sibling and _bio(r):
            return [(self._blood_siblings, a, b), (self._blood_siblings, b, a)]
        return []

    def add(self, *edges: Any) -> str | None:
        """Add relationship-shaped ``edges`` together. None when they fit; otherwise nothing
        is added and the user-facing reason is returned."""
        added = [
            (step, node, other)
            for r in edges
            for step, node, other in self._steps(r)
            if other not in step.get(node, ())
        ]
        for step, node, other in added:
            step[node].add(other)
        refusal = next((why for r in edges if (why := self._contradiction(r))), None)
        if refusal is not None:
            for step, node, other in added:
                step[node].discard(other)
        return refusal

    def _contradiction(self, r: Any) -> str | None:
        a, b = r.from_member_id, r.to_member_id
        if r.relation_type == RelationType.parent:
            if a == b or b in _reachable(a, self._parents):
                return ANCESTRY_LOOP
            if _bio(r):
                below = _reachable(b, self._blood_children) | {b}
                above = _reachable(a, self._blood_parents) | {a}
                if any(below & self._blood_siblings.get(x, set()) for x in above):
                    return PARENT_IS_SIBLING
        elif (
            r.relation_type == RelationType.sibling
            and _bio(r)
            and (a in _reachable(b, self._blood_parents) or b in _reachable(a, self._blood_parents))
        ):
            return SIBLING_IS_ANCESTOR
        return None

    def people_in_loops(self) -> set[uuid.UUID]:
        """Everyone stored as their own ancestor."""
        return {p for p in list(self._parents) if p in _reachable(p, self._parents)}


def edge_key(r: Any) -> tuple[RelationType, Any]:
    """Two edges with one key say the same thing: A-B and B-A for sibling/partner."""
    ends = (r.from_member_id, r.to_member_id)
    return r.relation_type, frozenset(ends) if r.relation_type.is_symmetric else ends


def edge_strength(r: Any) -> tuple[bool, bool]:
    """Which of two edges with one ``edge_key`` relatedness goes by: blood over adoptive, then
    full over half. Compare whole edges: mixing the flags of two would invent a third."""
    return _bio(r), not r.half


def edges_that_fit[E](
    relationships: Iterable[E], guard: EdgeGuard | None = None
) -> tuple[list[E], int]:
    """The edges from elsewhere (an import, another household) that make sense together and
    with the ``guard``'s family, and how many contradicted the rest.

    Parent edges are judged first, so a sibling edge that disagrees with them is the one left
    out; then the strongest, then the given order. Repeats of an edge count as one: the
    strongest version that fits. An exact repeat is dropped before the ancestry walk, so a
    file can't buy one walk per repeat."""
    guard = guard or EdgeGuard()
    tried: set[Any] = set()
    kept: dict[Any, E] = {}
    refused: set[Any] = set()

    def rank(r: Any) -> tuple[bool, bool, bool]:
        blood, full = edge_strength(r)
        return r.relation_type != RelationType.parent, not blood, not full

    for r in sorted(relationships, key=rank):
        key = edge_key(r)
        if key in kept or (key, rank(r)) in tried:
            continue
        tried.add((key, rank(r)))
        if cast(Any, r).from_member_id == cast(Any, r).to_member_id or guard.add(r):
            refused.add(key)
        else:
            kept[key] = r
    return list(kept.values()), len(refused - kept.keys())


@dataclass
class ParentEdge:
    """Minimal relationship-shaped record for an edge that isn't a row (yet)."""

    from_member_id: uuid.UUID
    to_member_id: uuid.UUID
    relation_type: RelationType = RelationType.parent
    half: bool = False
    biological: bool = True


def closure_parent_edges(
    relationships: Iterable[MemberRelationship],
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """The parent edges *missing* between people RECORDED as full siblings, for data that
    bypassed :func:`shared_parent_edges` (direct seeds, imports).

    Nobody is there to ask, so unlike a live edit this never guesses: children who only
    share a parent may be half-siblings, and stay as they are. Siblings of siblings count.
    A group with more than two recorded parents, one with a parent among its own members, or
    one that ``full_siblings_clash`` rules out is left alone. Pure: returns ``(parent_id,
    child_id)`` pairs not already present; the caller persists them.
    """
    relationships = list(relationships)
    parents_of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    full_siblings: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    existing: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for r in relationships:
        if r.relation_type == RelationType.parent:
            existing.add((r.from_member_id, r.to_member_id))
            if _bio(r):
                parents_of[r.to_member_id].add(r.from_member_id)
        elif r.relation_type == RelationType.sibling and _bio(r) and not r.half:
            full_siblings[r.from_member_id].add(r.to_member_id)
            full_siblings[r.to_member_id].add(r.from_member_id)

    added: list[tuple[uuid.UUID, uuid.UUID]] = []
    done: set[uuid.UUID] = set()
    for start in list(full_siblings):
        if start in done:
            continue
        group = _reachable(start, full_siblings)
        done |= group
        parents = {p for child in group for p in parents_of.get(child, ())}
        if (
            len(parents) <= MAX_BLOOD_PARENTS
            and not parents & group
            and not full_siblings_clash(relationships, start)
        ):
            added += [
                (p, child)
                for child in group
                for p in parents
                if p != child and (p, child) not in existing
            ]
    return added


def classify_relations(
    relationships: Iterable[MemberRelationship], root_id: uuid.UUID
) -> dict[uuid.UUID, str]:
    """Map each member to a sex-neutral kinship *kind* relative to ``root_id``.

    Covers the common relations within ~2 hops (parent/child/sibling/partner,
    grandparent/grandchild, aunt-uncle/niece-nephew, parent-/sibling-in-law via a
    partner). Closer relations win — assignment is first-write in priority order, so
    a parent is never overwritten by "grandparent" etc. Members with no derivable
    relation are simply absent (the caller falls back to a stored label or degree).
    Honours `half`/`biological` so adoptive/step and half links are named as such.
    """
    parents_of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    children_of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    parent_bio: dict[tuple[uuid.UUID, uuid.UUID], bool] = {}
    sib: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    sib_half: set[frozenset[uuid.UUID]] = set()
    sib_bio: dict[frozenset[uuid.UUID], bool] = {}
    partners: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for r in relationships:
        bio = _bio(r)
        if r.relation_type == RelationType.parent:
            parents_of[r.to_member_id].add(r.from_member_id)
            children_of[r.from_member_id].add(r.to_member_id)
            parent_bio[(r.from_member_id, r.to_member_id)] = bio
        elif r.relation_type == RelationType.sibling:
            sib[r.from_member_id].add(r.to_member_id)
            sib[r.to_member_id].add(r.from_member_id)
            key = frozenset((r.from_member_id, r.to_member_id))
            if r.half:
                sib_half.add(key)
            sib_bio[key] = bio
        elif r.relation_type == RelationType.partner:
            partners[r.from_member_id].add(r.to_member_id)
            partners[r.to_member_id].add(r.from_member_id)
    # Implicit full siblings: share a parent.
    for kids in children_of.values():
        for a, b in combinations(kids, 2):
            sib[a].add(b)
            sib[b].add(a)

    out: dict[uuid.UUID, str] = {}

    def put(mid: uuid.UUID, kind: str) -> None:
        if mid != root_id and mid not in out:
            out[mid] = kind

    for p in parents_of.get(root_id, set()):
        put(p, "parent" if parent_bio.get((p, root_id), True) else "adoptive_parent")
    for c in children_of.get(root_id, set()):
        put(c, "child" if parent_bio.get((root_id, c), True) else "adoptive_child")
    for s in sib.get(root_id, set()):
        key = frozenset((root_id, s))
        if key in sib_half:
            put(s, "half_sibling")
        elif not sib_bio.get(key, True):
            put(s, "adoptive_sibling")
        else:
            put(s, "sibling")
    for pa in partners.get(root_id, set()):
        put(pa, "partner")
    for p in parents_of.get(root_id, set()):  # grandparents
        for gp in parents_of.get(p, set()):
            put(gp, "grandparent")
    for c in children_of.get(root_id, set()):  # grandchildren
        for gc in children_of.get(c, set()):
            put(gc, "grandchild")
    for p in parents_of.get(root_id, set()):  # aunts/uncles
        for au in sib.get(p, set()):
            put(au, "aunt_uncle")
    for s in sib.get(root_id, set()):  # nieces/nephews
        for nn in children_of.get(s, set()):
            put(nn, "niece_nephew")
    for pa in partners.get(root_id, set()):  # parents-in-law
        for pil in parents_of.get(pa, set()):
            put(pil, "parent_in_law")
    for pa in partners.get(root_id, set()):  # siblings-in-law (partner's sibling)
        for sil in sib.get(pa, set()):
            put(sil, "sibling_in_law")
    for s in sib.get(root_id, set()):  # siblings-in-law (sibling's partner)
        for sil in partners.get(s, set()):
            put(sil, "sibling_in_law")
    return out


# (kind, sex) -> human label. Sex is "male"/"female"/other/None.
_RELATION_LABELS: dict[str, tuple[str, str, str]] = {
    # kind: (male, female, neutral)
    "parent": ("Father", "Mother", "Parent"),
    "adoptive_parent": ("Adoptive father", "Adoptive mother", "Adoptive parent"),
    "child": ("Son", "Daughter", "Child"),
    "adoptive_child": ("Adopted son", "Adopted daughter", "Adopted child"),
    "sibling": ("Brother", "Sister", "Sibling"),
    "half_sibling": ("Half-brother", "Half-sister", "Half-sibling"),
    "adoptive_sibling": ("Adopted brother", "Adopted sister", "Adopted sibling"),
    "partner": ("Husband", "Wife", "Partner"),
    "grandparent": ("Grandfather", "Grandmother", "Grandparent"),
    "grandchild": ("Grandson", "Granddaughter", "Grandchild"),
    "parent_in_law": ("Father-in-law", "Mother-in-law", "Parent-in-law"),
    "sibling_in_law": ("Brother-in-law", "Sister-in-law", "Sibling-in-law"),
    "aunt_uncle": ("Uncle", "Aunt", "Aunt/Uncle"),
    "niece_nephew": ("Nephew", "Niece", "Niece/Nephew"),
}


def relation_label(kind: str | None, sex: str | None) -> str | None:
    """Human, sexed label for a kinship kind (e.g. ("parent","male") -> "Father")."""
    if kind is None:
        return None
    male, female, neutral = _RELATION_LABELS.get(kind, ("", "", ""))
    if not neutral:
        return None
    return male if sex == "male" else female if sex == "female" else neutral


def _generation_adjacency(
    relationships: Iterable[MemberRelationship],
) -> dict[uuid.UUID, list[tuple[uuid.UUID, int]]]:
    """Edges annotated with a generation *delta*: ``gen[b] = gen[a] + delta``.

    A parent is one generation above their child (delta -1 from child's view,
    +1 from parent's); siblings and partners share a generation (delta 0)."""
    adj: dict[uuid.UUID, list[tuple[uuid.UUID, int]]] = defaultdict(list)
    for r in relationships:
        if r.relation_type == RelationType.parent:
            adj[r.from_member_id].append((r.to_member_id, +1))  # child is below parent
            adj[r.to_member_id].append((r.from_member_id, -1))  # parent is above child
        else:  # sibling / partner -> same generation
            adj[r.from_member_id].append((r.to_member_id, 0))
            adj[r.to_member_id].append((r.from_member_id, 0))
    return adj


def compute_tree(
    relationships: Iterable[MemberRelationship],
    root_id: uuid.UUID,
    *,
    max_degree: int = DEFAULT_MAX_DEGREE,
) -> TreeGraph:
    """Assign each member a consanguineous degree from ``root_id``.

    A phased BFS over states ``(node, can_ascend)``: you may go **up** to a parent
    only while still ascending, **sideways** to an explicit full sibling (keeps the
    ascend state), and **down** to a child (which locks ascending off). That single
    rule — descending forbids further ascent — is what stops a path from going down
    to a shared child and back up to a co-parent, so spouses/in-laws are never
    counted as blood relatives. Degree is the fewest such steps.

    A **half** sibling (explicit ``half=True``, or implicit through one shared
    parent) is the one-step shortcut for "up to the shared parent, then down": it is
    taken only while ascending and lands in the descending state. So the walk never
    climbs from a half-sibling into their OTHER parent, and from a descending state
    (e.g. a child's half-sibling through the spouse, a stepchild) it is not taken at
    all — every blood relative it could reach is already reached by descent.
    """
    relationships = list(relationships)
    genetic, display = _adjacency(relationships)
    degrees: dict[uuid.UUID, int] = {root_id: 0}
    # Lowest degree at which we've reached each (node, can_ascend) state.
    best: dict[tuple[uuid.UUID, bool], int] = {(root_id, True): 0}
    queue: deque[tuple[uuid.UUID, bool, int]] = deque([(root_id, True, 0)])
    while queue:
        node, can_ascend, d = queue.popleft()
        if d >= max_degree:
            continue
        nd = d + 1
        moves: list[tuple[uuid.UUID, bool]] = []
        if can_ascend:  # up to a parent (only while ascending)
            moves += [(p, True) for p in genetic.parents_of.get(node, ())]
        moves += [(s, can_ascend) for s in genetic.siblings.get(node, ())]  # full sideways
        if can_ascend:  # half sideways = via the shared parent, so it locks ascent too
            moves += [(s, False) for s in genetic.half_siblings.get(node, ())]
        moves += [(c, False) for c in genetic.children_of.get(node, ())]  # down locks ascent
        for neighbour, ascend in moves:
            state = (neighbour, ascend)
            if best.get(state, 1 << 30) <= nd:
                continue
            best[state] = nd
            if degrees.get(neighbour, 1 << 30) > nd:
                degrees[neighbour] = nd
            queue.append((neighbour, ascend, nd))

    # Generations: BFS over parent/sibling/partner edges applying the delta, so
    # the layout can place each person on a generational row.
    gen_adj = _generation_adjacency(relationships)
    generations: dict[uuid.UUID, int] = {root_id: 0}
    gqueue: deque[uuid.UUID] = deque([root_id])
    while gqueue:
        node = gqueue.popleft()
        g = generations[node]
        for neighbour, delta in gen_adj.get(node, ()):
            if neighbour not in generations:
                generations[neighbour] = g + delta
                gqueue.append(neighbour)

    return TreeGraph(degrees=degrees, edges=display, generations=generations)
