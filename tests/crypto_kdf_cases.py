"""Named preparation interface backed by actual lifecycle/KDF observations."""

from __future__ import annotations

import tempfile
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from sqlalchemy import event

from tests.edition import hosted, hosted_cases

# Reviewed lifecycle and restore preparation products.
KDF_PREPARATION_CASES = tuple(
    (operation, change)
    for operations, changes in (
        (("provision", "unit_create", "demo_unit_create"), ("unchanged", "destination_created")),
        (("reissue", "rotation"), ("unchanged", "rotation", "reissue")),
        (
            ("detach_reprovision", "erasure_reprovision", "move_out"),
            ("unchanged", "rotation", "membership_revoked"),
        ),
        (
            ("graduation_password", "invite_registration_password"),
            ("unchanged", "invitation_spent", "subject_changed"),
        ),
        (
            ("signup_verify", "signup_link"),
            ("unchanged", "challenge_consumed", "challenge_payload_changed"),
        ),
        (("demo_password",), ("unchanged", "demo_owner_changed")),
        (("account_recovery_password",), ("unchanged", "reissue", "password_changed")),
        (
            ("reissue_password", "change_email_password"),
            ("unchanged", "password_changed", "membership_revoked"),
        ),
        (("closure_password",), ("unchanged", "password_changed", "membership_set_changed")),
    )
    for operation in operations
    for change in changes
)
DEFERRED_KDF_PREPARATION_CASES = tuple(
    (operation, change)
    for operation in ("restore_v1", "restore_v2")
    for change in ("unchanged", "destination_created", "erasure_accepted")
)

KDF_PREPARATION_CASES += DEFERRED_KDF_PREPARATION_CASES
DEFERRED_KDF_PREPARATION_CASES = ()
# The demo's pairs run the hosted demo seeder: in the matrix only when the extension is loaded.
DEMO_KDF_OPERATIONS = frozenset({"demo_unit_create", "demo_password"})
if not hosted():
    KDF_PREPARATION_CASES = tuple(
        case for case in KDF_PREPARATION_CASES if case[0] not in DEMO_KDF_OPERATIONS
    )


@dataclass(frozen=True)
class KdfPreparationResult:
    crypto_lock_available: bool
    target_row_available: bool
    writes_before_release: int
    current_key_readable: bool
    stale_authority_applied: bool
    material_closed: bool


@dataclass
class KdfObservations:
    """Mutable receipts filled only by SQL, worker checkpoints and post-apply checks."""

    checkpoints: list = field(default_factory=list)
    crypto_probes: list[bool] = field(default_factory=list)
    target_probes: list[bool] = field(default_factory=list)
    writes: int = 0
    readable_cells: int = 0
    expected_key_removals: list[bool] = field(default_factory=list)
    authority_outcomes: list[tuple[bool, bool]] = field(default_factory=list)

    def observe_statement(self, _connection, _cursor, statement, _parameters, context, _many):
        checkpoint = operation_checkpoint.get()
        if checkpoint not in self.checkpoints or checkpoint.release.is_set():
            return
        if (
            context.isinsert
            or context.isupdate
            or context.isdelete
            or statement.lstrip().split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE"}
        ):
            self.writes += 1

    def result(self) -> KdfPreparationResult:
        assert self.checkpoints and all(
            checkpoint.entered.is_set() for checkpoint in self.checkpoints
        )
        assert self.authority_outcomes, "missing final authority/apply observation"
        return KdfPreparationResult(
            crypto_lock_available=bool(self.crypto_probes) and all(self.crypto_probes),
            target_row_available=bool(self.target_probes) and all(self.target_probes),
            writes_before_release=self.writes,
            current_key_readable=(
                self.readable_cells > 0
                or bool(self.expected_key_removals)
                and all(self.expected_key_removals)
            ),
            stale_authority_applied=any(
                required_refusal and applied
                for required_refusal, applied in self.authority_outcomes
            ),
            material_closed=all(
                checkpoint.release.is_set()
                and bool(checkpoint.thread_ids)
                and len(checkpoint.thread_ids) == len(checkpoint.finished_thread_ids)
                and (
                    bool(checkpoint.materials)
                    if checkpoint.phase == "recovery" or checkpoint.destinations
                    else True
                )
                for checkpoint in self.checkpoints
            )
            and all(
                material._closed
                and all(
                    not any(key)
                    for key in (
                        [material.derived_key]
                        if hasattr(material, "derived_key")
                        else material.derived_keys.values()
                    )
                )
                for checkpoint in self.checkpoints
                for material in checkpoint.materials
            ),
        )


observations: ContextVar[KdfObservations | None] = ContextVar(
    "parked_kdf_observations", default=None
)
operation_checkpoint: ContextVar[object | None] = ContextVar("parked_kdf_operation", default=None)


async def run_parked_kdf(harness, *, operation: str, change: str) -> KdfPreparationResult:
    """Run real lifecycle adapters; no flags substitute for a PostgreSQL probe."""
    if (operation, change) not in KDF_PREPARATION_CASES:
        raise ValueError("unsupported KDF preparation pair")
    from tests import test_lifecycle_crypto_preparation_pg as lifecycle
    from tests.conftest import MailCapture
    from tests.test_backup_restore_pg import run_parked_restore_kdf

    observed = KdfObservations()
    token = observations.set(observed)
    event.listen(harness.engine.sync_engine, "before_cursor_execute", observed.observe_statement)
    try:
        with (
            pytest.MonkeyPatch.context() as monkeypatch,
            tempfile.TemporaryDirectory() as directory,
        ):
            mail = MailCapture()
            monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
            monkeypatch.setattr("app.services.units.email_delivery_configured", lambda: True)
            monkeypatch.setattr("app.api.units.email_delivery_configured", lambda: True)
            async with lifecycle.lifecycle_client_context(
                harness, monkeypatch, Path(directory)
            ) as client:
                if operation in {"restore_v1", "restore_v2"}:
                    await run_parked_restore_kdf(harness, monkeypatch, operation, change)
                elif (operation, change) in lifecycle.CORE_CASES:
                    await lifecycle._run_core(harness, client, monkeypatch, operation, change)
                elif (operation, change) in lifecycle.AUTH_CASES:
                    await lifecycle._run_auth(harness, client, monkeypatch, operation, change, mail)
                elif (operation, change) in lifecycle.SIGNUP_CASES:
                    # Both password and recovery KDF phases belong to each signup pair.
                    for phase in ("verify", "recovery"):
                        with pytest.MonkeyPatch.context() as phase_patch:
                            await lifecycle._run_signup(
                                harness, client, phase_patch, mail, operation, change, phase
                            )
                elif (operation, change) in lifecycle.DEPARTURE_CASES:
                    await lifecycle._run_departure(
                        harness, client, monkeypatch, operation, change, mail
                    )
                else:
                    demo = hosted_cases("test_lifecycle_crypto_preparation_pg")
                    await demo._run_demo(harness, client, monkeypatch, operation, change)
            await mail.flush()
        return observed.result()
    finally:
        event.remove(
            harness.engine.sync_engine, "before_cursor_execute", observed.observe_statement
        )
        observations.reset(token)
