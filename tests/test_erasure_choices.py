"""Pure shared-choice ownership policy, used against both locked membership views."""

from __future__ import annotations

import uuid

import pytest

from app.models.family import Membership, Role


@pytest.mark.parametrize(
    "stays", ["everything", "placeholder", "placeholder_hereditary", "nothing"]
)
@pytest.mark.parametrize(
    "roles,successor,code",
    [
        (["owner", "member"], None, "new_owner_required"),
        (["owner", "member"], 1, None),
        (["owner", "viewer"], 1, None),
        (["owner", "owner"], None, None),
        (["owner", "owner", "member"], 2, None),
        (["member", "owner"], None, None),
        (["admin", "owner"], None, None),
        (["viewer", "owner"], None, None),
        (["owner", "member"], 0, "invalid_successor"),
        (["owner", "member"], 2, "invalid_successor"),
        (["member", "owner"], 1, "owner_only"),
        (["admin", "owner"], 1, "owner_only"),
        (["viewer", "owner"], 1, "owner_only"),
        (["member", "owner"], 0, "invalid_successor"),
        (["member", "owner"], 2, "invalid_successor"),
    ],
)
def test_validate_shared_choice(roles, successor, code, stays):
    from app.services.erasure.cut import SharedChoiceError, validate_shared_choice

    memberships = [
        Membership(family_id=uuid.UUID(int=100), user_id=uuid.UUID(int=i + 1), role=Role(role))
        for i, role in enumerate(roles)
    ]
    before = [(m.user_id, m.role) for m in memberships]
    choice = (stays, uuid.UUID(int=successor + 1) if successor is not None else None)
    surviving_owner = "owner" in roles[1:]
    if code is None:
        assert (
            validate_shared_choice(
                memberships, memberships[0].user_id, choice, surviving_owner=surviving_owner
            )
            is None
        )
    else:
        with pytest.raises(SharedChoiceError) as error:
            validate_shared_choice(
                memberships, memberships[0].user_id, choice, surviving_owner=surviving_owner
            )
        assert error.value.code == code and str(error.value) == code
    assert [(m.user_id, m.role) for m in memberships] == before


def test_shared_choice_does_not_count_an_unavailable_owner():
    from app.services.erasure.cut import SharedChoiceError, validate_shared_choice

    memberships = [
        Membership(family_id=uuid.UUID(int=100), user_id=uuid.UUID(int=i + 1), role=role)
        for i, role in enumerate([Role.owner, Role.owner, Role.member])
    ]
    with pytest.raises(SharedChoiceError) as error:
        validate_shared_choice(
            memberships,
            memberships[0].user_id,
            ("everything", None),
            surviving_owner=False,
        )
    assert error.value.code == "new_owner_required"
    assert (
        validate_shared_choice(
            memberships,
            memberships[0].user_id,
            ("everything", memberships[2].user_id),
            surviving_owner=False,
        )
        is None
    )
