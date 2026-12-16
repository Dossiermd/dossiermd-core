"""Auth schema authority constraints."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import BigInteger, create_engine, delete, insert, inspect, select, text
from sqlalchemy.exc import IntegrityError

import app.models as models
from app.models import AdminUser, Base, User, UserDevice
from app.models.auth_session import (
    AuthSession,
    BrowserAuthContext,
    LegacyRefreshExchange,
    RefreshCredential,
    TotpUsedStep,
)

AUTH_TABLES = {
    "auth_sessions",
    "refresh_credentials",
    "browser_auth_contexts",
    "legacy_refresh_exchanges",
    "totp_used_steps",
}
NOW = datetime(2026, 10, 17, 12, tzinfo=UTC)


def test_auth_metadata_and_device_defaults():
    assert AUTH_TABLES <= Base.metadata.tables.keys()
    for model in (
        AuthSession,
        BrowserAuthContext,
        LegacyRefreshExchange,
        RefreshCredential,
        TotpUsedStep,
    ):
        assert getattr(models, model.__name__) is model
    columns = UserDevice.__table__.c
    assert isinstance(columns.auth_epoch.type, BigInteger)
    assert not columns.auth_epoch.nullable
    assert str(columns.auth_epoch.server_default.arg) == "0"
    assert not columns.legacy_refresh_allowed.nullable
    assert str(columns.legacy_refresh_allowed.server_default.arg) == "false"
    assert {c.name for c in TotpUsedStep.__table__.primary_key} == {
        "user_id",
        "factor_id",
        "timestep",
    }
    assert "refresh_token" not in RefreshCredential.__table__.c
    assert "secret" not in RefreshCredential.__table__.c
    for name in AUTH_TABLES:
        for column in Base.metadata.tables[name].columns:
            if hasattr(column.type, "timezone"):
                assert column.type.timezone


def test_device_server_default_denies_legacy_exchange_without_orm_defaults():
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
            UserDevice.__table__.create(connection)
            user_id, device_id = uuid4(), uuid4()
            connection.execute(text("INSERT INTO users VALUES (:id)"), {"id": user_id.hex})
            connection.execute(
                text(
                    "INSERT INTO user_devices (id, user_id, client_device_id, label, last_seen_at) "
                    "VALUES (:id, :user, 'raw-device', 'Test', CURRENT_TIMESTAMP)"
                ),
                {"id": device_id.hex, "user": user_id.hex},
            )
            assert connection.scalar(select(UserDevice.legacy_refresh_allowed)) is False
            assert connection.scalar(select(UserDevice.auth_epoch)) == 0
    finally:
        engine.dispose()


async def test_sqlite_fixture_registers_all_auth_tables(db_session):
    connection = await db_session.connection()
    names = await connection.run_sync(lambda c: set(inspect(c).get_table_names()))
    assert AUTH_TABLES <= names


def auth_values(user_id, admin_id, device_id):
    """Literal valid rows; mutations below test individual database refusals."""
    context_id, session_id = uuid4(), uuid4()
    rows = {
        "context": dict(
            id=context_id,
            secret_hash="a" * 64,
            epoch=0,
            state="reserved",
            created_at=NOW,
            expires_at=NOW + timedelta(days=90),
        ),
        "session": dict(
            id=session_id,
            realm="user",
            user_id=user_id,
            device_id=device_id,
            device_epoch=0,
            token_version=0,
            issuer="https://example.test",
            audience="dossiermd:test:user",
            deployment_epoch=uuid4(),
            transport="native",
            created_at=NOW,
            last_refreshed_at=NOW,
            idle_expires_at=NOW + timedelta(days=30),
            absolute_expires_at=NOW + timedelta(days=90),
        ),
        "credential": dict(
            id=uuid4(), session_id=session_id, generation=0, secret_hash="b" * 64, issued_at=NOW
        ),
        "legacy": dict(
            id=uuid4(),
            secret_hash="c" * 64,
            realm="user",
            issuer="https://example.test",
            source_expires_at=NOW + timedelta(days=1),
            session_id=session_id,
            exchanged_at=NOW,
            device_id=device_id,
            device_epoch=0,
            token_version=0,
            transport="native",
            browser_context_id=context_id,
            browser_epoch=0,
            accepted_request_id_hashes=["d" * 64],
        ),
        "step": dict(user_id=user_id, factor_id="e" * 64, timestep=60_000_000, consumed_at=NOW),
        "admin_id": admin_id,
    }
    rows["other_session"] = {**rows["session"], "id": uuid4(), "device_epoch": 2}
    return rows


@pytest_asyncio.fixture
async def auth_rows(db_session):
    user = User(email="schema@example.test", password_hash="test-only-hash", display_name="Test")
    admin = AdminUser(
        email="operator@example.test", password_hash="test-only-hash", display_name="Test"
    )
    db_session.add_all([user, admin])
    await db_session.flush()
    device = UserDevice(user_id=user.id, client_device_id="schema-device", last_seen_at=NOW)
    db_session.add(device)
    await db_session.flush()
    values = auth_values(user.id, admin.id, device.id)
    for key, model in (
        ("context", BrowserAuthContext),
        ("session", AuthSession),
        ("other_session", AuthSession),
        ("credential", RefreshCredential),
        ("legacy", LegacyRefreshExchange),
        ("step", TotpUsedStep),
    ):
        await db_session.execute(insert(model).values(**values[key]))
    await db_session.commit()
    return values


INVALID_CASES = [
    "wrong_principal",
    "two_principals",
    "missing_principal",
    "missing_device",
    "missing_device_epoch",
    "admin_patient_device",
    "admin_missing_install",
    "patient_admin_install",
    "browser_missing_context",
    "browser_missing_epoch",
    "native_context",
    "native_epoch",
    "realm",
    "transport",
    "context_state",
    "context_epoch",
    "operation_epoch",
    "context_duplicate_digest",
    "device_epoch",
    "browser_epoch",
    "current_generation",
    "credential_generation",
    "duplicate_device_epoch",
    "duplicate_generation",
    "duplicate_digest",
    "cross_session_digest",
    "accepted_object",
    "accepted_null",
    "accepted_overflow",
    "legacy_duplicate_digest",
    "legacy_accepted_object",
    "legacy_accepted_null",
    "legacy_accepted_overflow",
    "legacy_realm",
    "legacy_transport",
    "totp_pk",
    "idle_after_absolute",
    "expiry_before_creation",
]


def invalid_row(case, rows):
    target = AuthSession
    row = {**rows["session"], "id": uuid4(), "device_epoch": 1}
    changes = {
        "wrong_principal": dict(user_id=None, admin_user_id=rows["admin_id"]),
        "two_principals": dict(admin_user_id=rows["admin_id"]),
        "missing_principal": dict(user_id=None),
        "missing_device": dict(device_id=None),
        "missing_device_epoch": dict(device_epoch=None),
        "admin_patient_device": dict(
            realm="admin", user_id=None, admin_user_id=rows["admin_id"], admin_install_hash="f" * 64
        ),
        "admin_missing_install": dict(
            realm="admin",
            user_id=None,
            admin_user_id=rows["admin_id"],
            device_id=None,
            device_epoch=None,
        ),
        "patient_admin_install": dict(admin_install_hash="f" * 64),
        "browser_missing_context": dict(transport="browser", browser_epoch=0),
        "browser_missing_epoch": dict(
            transport="browser", browser_context_id=rows["context"]["id"]
        ),
        "native_context": dict(browser_context_id=rows["context"]["id"]),
        "native_epoch": dict(browser_epoch=0),
        "realm": dict(realm="other"),
        "transport": dict(transport="other"),
        "device_epoch": dict(device_epoch=-1),
        "browser_epoch": dict(
            transport="browser", browser_epoch=-1, browser_context_id=rows["context"]["id"]
        ),
        "current_generation": dict(current_generation=-1),
        "duplicate_device_epoch": dict(device_epoch=0),
        "idle_after_absolute": dict(idle_expires_at=NOW + timedelta(days=91)),
        "expiry_before_creation": dict(
            absolute_expires_at=NOW - timedelta(seconds=1),
            idle_expires_at=NOW - timedelta(seconds=1),
        ),
    }
    if case in changes:
        row.update(changes[case])
    elif case.startswith("context_") or case == "operation_epoch":
        target = BrowserAuthContext
        row = {**rows["context"], "id": uuid4(), "secret_hash": "f" * 64}
        row.update(
            {
                "context_state": dict(state="other"),
                "context_epoch": dict(epoch=-1),
                "operation_epoch": dict(last_operation_result_epoch=-1),
                "context_duplicate_digest": dict(secret_hash=rows["context"]["secret_hash"]),
            }[case]
        )
    elif case == "totp_pk":
        target, row = TotpUsedStep, rows["step"]
    elif case.startswith("legacy_"):
        target = LegacyRefreshExchange
        row = {**rows["legacy"], "id": uuid4(), "secret_hash": "f" * 64}
        row.update(
            {
                "legacy_duplicate_digest": dict(secret_hash=rows["legacy"]["secret_hash"]),
                "legacy_accepted_object": dict(accepted_request_id_hashes={"hash": "d" * 64}),
                "legacy_accepted_null": dict(accepted_request_id_hashes=None),
                "legacy_accepted_overflow": dict(accepted_request_id_hashes=["d" * 64] * 33),
                "legacy_realm": dict(realm="other"),
                "legacy_transport": dict(transport="other"),
            }[case]
        )
    else:
        target = RefreshCredential
        row = {**rows["credential"], "id": uuid4(), "generation": 1, "secret_hash": "f" * 64}
        row.update(
            {
                "credential_generation": dict(generation=-1),
                "duplicate_generation": dict(generation=0),
                "duplicate_digest": dict(secret_hash="b" * 64),
                "cross_session_digest": dict(
                    session_id=rows["other_session"]["id"], generation=0, secret_hash="b" * 64
                ),
                "accepted_object": dict(accepted_request_id_hashes={"hash": "d" * 64}),
                "accepted_null": dict(accepted_request_id_hashes=None),
                "accepted_overflow": dict(accepted_request_id_hashes=["d" * 64] * 33),
            }[case]
        )
    return target, row


@pytest.mark.parametrize("case", INVALID_CASES)
async def test_auth_constraints_reject_invalid_authority(db_session, auth_rows, case):
    target, row = invalid_row(case, auth_rows)
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(insert(target).values(**row))


@pytest.mark.parametrize("parent", ["user", "admin", "device", "context"])
async def test_chain_cascades_preserve_legacy_tombstone(db_session, auth_rows, parent):
    await assert_chain_cascade(db_session, auth_rows, parent)


async def assert_chain_cascade(db_session, auth_rows, parent):
    rows = auth_rows
    sid = rows["session"]["id"]
    if parent == "admin":
        sid = uuid4()
        await db_session.execute(
            insert(AuthSession).values(
                **{
                    **rows["session"],
                    "id": sid,
                    "realm": "admin",
                    "user_id": None,
                    "admin_user_id": rows["admin_id"],
                    "device_id": None,
                    "device_epoch": None,
                    "admin_install_hash": "f" * 64,
                }
            )
        )
        await db_session.execute(
            insert(RefreshCredential).values(
                **{
                    **rows["credential"],
                    "id": uuid4(),
                    "session_id": sid,
                    "secret_hash": "f" * 64,
                }
            )
        )
        await db_session.execute(LegacyRefreshExchange.__table__.update().values(session_id=sid))
    elif parent == "context":
        await db_session.execute(
            AuthSession.__table__.update().values(
                transport="browser", browser_context_id=rows["context"]["id"], browser_epoch=0
            )
        )
    target, key = {
        "user": (User, rows["session"]["user_id"]),
        "admin": (AdminUser, rows["admin_id"]),
        "device": (UserDevice, rows["session"]["device_id"]),
        "context": (BrowserAuthContext, rows["context"]["id"]),
    }[parent]
    await db_session.execute(delete(target).where(target.id == key))
    await db_session.commit()
    assert await db_session.scalar(select(AuthSession.id).where(AuthSession.id == sid)) is None
    assert (
        await db_session.scalar(
            select(RefreshCredential.id).where(RefreshCredential.session_id == sid)
        )
        is None
    )
    tombstone = (await db_session.execute(select(LegacyRefreshExchange.__table__))).one()
    assert tombstone.secret_hash == "c" * 64
    assert tombstone.accepted_request_id_hashes == ["d" * 64]
    assert tombstone.session_id is None
    if parent in ("device", "user"):
        assert tombstone.device_id is None
    if parent == "context":
        assert tombstone.browser_context_id is None
    if parent == "user":
        assert await db_session.scalar(select(TotpUsedStep.user_id)) is None


async def test_accepted_arrays_default_and_allow_32(db_session, auth_rows):
    row = (await db_session.execute(select(RefreshCredential.__table__))).one()
    assert row.accepted_request_id_hashes == []
    for model in (RefreshCredential, LegacyRefreshExchange):
        await db_session.execute(
            model.__table__.update().values(
                accepted_request_id_hashes=[f"{n:064x}" for n in range(32)]
            )
        )
    await db_session.commit()
