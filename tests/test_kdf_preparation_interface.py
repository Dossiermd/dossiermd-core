"""The named matrix must stay exact and cannot turn missing probes into evidence."""

import asyncio
import uuid

import pytest
from sqlalchemy import event, select

from tests.crypto_kdf_cases import (
    DEFERRED_KDF_PREPARATION_CASES,
    DEMO_KDF_OPERATIONS,
    KDF_PREPARATION_CASES,
    KdfObservations,
    observations,
    run_parked_kdf,
)
from tests.edition import hosted

pytestmark = pytest.mark.security_foundation


def test_kdf_preparation_matrix_is_exact_lifecycle_and_restore_product():
    """The preparation table includes both restores."""
    from tests import crypto_write_cases
    from tests.crypto_kdf_cases import KdfPreparationResult

    assert crypto_write_cases.KDF_PREPARATION_CASES is KDF_PREPARATION_CASES
    assert crypto_write_cases.KdfPreparationResult is KdfPreparationResult
    assert crypto_write_cases.run_parked_kdf is run_parked_kdf
    expected = {
        **dict.fromkeys(
            ("provision", "unit_create", "demo_unit_create"), {"unchanged", "destination_created"}
        ),
        **dict.fromkeys(("reissue", "rotation"), {"unchanged", "rotation", "reissue"}),
        **dict.fromkeys(
            ("restore_v1", "restore_v2"), {"unchanged", "destination_created", "erasure_accepted"}
        ),
        **dict.fromkeys(
            ("detach_reprovision", "erasure_reprovision", "move_out"),
            {"unchanged", "rotation", "membership_revoked"},
        ),
        **dict.fromkeys(
            ("graduation_password", "invite_registration_password"),
            {"unchanged", "invitation_spent", "subject_changed"},
        ),
        **dict.fromkeys(
            ("signup_verify", "signup_link"),
            {"unchanged", "challenge_consumed", "challenge_payload_changed"},
        ),
        "demo_password": {"unchanged", "demo_owner_changed"},
        "account_recovery_password": {"unchanged", "reissue", "password_changed"},
        **dict.fromkeys(
            ("reissue_password", "change_email_password"),
            {"unchanged", "password_changed", "membership_revoked"},
        ),
        "closure_password": {"unchanged", "password_changed", "membership_set_changed"},
    }
    if not hosted():
        # The demo's pairs need the hosted extension (tests/crypto_kdf_cases.py).
        expected = {k: v for k, v in expected.items() if k not in DEMO_KDF_OPERATIONS}
    assert set(KDF_PREPARATION_CASES) == {
        (operation, change) for operation, changes in expected.items() for change in changes
    }
    assert len(KDF_PREPARATION_CASES) == len(set(KDF_PREPARATION_CASES)) == (53 if hosted() else 49)
    assert DEFERRED_KDF_PREPARATION_CASES == ()


def test_kdf_result_refuses_missing_worker_observations():
    with pytest.raises(AssertionError):
        KdfObservations().result()


async def test_kdf_helper_rejects_invalid_pair_before_store_access():
    with pytest.raises(ValueError, match="unsupported KDF preparation pair"):
        await run_parked_kdf(None, operation="rotation", change="destination_created")


@pytest.mark.parametrize("phase", ["recovery", "hash"])
@pytest.mark.parametrize("child_task", [False, True])
async def test_kdf_observer_counts_real_early_sql_without_inventing_availability(
    db_session, monkeypatch, phase, child_task
):
    from app.models.family import Family
    from app.security import passwords, recovery
    from tests.test_lifecycle_crypto_preparation_pg import KdfCheckpoint

    observed = KdfObservations()
    token = observations.set(observed)
    engine = db_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", observed.observe_statement)
    checkpoint = KdfCheckpoint(monkeypatch, phase)
    destination = uuid.uuid4()

    async def deliberately_early_write():
        db_session.add(Family(id=destination, name="Synthetic observation control"))
        await db_session.flush()
        if phase == "recovery":
            material = await recovery.prepare_recovery_wrap(destination)
            material.close()
        else:
            await passwords.hash_password_async("Synthetic observation password 718")

    async def operation():
        if child_task:
            await asyncio.create_task(deliberately_early_write())
        else:
            await deliberately_early_write()

    task = checkpoint.start(operation())
    try:
        await checkpoint.wait(task)
        inserted = await db_session.scalar(select(Family.id).where(Family.id == destination))
        assert inserted == destination
        observed.authority_outcomes.append((False, inserted is not None))
        assert not observed.result().material_closed
        checkpoint.release.set()
        await asyncio.wait_for(task, 20)
        result = observed.result()
        assert result.writes_before_release == 1
        assert result.material_closed
        assert not result.crypto_lock_available
        assert not result.target_row_available
        assert not result.current_key_readable
        observed.authority_outcomes.append((True, inserted is not None))
        assert observed.result().stale_authority_applied
        if phase == "recovery":
            actual_material = checkpoint.materials.pop()
            try:
                assert not observed.result().material_closed
            finally:
                checkpoint.materials.append(actual_material)
    finally:
        checkpoint.release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        event.remove(engine, "before_cursor_execute", observed.observe_statement)
        observations.reset(token)
