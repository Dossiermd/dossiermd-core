"""Cross-unit family-tree assembly.

Builds one logical tree from many sovereign units. Members linked by a confirmed
``MemberLink`` (over a still-accepted connection) are collapsed into a single
*logical person* via union-find; their per-unit relationship edges are rewritten
onto logical ids and fed to the pure :func:`app.services.tree.compute_tree`.

Traversal is a level-by-level walk outward from the root household: nearest
households first, ties broken by family id, so the same graph is always cut the same
way. ``max_units`` is a HARD load budget — it is spent before the next level is read,
so at most ``max_units`` households are ever loaded (at most 5 statements each), and
``truncated`` records that a reachable household was left out. ``max_degree`` bounds
the genetic distance the degree walk counts.

Output scope (see :func:`visible_logical_ids`): the root
household is SHOWN the whole of itself and of every household it is itself
identity-linked with, and only blood relatives from farther households. Farther
households are never named and their family ids
are never sent to clients. The trim applies to OUTPUT; degrees are computed over every
loaded household. Only Tier-0 people (names + demographics) and structural edges ride
the tree; medical **content** requires an explicit share.
"""

from __future__ import annotations

import uuid
from collections import defaultdict, namedtuple
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import Family, FamilyMember
from app.models.member_link import LinkStatus, MemberLink
from app.models.relationship import MemberRelationship
from app.realtime import publish_change
from app.services.tree import DEFAULT_MAX_DEGREE, classify_relations, compute_tree

DEFAULT_MAX_UNITS = 50

# Duck-types MemberRelationship for compute_tree + classify_relations (carries the
# half/biological flags those read; defaults keep behaviour for plain edges).
RelEdge = namedtuple(
    "RelEdge",
    "from_member_id to_member_id relation_type half biological",
    defaults=(False, True),
)


class _UnionFind:
    def __init__(self) -> None:
        self._parent: dict[uuid.UUID, uuid.UUID] = {}

    def add(self, x: uuid.UUID) -> None:
        self._parent.setdefault(x, x)

    def find(self, x: uuid.UUID) -> uuid.UUID:
        self.add(x)
        root = x
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[x] != root:  # path compression
            self._parent[x], x = root, self._parent[x]
        return root

    def union(self, a: uuid.UUID, b: uuid.UUID) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[rb] = ra


@dataclass
class AssembledTree:
    units: dict[uuid.UUID, str]  # family_id -> name (every unit pulled in)
    members: dict[uuid.UUID, FamilyMember]  # member_id -> row, across all units
    logical_of: dict[uuid.UUID, uuid.UUID]  # member_id -> logical person id
    degrees: dict[uuid.UUID, int]  # logical id -> degree from root
    generations: dict[uuid.UUID, int]  # logical id -> generation from root (drives graph rows)
    edges: list[tuple[uuid.UUID, uuid.UUID, object]]  # logical edges (deduped)
    relations: dict[uuid.UUID, str]  # logical id -> kinship kind relative to root
    root_logical_id: uuid.UUID
    # root + households the ROOT confirmed-linked with
    direct_units: set[uuid.UUID] = field(default_factory=set)
    truncated: bool = False  # a reachable household was not loaded (max_units spent)
    # Every stored edge on logical ids, not deduped, with its half/biological flags.
    relationships: list[RelEdge] = field(default_factory=list)
    # Other households' people whose deletion is waiting. They still hold the tree together,
    # because a deletion may keep a person's place in it, but they are never SHOWN.
    leaving: set[uuid.UUID] = field(default_factory=set)


async def connected_families(session: AsyncSession, family_id: uuid.UUID) -> set[uuid.UUID]:
    conns = await session.scalars(
        select(UnitConnection).where(
            UnitConnection.status == ConnectionStatus.accepted,
            or_(
                UnitConnection.requester_family_id == family_id,
                UnitConnection.addressee_family_id == family_id,
            ),
        )
    )
    return {c.other_family(family_id) for c in conns}


async def publish_connected_trees(
    redis, session: AsyncSession, family_ids: Iterable[uuid.UUID]
) -> None:
    """Refresh the open trees of the families connected to these ones: they no longer show a
    person, or a whole family, that is being deleted. Call it after the commit and before the
    deletion can run, because deleting a family deletes its connections."""
    others: set[uuid.UUID] = set()
    for family_id in family_ids:
        others |= await connected_families(session, family_id)
    for other in others:
        await publish_change(redis, other, "tree")


async def own_person(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID
) -> FamilyMember | None:
    """This login's own person in the family: the default root of the tree they see."""
    return (
        await session.execute(
            select(FamilyMember)
            .where(FamilyMember.family_id == family_id, FamilyMember.user_id == user_id)
            .order_by(FamilyMember.is_self.desc(), FamilyMember.id)
            .limit(1)
        )
    ).scalar_one_or_none()


async def assemble_connected_tree(
    session: AsyncSession,
    root_family_id: uuid.UUID,
    root_member_id: uuid.UUID,
    *,
    max_degree: int = DEFAULT_MAX_DEGREE,
    max_units: int = DEFAULT_MAX_UNITS,
    load_first: uuid.UUID | None = None,
    without_connection: uuid.UUID | None = None,
) -> AssembledTree:
    """``load_first`` is the household the budget may never cut when it is reachable at the
    level being read; ``without_connection`` walks as if that connection were already gone.
    Another household that is being deleted is never entered."""
    family_leaving = (
        select(Family.id)
        .where(
            Family.id.in_((MemberLink.a_family_id, MemberLink.b_family_id)),
            Family.id != root_family_id,
            Family.erasure_requested_at.is_not(None),
        )
        .exists()
    )
    units: dict[uuid.UUID, str] = {}
    members: dict[uuid.UUID, FamilyMember] = {}
    relationships: list[MemberRelationship] = []
    links: dict[uuid.UUID, MemberLink] = {}

    # Level-by-level walk. ``scheduled`` = every household already chosen for loading, so
    # cycles and duplicate paths never load a household twice.
    scheduled: set[uuid.UUID] = {root_family_id}
    level: list[uuid.UUID] = [root_family_id]
    truncated = False
    while level:
        discovered: set[uuid.UUID] = set()
        for fam in level:
            family = await session.get(Family, fam)
            if family is not None:
                units[fam] = family.name
            for m in (
                await session.execute(select(FamilyMember).where(FamilyMember.family_id == fam))
            ).scalars():
                members[m.id] = m
            for r in (
                await session.execute(
                    select(MemberRelationship).where(MemberRelationship.family_id == fam)
                )
            ).scalars():
                relationships.append(r)

            # Confirmed links out of this unit whose connection is still accepted.
            link_rows = list(
                (
                    await session.execute(
                        select(MemberLink).where(
                            MemberLink.status == LinkStatus.confirmed,
                            or_(MemberLink.a_family_id == fam, MemberLink.b_family_id == fam),
                            ~family_leaving,
                        )
                    )
                ).scalars()
            )
            # This unit's link connections in ONE query. Keep the rows: the session's
            # identity map holds only weak references, so a discarded preload is garbage-
            # collected and a per-link session.get would go back to the database.
            conn_ids = {link.connection_id for link in link_rows}
            conns = (
                {
                    c.id: c
                    for c in (
                        await session.execute(
                            select(UnitConnection).where(UnitConnection.id.in_(conn_ids))
                        )
                    ).scalars()
                }
                if conn_ids
                else {}
            )
            for link in link_rows:
                conn = conns.get(link.connection_id)
                if conn is None or conn.status != ConnectionStatus.accepted:
                    continue
                if conn.id == without_connection:
                    continue
                links[link.id] = link
                other = link.other_family(fam)
                if other not in scheduled:
                    discovered.add(other)
        # Hard budget, spent BEFORE the next level is read: nearest households first, ties
        # by family id, so the same graph is always cut the same way.
        room = max(max_units - len(scheduled), 0)
        level = sorted(discovered, key=lambda f: (f != load_first, f))[:room]
        truncated = truncated or len(discovered) > room
        scheduled.update(level)

    # Households the ROOT household is itself identity-linked with: they
    # are shown whole; anything farther is trimmed to blood relatives by visible_logical_ids.
    direct_units = {root_family_id} | {
        link.other_family(root_family_id)
        for link in links.values()
        if root_family_id in (link.a_family_id, link.b_family_id)
    }

    # Collapse linked members into one logical person.
    uf = _UnionFind()
    for member_id in members:
        uf.add(member_id)
    for link in links.values():
        if link.b_member_id and link.a_member_id in members and link.b_member_id in members:
            uf.union(link.a_member_id, link.b_member_id)

    logical_of = {member_id: uf.find(member_id) for member_id in members}
    logical_edges = [
        RelEdge(
            uf.find(r.from_member_id),
            uf.find(r.to_member_id),
            r.relation_type,
            bool(getattr(r, "half", False)),
            bool(getattr(r, "biological", True)),
        )
        for r in relationships
        if r.from_member_id in members and r.to_member_id in members
    ]
    root_logical_id = uf.find(root_member_id)
    graph = compute_tree(logical_edges, root_logical_id, max_degree=max_degree)
    # Kinship relative to root (incl. partners/in-laws), so a connected relative's
    # spouse (e.g. a brother's wife) appears with a real label instead of being a
    # degree-less node lost in an "Other" bucket.
    relations = classify_relations(logical_edges, root_logical_id)
    return AssembledTree(
        units=units,
        members=members,
        logical_of=logical_of,
        degrees=graph.degrees,
        generations=graph.generations,
        edges=graph.edges,
        relations=relations,
        root_logical_id=root_logical_id,
        direct_units=direct_units,
        truncated=truncated,
        relationships=logical_edges,
        leaving={
            m.id
            for m in members.values()
            if m.family_id != root_family_id and m.erasure_requested_at is not None
        },
    )


def group_representations(tree: AssembledTree) -> dict[uuid.UUID, list[FamilyMember]]:
    """logical id -> all the per-unit member rows that are that one person and may be shown."""
    groups: dict[uuid.UUID, list[FamilyMember]] = defaultdict(list)
    for member_id, logical_id in tree.logical_of.items():
        if member_id not in tree.leaving:
            groups[logical_id].append(tree.members[member_id])
    return groups


def visible_logical_ids(tree: AssembledTree) -> set[uuid.UUID]:
    """The people the root household may be SHOWN: everyone
    recorded in the root household or in a household it is itself identity-linked with
    (``direct_units``), plus blood relatives of the root from farther households.

    Degrees are still computed over every loaded household. A true blood relative's path
    runs only through people with smaller degrees, so they are shown with their path.
    A half-sibling's OTHER parent is not a blood relative and gets no degree
    (``compute_tree`` walks a half-sibling move only through the shared parent).

    The blood-relative ceiling is ``DEFAULT_MAX_DEGREE`` whatever ``max_degree`` the
    request asked for, so a client can't widen this boundary.

    Someone recorded only by other households that are deleting them is not shown."""
    shown = {lid for lid, d in tree.degrees.items() if d <= DEFAULT_MAX_DEGREE}
    shown.update(
        tree.logical_of[mid] for mid, m in tree.members.items() if m.family_id in tree.direct_units
    )
    return shown & group_representations(tree).keys()
