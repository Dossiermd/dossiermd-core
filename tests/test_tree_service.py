"""Unit tests for degree-of-relatedness (pure graph logic, no DB)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from app.models.relationship import MemberRelationship, RelationType
from app.services.family_tree import RelEdge
from app.services.tree import (
    closure_parent_edges,
    compute_tree,
    shared_parent_edges,
    splits_full_siblings,
)


def _rel(frm: uuid.UUID, to: uuid.UUID, t: RelationType, half: bool = False) -> MemberRelationship:
    return MemberRelationship(from_member_id=frm, to_member_id=to, relation_type=t, half=half)


def test_closure_shares_parents_with_full_sibling():
    """The reported bug: a sibling with no parent edges should inherit them."""
    evan, nora, casey, owen, riley, felix = (uuid.uuid4() for _ in range(6))
    rels = [
        _rel(evan, casey, RelationType.parent),
        _rel(nora, casey, RelationType.parent),
        _rel(owen, casey, RelationType.sibling),  # Owen: sibling, no parent edges
        _rel(riley, casey, RelationType.partner),
        _rel(felix, riley, RelationType.parent),  # in-law: must NOT reach Casey/Owen
    ]
    added = set(closure_parent_edges(rels))
    assert (evan, owen) in added
    assert (nora, owen) in added
    # Felix is Riley's parent only — never Casey's or Owen's.
    assert (felix, casey) not in added
    assert (felix, owen) not in added
    # Idempotent: re-running with the additions yields nothing new.
    rels += [_rel(p, c, RelationType.parent) for (p, c) in added]
    assert closure_parent_edges(rels) == []


def test_closure_excludes_half_siblings():
    mom, a, b = (uuid.uuid4() for _ in range(3))
    rels = [
        _rel(mom, a, RelationType.parent),
        _rel(a, b, RelationType.sibling, half=True),  # half sibling
    ]
    assert closure_parent_edges(rels) == []


def test_closure_never_guesses_that_children_of_one_parent_are_full_siblings():
    """Two children of one father with different mothers each got the other's mother."""
    dad, mum1, mum2, kid1, kid2, kid3 = (uuid.uuid4() for _ in range(6))
    P = RelationType.parent
    rels = [
        _rel(dad, kid1, P),
        _rel(mum1, kid1, P),
        _rel(dad, kid2, P),
        _rel(mum2, kid2, P),
        _rel(dad, kid3, P),  # mother not recorded: still not a reason to name one
    ]
    assert closure_parent_edges(rels) == []


def test_closure_reaches_siblings_of_siblings_but_not_a_contradictory_group():
    dad, mum, other, a, b, c = (uuid.uuid4() for _ in range(6))
    P, S = RelationType.parent, RelationType.sibling
    rels = [_rel(a, b, S), _rel(b, c, S), _rel(dad, a, P), _rel(mum, c, P)]
    assert set(closure_parent_edges(rels)) == {(mum, a), (dad, b), (mum, b), (dad, c)}
    # Three recorded parents: these can't all be full siblings, so nothing is copied.
    assert closure_parent_edges([*rels, _rel(other, b, P)]) == []
    # Nor can they when two of them are recorded as half-siblings.
    assert closure_parent_edges([*rels, _rel(a, c, S, half=True)]) == []


def _reach(existing, parent, child):
    return set(
        shared_parent_edges(
            existing, new_from=parent, new_to=child, relation_type=RelationType.parent
        )
    )


def test_a_new_parent_reaches_siblings_unless_the_family_recorded_otherwise():
    dad, mum1, mum2, kid1, kid2 = (uuid.uuid4() for _ in range(5))
    P, S = RelationType.parent, RelationType.sibling
    shared_dad = [_rel(dad, kid1, P), _rel(dad, kid2, P)]
    assert _reach(shared_dad, mum1, kid1) == {(mum1, kid2)}
    # kid1 already has two parents, so kid2's mother isn't kid1's.
    assert _reach([*shared_dad, _rel(mum1, kid1, P)], mum2, kid2) == set()
    # A recorded half-sibling is not a full one just because they share a parent.
    assert _reach([*shared_dad, _rel(kid1, kid2, S, half=True)], mum1, kid1) == set()
    # Nor is that half-sibling's own full sibling.
    kid3, mum2 = uuid.uuid4(), uuid.uuid4()
    three = [*shared_dad, _rel(dad, kid3, P), _rel(kid2, kid3, S)]
    assert _reach([*three, _rel(kid1, kid2, S, half=True)], mum1, kid1) == set()
    # A guess never splits a recorded full-sibling pair (kid3 already has another mother).
    assert _reach([*three, _rel(mum2, kid3, P)], mum1, kid1) == set()
    # A half link recorded on the child's full sibling speaks for the child.
    on_sibling = [
        *shared_dad,
        _rel(dad, kid3, P),
        _rel(kid1, kid2, S),
        _rel(kid2, kid3, S, half=True),
    ]
    assert _reach(on_sibling, mum1, kid1) == {(mum1, kid2)}
    # Two guesses recorded as each other's half-siblings: neither is taken.
    between = [*shared_dad, _rel(dad, kid3, P), _rel(kid2, kid3, S, half=True)]
    assert _reach(between, mum1, kid1) == set()
    # Also when the half link runs through a guess's full sibling.
    kid4 = uuid.uuid4()
    through = [*three, _rel(dad, kid4, P), _rel(kid3, kid4, S, half=True)]
    assert _reach(through, mum1, kid1) == set()
    # A third parent is the child's own, even beside a recorded full sibling.
    third = [*shared_dad, _rel(mum2, kid1, P), _rel(kid1, kid2, S)]
    assert _reach(third, mum1, kid1) == set()
    # Nor is a guess added to a pair whose parents already disagree.
    other = uuid.uuid4()
    clash = [*shared_dad, _rel(kid2, kid3, S), _rel(mum2, kid3, P), _rel(other, kid3, P)]
    assert _reach(clash, mum1, kid1) == set()
    # Already the step-parent of the sibling: a second edge for the pair would collide.
    step = _rel(mum1, kid2, P)
    step.biological = False
    assert _reach([*shared_dad, step], mum1, kid1) == set()


def test_a_new_full_sibling_gets_both_parents_or_neither():
    dad, mum, other, a, b, x = (uuid.uuid4() for _ in range(6))
    P, S = RelationType.parent, RelationType.sibling
    rels = [_rel(dad, x, P), _rel(mum, x, P)]
    assert set(shared_parent_edges(rels, new_from=a, new_to=x, relation_type=S)) == {
        (dad, a),
        (mum, a),
    }
    # a's recorded full sibling b has another parent: not an arbitrary one of the two.
    rels += [_rel(a, b, S), _rel(other, b, P)]
    assert shared_parent_edges(rels, new_from=a, new_to=x, relation_type=S) == []


def test_a_new_full_sibling_never_overrides_a_recorded_half_link():
    dad, mum, a, b, c = (uuid.uuid4() for _ in range(5))
    P, S = RelationType.parent, RelationType.sibling
    rels = [_rel(p, kid, P) for p, kid in ((dad, a), (mum, a), (dad, b), (mum, b), (dad, c))]
    rels.append(_rel(a, b, S))
    assert shared_parent_edges(rels, new_from=c, new_to=b, relation_type=S) == [(mum, c)]
    half = _rel(a, c, S, half=True)
    assert shared_parent_edges([*rels, half], new_from=c, new_to=b, relation_type=S) == []


def test_full_siblings_clash_over_a_half_link_or_a_step_parent():
    dad, a, b, c = (uuid.uuid4() for _ in range(4))
    P, S = RelationType.parent, RelationType.sibling
    chain = [_rel(a, b, S), _rel(b, c, S)]
    assert not splits_full_siblings(chain[:1], chain[1])
    half = _rel(a, c, S, half=True)
    assert splits_full_siblings([chain[0], half], chain[1])
    assert splits_full_siblings(chain, half)
    step = _rel(dad, a, P)
    step.biological = False
    assert splits_full_siblings([step, _rel(dad, b, P)], chain[0])
    # Three people with one different parent each.
    one_each = [_rel(uuid.uuid4(), m, P) for m in (a, b, c)]
    assert splits_full_siblings([*one_each, chain[0]], chain[1])
    # An old clash never blocks the next edit, but nobody new is linked into it.
    assert not splits_full_siblings([*chain, half], _rel(dad, a, P))
    assert splits_full_siblings([*chain, half], _rel(a, uuid.uuid4(), S))


def test_a_new_full_sibling_never_gets_a_third_parent():
    dad, mum1, mum2, a, b = (uuid.uuid4() for _ in range(5))
    P = RelationType.parent
    rels = [_rel(dad, a, P), _rel(mum1, a, P), _rel(dad, b, P), _rel(mum2, b, P)]
    assert shared_parent_edges(rels, new_from=a, new_to=b, relation_type=RelationType.sibling) == []


def test_clinical_degrees():
    me, dad, mom, gpa, bro, aunt, cousin = (uuid.uuid4() for _ in range(7))
    P = RelationType.parent
    rels = [
        _rel(dad, me, P),
        _rel(mom, me, P),
        _rel(gpa, dad, P),  # grandfather of me
        _rel(dad, bro, P),
        _rel(mom, bro, P),  # bro shares both parents -> implicit sibling of me
        _rel(gpa, aunt, P),  # aunt shares gpa with dad -> dad's sibling
        _rel(aunt, cousin, P),  # cousin is aunt's child
    ]
    g = compute_tree(rels, me)
    assert g.degrees[me] == 0
    assert g.degrees[dad] == 1
    assert g.degrees[mom] == 1
    assert g.degrees[bro] == 1  # full sibling via shared parents
    assert g.degrees[gpa] == 2  # grandparent
    assert g.degrees[aunt] == 2  # parent's sibling
    assert g.degrees[cousin] == 3  # first cousin


def test_explicit_sibling_is_first_degree():
    a, b = uuid.uuid4(), uuid.uuid4()
    g = compute_tree([_rel(a, b, RelationType.sibling)], a)
    assert g.degrees[b] == 1


def test_partner_is_not_genetically_related():
    me, spouse = uuid.uuid4(), uuid.uuid4()
    g = compute_tree([_rel(me, spouse, RelationType.partner)], me)
    assert g.degrees[me] == 0
    assert spouse not in g.degrees  # no genetic path


def test_max_degree_bounds_traversal():
    chain = [uuid.uuid4() for _ in range(5)]  # great-great-...-grandparents chain
    rels = [_rel(chain[i], chain[i + 1], RelationType.parent) for i in range(4)]
    g = compute_tree(rels, chain[-1], max_degree=2)
    assert g.degrees[chain[-1]] == 0
    assert g.degrees[chain[-2]] == 1
    assert g.degrees[chain[-3]] == 2
    assert chain[0] not in g.degrees  # beyond max_degree


def test_symmetric_edges_are_deduped_in_display():
    a, b = uuid.uuid4(), uuid.uuid4()
    rels = [_rel(a, b, RelationType.sibling), _rel(b, a, RelationType.sibling)]
    g = compute_tree(rels, a)
    sibling_edges = [e for e in g.edges if e[2] == RelationType.sibling]
    assert len(sibling_edges) == 1


# --- Blended families: shared with the offline viewer's port -----------------

_BLENDED = json.loads(
    (Path(__file__).parent / "fixtures" / "blended_family_degrees_v1.json").read_text()
)["cases"]


@pytest.mark.parametrize("case", _BLENDED, ids=[c["name"] for c in _BLENDED])
def test_blended_family_degrees(case):
    """A half sibling (explicit ``half`` edge, or implicit through one shared parent) is
    degree 1, but the walk never climbs from them into their OTHER parent. The viewer's
    ``viewer/src/data/tree.test.ts`` reads the same vectors."""
    ids = {name: uuid.uuid4() for name in case["people"]}
    rels = [
        RelEdge(
            ids[e["from"]],
            ids[e["to"]],
            RelationType(e["type"]),
            e.get("half", False),
            e.get("biological", True),
        )
        for e in case["edges"]
    ]
    g = compute_tree(rels, ids[case["root"]])
    got = {name: g.degrees.get(mid) for name, mid in ids.items()}
    assert got == case["degrees"]


def test_unflushed_half_none_counts_as_full_sibling():
    """An unflushed ``MemberRelationship`` has ``half=None`` until its column default
    applies; that is a full sibling, so a parent recorded only on the sibling is reached."""
    a, b, f = (uuid.uuid4() for _ in range(3))
    rels = [
        MemberRelationship(from_member_id=a, to_member_id=b, relation_type=RelationType.sibling),
        _rel(f, b, RelationType.parent),
    ]
    assert rels[0].half is None
    assert compute_tree(rels, a).degrees[f] == 2
