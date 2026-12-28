"""Proofs: creators and settings use the same real family freeze."""

import asyncio
import datetime
import sys
import uuid
from contextvars import ContextVar
from dataclasses import dataclass

import pytest
from sqlalchemy import select, text, update

from app import db
from app.models.family import Family, FamilyMember
from app.models.intake import IntakeSubmission
from app.models.record import MedicalRecord
from app.models.supplement import Supplement, SupplementIntake
from app.security.envelope import FamilyCipher
from tests.capability_client import intake_submit
from tests.capability_helpers import link_token
from tests.test_intake import _auth, _ctx, _mint_link, _rich_answers

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.asyncio,
    pytest.mark.security_foundation,
]
_actor = ContextVar("creation_privacy_racer", default=None)


@dataclass
class CreationRaceResult:
    blocking_edge_observed: bool
    status: int
    created_flags: tuple[bool, ...]
    final_private: bool
    forbidden_decrypts: int
    intake_count: int
    submission_status: str | None


async def run_creation_privacy_race(pg_race, pg_client, monkeypatch, *, operation, privacy_first):
    from app.security import locks

    token, fid, mid = await _ctx(pg_client, f"creation-race-{uuid.uuid4()}@example.com")
    family_id, member_id = uuid.UUID(fid), uuid.UUID(mid)
    headers = _auth(token)
    body = _rich_answers()
    route = f"/families/{fid}/members/{mid}/intake-submissions"
    source_id = None
    sub_id = None
    if operation in {"reviewed_intake", "reviewed_erasure"}:
        link = await _mint_link(pg_client, token, fid, mid, password_protect=False)
        posted = await intake_submit(pg_client, link_token(link["url"]), body)
        assert posted.status_code == 200, posted.text
        async with db.SessionLocal() as session:
            sub_id = await session.scalar(
                select(IntakeSubmission.id).where(IntakeSubmission.family_id == family_id)
            )
        route = f"/families/{fid}/intake-submissions/{sub_id}/apply"
        body = None
    elif operation in {"voice", "voice_source"}:
        route = f"/families/{fid}/voice-intent/apply"
        body = {"kind": "supplement", "member_id": mid, "supplement_name": "CREATION-RACE"}
        if operation == "voice_source":
            created = await pg_client.post(
                f"/families/{fid}/supplements",
                headers=headers,
                json={"member_id": mid, "name": "CREATION-RACE", "exclude_from_processing": False},
            )
            assert created.status_code == 201, created.text
            source_id = uuid.UUID(created.json()["id"])
            body = {"kind": "supplement", "member_id": mid, "supplement_id": str(source_id)}
    first = "mutation" if privacy_first else "operation"
    held, release = asyncio.Event(), asyncio.Event()
    started = {key: asyncio.Event() for key in ("mutation", "operation")}
    pids = {}
    acquire = locks.acquire_family_crypto_lock

    async def observed_lock(session, target_family, *, blocking=False):
        actor = _actor.get()
        if actor and actor not in pids:
            pids[actor] = await session.scalar(text("SELECT pg_backend_pid()"))
            started[actor].set()
        result = await acquire(session, target_family, blocking=blocking)
        if actor == first and target_family == family_id and not held.is_set():
            held.set()
            await release.wait()
        return result

    for module in tuple(sys.modules.values()):
        if (
            module is not None
            and getattr(module, "__name__", "").startswith("app.")
            and getattr(module, "acquire_family_crypto_lock", None) is acquire
        ):
            monkeypatch.setattr(module, "acquire_family_crypto_lock", observed_lock)
    decrypt = FamilyCipher.decrypt
    decrypts = []

    def counted(cipher, *args, **kwargs):
        if _actor.get() == "operation":
            if not (kwargs.get("context") or b"").startswith(b"member:"):  # the person's own name
                decrypts.append(kwargs.get("context"))
        return decrypt(cipher, *args, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", counted)

    async def operate():
        if first != "operation":
            await held.wait()
        marker = _actor.set("operation")
        try:
            return await pg_client.post(route, headers=headers, json=body)
        finally:
            _actor.reset(marker)

    async def mutate():
        if first != "mutation":
            await held.wait()
        marker = _actor.set("mutation")
        try:
            if operation == "voice_source":
                changed = await pg_client.patch(
                    f"/families/{fid}/supplements/{source_id}",
                    headers=headers,
                    json={"exclude_from_processing": True},
                )
                assert changed.status_code == 200, changed.text
            elif operation == "reviewed_erasure":
                async with db.SessionLocal() as session:
                    await locks.acquire_family_crypto_lock(session, family_id, blocking=True)
                    await session.execute(
                        update(FamilyMember)
                        .where(FamilyMember.id == member_id)
                        .values(
                            erasure_requested_at=datetime.datetime(
                                2026, 10, 21, tzinfo=datetime.UTC
                            )
                        )
                    )
                    await session.commit()
            else:
                changed = await pg_client.patch(
                    f"/units/{fid}", headers=headers, json={"default_private": True}
                )
                assert changed.status_code == 200, changed.text
        finally:
            _actor.reset(marker)

    async def witness():
        await held.wait()
        other = "operation" if privacy_first else "mutation"
        await started[other].wait()
        await pg_race.assert_blocked(pids[other], pids[first])
        release.set()

    response, _, _ = await pg_race.run(operate, mutate, witness)
    async with db.SessionLocal() as session:
        record_flags = list(
            await session.scalars(
                select(MedicalRecord.exclude_from_processing).where(
                    MedicalRecord.family_id == family_id
                )
            )
        )
        supp_flags = list(
            await session.scalars(
                select(Supplement.exclude_from_processing).where(
                    Supplement.family_id == family_id,
                    Supplement.id != source_id if source_id else True,
                )
            )
        )
        intakes = list(
            await session.scalars(
                select(SupplementIntake.id).where(SupplementIntake.family_id == family_id)
            )
        )
        final = (
            (await session.get(Supplement, source_id)).exclude_from_processing
            if source_id
            else (await session.get(FamilyMember, member_id)).erasure_requested_at is not None
            if operation == "reviewed_erasure"
            else (await session.get(Family, family_id)).default_private
        )
        submission = await session.get(IntakeSubmission, sub_id) if sub_id else None
        return CreationRaceResult(
            True,
            response.status_code,
            tuple(record_flags + supp_flags),
            final,
            len(decrypts),
            len(intakes),
            submission.status if submission else None,
        )


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize(
    "operation", ["voice", "local_intake", "reviewed_intake", "voice_source", "reviewed_erasure"]
)
async def test_creation_uses_current_locked_privacy(
    pg_race, pg_client, monkeypatch, operation, privacy_first
):
    result = await run_creation_privacy_race(
        pg_race, pg_client, monkeypatch, operation=operation, privacy_first=privacy_first
    )
    assert result.blocking_edge_observed
    assert result.final_private
    if operation in {"voice_source", "reviewed_erasure"} and privacy_first:
        assert result.status in (404, 409)
        assert result.created_flags == ()
        assert result.forbidden_decrypts == 0
        assert result.intake_count == 0
        if operation == "reviewed_erasure":
            assert result.submission_status == "pending"
    else:
        assert result.status in (200, 201)
        if operation == "voice_source":
            assert result.intake_count == 1
        else:
            assert len(result.created_flags) == (1 if operation == "voice" else 6)
            assert all(
                flag is (privacy_first and operation != "reviewed_erasure")
                for flag in result.created_flags
            )
            if operation in {"reviewed_intake", "reviewed_erasure"}:
                assert result.submission_status == "applied"
