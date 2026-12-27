"""Every mint hasher and the hidden archive KDF use the ONE admitted lane.

SQLite cases use ``AdmittingLeaseEngine`` (the explicitly named process-only adapter); the
real family exclusion is proven by the PG counterparts in ``tests/test_cost_admission.py``
and the domain races (needs PostgreSQL).
"""

from __future__ import annotations

import ast
import asyncio
import io
import os
import threading
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from tests.foreground_cases import (
    MINT_DRIVEN,
    MINT_EFFECT_ENTRIES,
    MINT_ENTRIES,
    MINT_INVENTORY_ONLY,
    MintCases,
)
from tests.report_review_cases import enforced_mode  # noqa: F401 — fixture
from tests.source_roots import python_sources

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]
ROOT = Path(__file__).resolve().parents[1]

PLAN_INVENTORY = (
    "document collection report hub_report intake schedule_create schedule_recipient "
    "schedule_password schedule_cron breakglass_release breakglass_reissue "
    "public_document_verify public_report_verify public_intake_verify admin_create "
    "admin_update admin_bootstrap cli_admin demo_login demo_share demo_schedule "
    "recovery_prepare archive_wrap archive_unwrap signup password_reset password_change "
    "account_recover invite_registration"
).split()


@pytest.fixture
def mint_cases(client, monkeypatch):
    return MintCases(client, monkeypatch)


def test_the_inventory_is_the_plans_and_every_entry_is_accounted_for():
    assert list(MINT_ENTRIES) == PLAN_INVENTORY
    assert set(MINT_DRIVEN) | set(MINT_INVENTORY_ONLY) == set(MINT_ENTRIES)
    assert not set(MINT_DRIVEN) & set(MINT_INVENTORY_ONLY)


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", sorted(MINT_DRIVEN))
async def test_every_mint_hasher_is_admitted_off_loop(entry, mint_cases):
    observed = await mint_cases.run(entry, saturated=False)
    assert observed.status in (None, 200, 201), observed.status
    assert observed.kdf_calls == observed.expected_kdf_calls
    assert len(observed.hasher_threads) == observed.expected_kdf_calls
    assert all(thread != observed.loop_thread for thread in observed.hasher_threads)
    assert observed.default_executor_submissions == 0
    assert observed.kdf_under_domain_lock == 0
    assert observed.family_keys == observed.expected_family_keys


@pytest.mark.parametrize(
    "entry",
    [
        *MINT_EFFECT_ENTRIES,
        "public_intake_verify",
    ],
)
async def test_saturated_kdf_lane_refuses_with_retry_after_and_no_effects(entry, mint_cases):
    observed = await mint_cases.run(entry, saturated=True)
    assert observed.status == 503
    assert observed.retry_after is not None and int(observed.retry_after) > 0
    assert observed.new_rows == 0
    assert observed.hasher_threads == []


# --- the callsite inventory: a new bypass of the admitted lane fails here ----------------

PRIMITIVES = {
    "hash_password",
    "hash_secret_raw",
    "_derive",
    "_hash_secret",
    # The recovery wrap (Argon2id over the recovery phrase).
    "derive_recovery_key",
    "wrap_recovery_v4",
    "unwrap_recovery_v4",
}

#: (file, enclosing function, primitive). Only the pure primitive definitions, operations
#: handed to ``run_kdf``/an admitted preparation, and explicit synchronous utilities.
ALLOWED_PRIMITIVE_SITES = {
    # Archive: the pure derive; the admitted preparation; two sync compatibility utilities.
    ("app/export/archive_crypto.py", "_derive", "hash_secret_raw"),
    ("app/export/archive_crypto.py", "prepare_archive_key.derive", "_derive"),
    ("app/export/archive_crypto.py", "unwrap_stream", "_derive"),
    ("app/export/archive_crypto.py", "wrap_stream", "_derive"),
    # The pure password primitive and its admitted async wrapper.
    ("app/security/passwords.py", "hash_password", "_hasher.hash"),
    ("app/security/passwords.py", "hash_password_async", "hash_password"),
    # Recovery: the pure derive, its two synchronous users and the prepared (admitted) builder.
    ("app/security/opaque.py", "derive_recovery_key", "hash_secret_raw"),
    ("app/security/opaque.py", "wrap_recovery_v4", "derive_recovery_key"),
    ("app/security/opaque.py", "unwrap_recovery_v4", "derive_recovery_key"),
    ("app/security/recovery.py", "_prepare_wrap", "derive_recovery_key"),
    # The share-link synchronous primitive (tests/explicit utilities only).
    ("app/services/share_link.py", "hash_password", "_hash_secret"),
    # The OPAQUE key stretch, which only the client-side reference (tests, golden vectors) runs.
    ("app/security/opaque.py", "_ksf_stretch", "hash_secret_raw"),
    # Device-sealed outward sharing: the share-password derive is a client-side reference
    # (tests, golden vectors); the server only ever checks the stored verifier.
    ("app/security/outward_seal.py", "password_keys", "hash_secret_raw"),
    # Run in a worker thread by the backup restore (asyncio.to_thread): off the event loop, but
    # not yet admitted through run_kdf's lane.
    ("app/backup/archive.py", "_unwrap_v3_recovery_sync", "unwrap_recovery_v4"),
    # Phrase-only OPAQUE reset: the per-family try, run inside one operation handed to
    # run_kdf by _phrase_authority.
    ("app/api/opaque_auth.py", "_try_phrase", "unwrap_recovery_v4"),
}


async def test_a_new_family_derives_its_recovery_wrap_once_and_never_under_its_lock(
    client, monkeypatch
):
    """The slow derivation runs in the process KDF lane, in a worker thread, before the family's
    lock is taken: a second one, or one under the lock, would hold up every other writer."""
    import threading

    import app.db as _db
    from app.models.family_key import FamilyKey
    from app.models.user import User
    from app.security import recovery
    from app.security.opaque import unwrap_recovery_v4
    from app.security.xwing import xwing_keygen_derand
    from app.services import units

    loop_thread = threading.get_ident()
    derived_on: list[int] = []
    order: list[str] = []
    real_derive, real_lock = recovery.derive_recovery_key, units.acquire_family_crypto_lock

    def observed_derive(*args, **kwargs):
        derived_on.append(threading.get_ident())
        order.append("derive")
        return real_derive(*args, **kwargs)

    async def observed_lock(*args, **kwargs):
        order.append("lock")
        return await real_lock(*args, **kwargs)

    monkeypatch.setattr(recovery, "derive_recovery_key", observed_derive)
    monkeypatch.setattr(units, "acquire_family_crypto_lock", observed_lock)
    async with _db.SessionLocal() as db:
        owner = User(
            email="one-derivation@example.com",
            password_hash="x",
            display_name="Owner",
            pub_user_kem=xwing_keygen_derand(os.urandom(32)).public_key,
        )
        db.add(owner)
        await db.commit()
        family, phrase = await units.create_unit(
            db, owner=owner, name="Unit", is_personal=True, self_member_name=None
        )
        await db.commit()
        key = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == family.id))
    assert order[:2] == ["derive", "lock"] and order.count("derive") == 1
    assert len(derived_on) == 1 and derived_on[0] != loop_thread
    # The wrap it stored opens with the phrase the person is shown.
    assert len(unwrap_recovery_v4(family.id, phrase, bytes(key.recovery_wrapped_dek))) == 128


def _primitive_sites() -> set[tuple[str, str, str]]:
    def name_of(func):
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            if (
                func.attr == "hash"
                and isinstance(func.value, ast.Name)
                and func.value.id == "_hasher"
            ):
                return "_hasher.hash"
            return func.attr
        return None

    class Visitor(ast.NodeVisitor):
        def __init__(self, rel):
            self.rel, self.stack, self.sites = rel, [], set()

        def visit_FunctionDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            where = ".".join(self.stack) or "<module>"
            called = name_of(node.func)
            if called in PRIMITIVES or called == "_hasher.hash":
                self.sites.add((self.rel, where, called))
            for arg in [*node.args, *(k.value for k in node.keywords)]:
                # A primitive handed over as a callable (to_thread(hash_password, ...)).
                if isinstance(arg, (ast.Name, ast.Attribute)) and name_of(arg) in PRIMITIVES:
                    self.sites.add((self.rel, where, f"{name_of(arg)}<callable>"))
            self.generic_visit(node)

    sites: set[tuple[str, str, str]] = set()
    for path, _ in python_sources(ROOT):
        visitor = Visitor(str(path.relative_to(ROOT)))
        visitor.visit(ast.parse(path.read_text()))
        sites |= visitor.sites
    return sites


def test_every_kdf_primitive_callsite_is_reviewed():
    assert _primitive_sites() == ALLOWED_PRIMITIVE_SITES


def test_the_inventory_rejects_a_new_unadmitted_bypass(tmp_path, monkeypatch):
    """Meta: a module calling the primitive through ``asyncio.to_thread`` is caught."""
    import tests.test_mint_kdf as this

    fake_root = tmp_path
    (fake_root / "app").mkdir()
    (fake_root / "app" / "bypass.py").write_text(
        "import asyncio\nfrom app.services.share_link import hash_password\n"
        "async def mint(p):\n    return await asyncio.to_thread(hash_password, p)\n"
    )
    monkeypatch.setattr(this, "ROOT", fake_root)
    assert _primitive_sites() == {("app/bypass.py", "mint", "hash_password<callable>")}


# --- the shared share-password helpers ---------------------------------------------------


async def test_share_password_is_normalized_once_and_admitted():
    from app.services import share_link

    stored = await share_link.hash_share_password_async(
        "abc-def-ghj", family_id=uuid.uuid4(), family_engine=None
    )
    assert share_link.check_share_password(stored, "ABCDEFGHJ")
    assert share_link.check_share_password(stored, "abc def ghj")


async def test_a_locked_caller_passing_a_raw_password_is_a_programming_error(db_session):
    from app.security.locks import acquire_family_crypto_lock
    from app.services import share_link

    family_id = uuid.uuid4()
    await acquire_family_crypto_lock(db_session, family_id, blocking=True)
    with pytest.raises(RuntimeError, match="before taking domain locks"):
        await share_link.prepared_hash(
            db_session, family_id=family_id, password="RAW-PAS-SWD", password_hash=None
        )
    with pytest.raises(RuntimeError):
        await share_link.prepare_share_password(db_session, family_id)
    await db_session.rollback()
    with pytest.raises(ValueError):
        await share_link.prepared_hash(
            db_session, family_id=family_id, password="RAW", password_hash="prepared"
        )
    assert (
        await share_link.prepared_hash(
            db_session, family_id=family_id, password=None, password_hash="prepared"
        )
        == "prepared"
    )


# --- the archive outer wrapper: one admitted derive, framing unchanged --------------------


async def test_prepared_archive_round_trip_matches_the_sync_format():
    from app.export import archive_crypto

    payload = b"PK" + bytes(range(256)) * 9000  # > 2 MiB: three frames
    salt = archive_crypto.new_archive_salt()
    wrapped = io.BytesIO()
    with await archive_crypto.prepare_archive_key(
        "phrase", salt, family_id=None, family_engine=None
    ) as key:
        archive_crypto.wrap_stream_prepared(io.BytesIO(payload), wrapped, key)
    # The synchronous utility still opens a prepared-wrapped archive and vice versa.
    plain = io.BytesIO()
    archive_crypto.unwrap_stream(io.BytesIO(wrapped.getvalue()), plain, "phrase")
    assert plain.getvalue() == payload
    legacy = io.BytesIO()
    archive_crypto.wrap_stream(io.BytesIO(payload), legacy, "phrase")
    source = io.BytesIO(legacy.getvalue())
    with await archive_crypto.prepare_archive_key(
        "phrase", archive_crypto.read_archive_salt(source), family_id=None, family_engine=None
    ) as key:
        out = io.BytesIO()
        archive_crypto.unwrap_stream_prepared(source, out, key)
    assert out.getvalue() == payload


async def test_wrong_passphrase_corruption_and_oversized_frames_are_refused():
    import struct

    from app.export import archive_crypto

    wrapped = io.BytesIO()
    archive_crypto.wrap_stream(io.BytesIO(b"PK synthetic"), wrapped, "phrase")
    data = wrapped.getvalue()
    source = io.BytesIO(data)
    with await archive_crypto.prepare_archive_key(
        "wrong", archive_crypto.read_archive_salt(source), family_id=None, family_engine=None
    ) as key:
        with pytest.raises(archive_crypto.ArchivePassphraseError):
            archive_crypto.unwrap_stream_prepared(source, io.BytesIO(), key)
    header = len(archive_crypto.MAGIC) + 16 + 4
    oversized = data[:header] + struct.pack(">I", 1024 * 1024 + 17) + b"\x00" * 8
    with pytest.raises(archive_crypto.ArchivePassphraseError, match="corrupt frame"):
        archive_crypto.unwrap_stream(io.BytesIO(oversized), io.BytesIO(), "phrase")
    # A header whose salt changed after preparation is refused.
    other = archive_crypto.PreparedArchiveKey(b"\x01" * 16, bytearray(32))
    with pytest.raises(archive_crypto.ArchivePassphraseError, match="changed"):
        archive_crypto.unwrap_stream_prepared(io.BytesIO(data), io.BytesIO(), other)


async def test_a_cancelled_preparation_zeroes_the_late_key(monkeypatch):
    from app.export import archive_crypto

    started, release = threading.Event(), threading.Event()
    produced: list[archive_crypto.PreparedArchiveKey] = []
    real_init = archive_crypto.PreparedArchiveKey.__init__

    def slow_derive(passphrase, salt):
        started.set()
        release.wait(10)
        return b"\x07" * 32

    def remember(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        produced.append(self)

    monkeypatch.setattr(archive_crypto, "_derive", slow_derive)
    monkeypatch.setattr(archive_crypto.PreparedArchiveKey, "__init__", remember)
    task = asyncio.create_task(
        archive_crypto.prepare_archive_key("p", b"\x00" * 16, family_id=None, family_engine=None)
    )
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The abandoned key is created and zeroed off-loop: poll for the zeroed state itself.
    async with asyncio.timeout(5):
        while not (produced and produced[0].key == bytearray(32)):
            await asyncio.sleep(0.01)


async def test_archive_derive_is_refused_when_the_lane_is_saturated(monkeypatch):
    from app.export import archive_crypto
    from app.services import cost_admission

    stop, entered = threading.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()

    def hold():
        loop.call_soon_threadsafe(entered.set)
        stop.wait(30)

    holders = []
    for _ in range(2):
        entered.clear()
        holders.append(asyncio.create_task(cost_admission.run_kdf(hold)))
        await asyncio.wait_for(entered.wait(), 10)
    try:
        with pytest.raises(HTTPException) as busy:
            await archive_crypto.prepare_archive_key(
                "phrase", b"\x00" * 16, family_id=None, family_engine=None
            )
        assert busy.value.status_code == 503
        assert busy.value.detail["code"] == "kdf_busy"
    finally:
        stop.set()
        await asyncio.gather(*holders)
