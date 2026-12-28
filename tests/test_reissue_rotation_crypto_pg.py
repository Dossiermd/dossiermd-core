"""Recovery reissue and a key change witness both real transaction lock orders."""

import asyncio
import hmac
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import select

from app.models.family import Membership, Role
from app.models.family_key import FamilyKey
from app.models.user import User
from app.security import recovery
from app.security.boundary import reissue_recovery_phrase
from app.security.opaque import unwrap_recovery_v4
from tests.crypto_write_cases import WriteCase, run_write_rotation_race
from tests.device_transport import _family_devices

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]


@pytest.mark.parametrize("first", ["writer", "rotation"], ids=["reissue-first", "rotation-first"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_reissue_serializes_with_rotation(pg_race, first, outcome):
    state = {}

    async def prepare_reissue(session, seed):
        actor_id = uuid4()
        session.add(
            User(
                id=actor_id,
                email=f"reissue-{actor_id}@example.com",
                password_hash="unused",
                display_name="Synthetic recovery owner",
            )
        )
        await session.flush()
        session.add(Membership(family_id=seed.family_id, user_id=actor_id, role=Role.owner))
        # The shared seed/control writer held its setup lock. End it before the
        # actual KDF, retaining no cipher across the preparation commit.
        await session.commit()
        assert not session.in_transaction()
        assert not session.info.get("family_crypto_locks")
        assert not session.info.get("family_crypto_leases")
        state["family_id"], state["actor_id"] = seed.family_id, actor_id
        state["material"] = await recovery.prepare_recovery_wrap(
            seed.family_id, family_engine=pg_race.engine
        )
        assert not session.in_transaction()
        assert not session.info.get("family_crypto_locks")

    async def run_reissue(session, seed):
        try:
            state["phrase"] = await reissue_recovery_phrase(
                session,
                seed.family_id,
                actor_id=str(state["actor_id"]),
                prepared=state["material"],
            )
        finally:
            state["material"].close()
        # Reissue changes only the key envelope. The generic runner independently
        # verifies all of its original literal record cells under the final key.
        return []

    case = WriteCase(
        "reissue-recovery",
        ("app.security.boundary.reissue_recovery_phrase",),
        run_reissue,
        prepare_reissue,
    )
    try:
        result = await run_write_rotation_race(pg_race, case, first=first, outcome=outcome)
        assert len({result.writer_pid, result.rotation_pid, result.observer_pid}) == 3
        assert result.blocking_edge_seen
        assert result.readable
        assert result.retired_lease_rejected
        assert state["material"]._closed and not any(state["material"].derived_key)
        family_id = state["family_id"]
        async with pg_race.observer() as observer:
            snapshot = (
                await observer.execute(
                    select(
                        FamilyKey.recovery_wrapped_dek,
                        FamilyKey.key_version,
                        FamilyKey.recovery_holder_user_id,
                        FamilyKey.recovery_phrase_disclosed,
                    ).where(FamilyKey.family_id == family_id)
                )
            ).one()
        rotation_committed = first == "writer" or outcome == "commit"
        assert snapshot.key_version == (2 if rotation_committed else 1)
        assert snapshot.recovery_wrapped_dek is not None
        if first == "rotation":
            assert snapshot.recovery_holder_user_id == state["actor_id"]
            assert not snapshot.recovery_phrase_disclosed
            opened = await asyncio.to_thread(
                unwrap_recovery_v4, family_id, state["phrase"], snapshot.recovery_wrapped_dek
            )
            _, current = _family_devices[family_id].families[family_id]
            # The phrase opens the keys the family uses now.
            assert hmac.compare_digest(opened, current)
        else:
            # A rolled-back reissue never installs its phrase. A committed first
            # reissue is likewise superseded by the later committed rotation.
            with pytest.raises(InvalidTag):
                await asyncio.to_thread(
                    unwrap_recovery_v4, family_id, state["phrase"], snapshot.recovery_wrapped_dek
                )
    finally:
        if material := state.get("material"):
            material.close()
        state.pop("phrase", None)
