"""A key epoch committed while a write is open
refuses that write's commit.

The fence reads the family's epoch ``FOR SHARE`` at commit, so a rotation that has moved the
epoch but not committed blocks the writer until it does, and the writer then sees the new epoch.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import func, select, update

from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord, RecordType
from app.models.user import User
from app.security.boundary import StaleKeyEpochError, open_family_cipher, provision_tno_family_key
from app.security.envelope import generate_dek
from app.security.grant_context import with_vault_bundle
from app.security.key_commitment import commit_standard
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle
from app.security.xwing import xwing_keygen

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]


async def _seed(session, dk_std: bytes) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    user = User(email=f"fence-{uuid.uuid4().hex[:8]}@example.com", display_name="O", is_active=True)
    fam = Family(name="Fence")
    session.add_all([user, fam])
    await session.flush()
    member = FamilyMember(family_id=fam.id, user_id=user.id, display_name="O", is_self=True)
    session.add_all([member, Membership(user_id=user.id, family_id=fam.id, role=Role.owner)])
    await session.flush()
    key = await provision_tno_family_key(
        session,
        fam.id,
        owner_user_id=user.id,
        wrapped_vk=b"client-wrapped-vk-placeholder",
        pub_vault=xwing_keygen().public_key,
        pub_vault_private=xwing_keygen().public_key,
    )
    # As if the owner had unlocked once: the key may write.
    key.kc_std = commit_standard(dk_std, fam.id, 1)
    await session.commit()
    return user.id, fam.id, member.id


async def test_a_rotation_committed_during_a_write_refuses_the_write(pg_race):
    async with pg_race.observer() as setup:
        dk_std = generate_dek()
        uid, fid, mid = await _seed(setup, dk_std)
    written, moved, committing = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async with (
        pg_race.participant("writer") as writer,
        pg_race.participant("rotator") as rotator,
    ):

        async def write() -> BaseException | None:
            bundle = VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std))
            with with_vault_bundle(bundle):
                async with open_family_cipher(
                    writer.session, fid, Principal.user(str(uid)), reason="t"
                ) as c:
                    writer.session.add(
                        MedicalRecord(
                            family_id=fid,
                            member_id=mid,
                            record_type=RecordType.note,
                            title_ciphertext=c.encrypt(b"x", context=b"record:fence"),
                        )
                    )
                    await writer.session.flush()
                written.set()
                await moved.wait()
                committing.set()
                try:
                    await writer.session.commit()
                except StaleKeyEpochError as exc:
                    await writer.session.rollback()
                    return exc
            return None

        async def rotate() -> None:
            await written.wait()
            # Another writer's rotation, without the advisory lock: only the fence stops it.
            await rotator.session.execute(
                update(FamilyKey).where(FamilyKey.family_id == fid).values(key_epoch=2)
            )
            moved.set()
            await committing.wait()
            await pg_race.assert_blocked(writer.pid, rotator.pid)
            await rotator.session.commit()

        refused, _ = await pg_race.run(write, rotate)

    assert isinstance(refused, StaleKeyEpochError)
    assert refused.status_code == 428
    assert refused.detail["expected_key_epoch"] == 2
    async with pg_race.observer() as check:
        count = await check.scalar(
            select(func.count()).select_from(MedicalRecord).where(MedicalRecord.family_id == fid)
        )
    assert count == 0
