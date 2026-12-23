"""The custom platform rules, through the real hooks and a real tick, each with its near miss."""

import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import select, update

from app import db
from app.config import get_settings
from app.models.family_key import FamilyKey
from app.models.secops import SecopsAlert, SecopsEvent
from app.security.envelope import FamilyCipher, generate_dek
from app.services.secops import detectors, pseudonym, state
from app.services.secops.detectors import TickContext, Window
from app.services.secops.engine import run_tick
from app.services.secops.rules import RULE_BY_ID
from app.services.secops.sensors import SensorReading
from app.services.secops.signals import SignalKind
from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family
from tests.device_transport import open_family_cipher
from tests.secops_helpers import alerts, flusher_alive, tick_now

pytestmark = pytest.mark.usefixtures("secops_on")

KEY_INTEGRITY = "platform.key_integrity"
SENSOR_BLIND = "platform.sensor_blind"
CONTEXT = b"record:1"
NOW = datetime(2026, 11, 6, 12, 0, 0, tzinfo=UTC)


async def _fired(rule_id: str) -> list[SecopsAlert]:
    result = await tick_now()
    assert result.ran and result.failed_rules == ()
    async with db.SessionLocal() as session:
        return await alerts(session, rule_id)


async def _ticked(rule_id: str, now: datetime) -> list[SecopsAlert]:
    result = await run_tick(now=now)
    assert result.ran and result.failed_rules == ()
    async with db.SessionLocal() as session:
        return await alerts(session, rule_id)


def _failed_decrypt(
    *, family_id: str | None = None, expected: bool = False, times: int = 1
) -> None:
    cipher = FamilyCipher(family_id=family_id or str(uuid4()), _dek=bytearray(generate_dek()))
    blob = cipher.encrypt(b"value", context=CONTEXT)
    flipped = blob[:-1] + bytes([blob[-1] ^ 1])
    for _ in range(times):
        with pytest.raises(InvalidTag):
            cipher.decrypt(flipped, context=CONTEXT, expected=expected)


def _event(kind: SignalKind, at: datetime, *, count: int = 1, family: str | None = None):
    return SecopsEvent(
        bucket=at.replace(second=0, microsecond=0),
        dedupe_key=secrets.token_bytes(32),
        kind=kind.value,
        category="platform",
        attrs={},
        count=count,
        first_seen_at=at.replace(microsecond=0),
        last_seen_at=at,
        target_hash=pseudonym.target_hash(family) if family is not None else None,
        key_id=pseudonym.key_id(),
    )


async def _add(*rows: SecopsEvent) -> None:
    async with db.SessionLocal() as session:
        session.add_all(rows)
        await session.commit()


async def _familyless_row(count: int) -> None:
    """A row whose family the collector dropped, as it does on a `/shared/*` route."""
    await _add(_event(SignalKind.CIPHER_AUTH_FAILED, datetime.now(UTC), count=count))


# --- platform.key_integrity ----------------------------------------------------------------


async def test_key_integrity_fires(client):
    _failed_decrypt()

    [alert] = await _fired(KEY_INTEGRITY)

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.severity == "high"
    assert alert.evidence["observed"] == 1


async def test_key_integrity_is_critical_at_three_rows(client):
    family = str(uuid4())
    now = datetime.now(UTC)
    await _add(
        *(
            _event(SignalKind.CIPHER_AUTH_FAILED, now - timedelta(minutes=minutes), family=family)
            for minutes in range(3)
        )
    )

    [alert] = await _fired(KEY_INTEGRITY)

    assert alert.severity == "critical"
    assert alert.evidence["observed"] == 3


async def test_three_reads_of_one_bad_value_stay_high(client):
    """They coalesce into one row, and one stored value is not three."""
    _failed_decrypt(times=3)

    [alert] = await _fired(KEY_INTEGRITY)

    assert alert.severity == "high"
    assert alert.evidence["observed"] == 3


async def test_key_integrity_is_critical_at_two_families(client):
    _failed_decrypt()
    _failed_decrypt()

    [alert] = await _fired(KEY_INTEGRITY)

    assert alert.severity == "critical"
    assert alert.evidence["observed"] == 2


async def test_key_integrity_stays_high_on_two_rows_of_one_family(client):
    _failed_decrypt(times=2)

    [alert] = await _fired(KEY_INTEGRITY)

    assert alert.severity == "high"


async def test_key_integrity_fires_on_a_tampered_key_wrap(client):
    async with db.SessionLocal() as session:
        seed = await seed_crypto_family(session)
        await session.commit()
    async with db.SessionLocal() as session:
        wrapped = await session.scalar(
            select(FamilyKey.wrapped_dek).where(FamilyKey.family_id == seed.family_id)
        )
        await session.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == seed.family_id)
            .values(wrapped_dek=wrapped[:-1] + bytes([wrapped[-1] ^ 1]))
        )
        await session.commit()
    async with db.SessionLocal() as session:
        with pytest.raises(InvalidTag):
            async with open_family_cipher(session, seed.family_id, PRINCIPAL, reason="test"):
                pass

    [alert] = await _fired(KEY_INTEGRITY)

    assert alert.severity == "high"


async def test_key_integrity_near_miss(client):
    _failed_decrypt(expected=True)
    assert await _fired(KEY_INTEGRITY) == []


async def test_key_integrity_counts_rows_that_lost_their_family(client):
    await _familyless_row(2)

    [alert] = await _fired(KEY_INTEGRITY)

    assert alert.evidence["observed"] == 2
    assert alert.severity == "high"


async def test_a_row_with_no_family_is_not_a_second_family(client):
    _failed_decrypt()
    await _familyless_row(1)

    [alert] = await _fired(KEY_INTEGRITY)

    assert alert.severity == "high"


async def test_key_integrity_rows_that_lost_their_family_still_reach_three(client):
    for _ in range(3):
        await _familyless_row(1)

    [alert] = await _fired(KEY_INTEGRITY)

    assert alert.severity == "critical"


async def test_one_familyless_row_of_three_reads_stays_high(client):
    await _familyless_row(3)

    [alert] = await _fired(KEY_INTEGRITY)

    assert (alert.severity, alert.evidence["observed"]) == ("high", 3)


async def test_a_rise_to_critical_lands_on_the_open_alert(client):
    _failed_decrypt()
    [alert] = await _fired(KEY_INTEGRITY)
    assert alert.severity == "high"

    _failed_decrypt()
    [risen] = await _fired(KEY_INTEGRITY)

    assert (risen.id, risen.severity) == (alert.id, "critical")


# --- platform.sensor_blind -----------------------------------------------------------------


async def _keepalive(now: datetime) -> None:
    async with db.SessionLocal() as session:
        await flusher_alive(session, now)
        await session.commit()


async def _identity_blind(now: datetime) -> None:
    """What the API's flusher lands after a request arrived without a verified address."""
    await _add(_event(SignalKind.SENSOR_IDENTITY_BLIND, now))


async def _verified(now: datetime) -> None:
    """A sign-in the API recorded with a verified address, the only proof identity is live."""
    row = _event(SignalKind.LOGIN_SUCCESS, now)
    row.category = "account"
    row.network_hash = secrets.token_bytes(32)
    await _add(row)


async def _api_keepalive(monkeypatch, at: datetime) -> None:
    """One pass of the API's real flusher loop at `at`."""
    from app.services.secops import collector, flusher

    passes = {"left": 1}

    async def one_pass(_seconds):
        if passes["left"] == 0:
            raise asyncio.CancelledError
        passes["left"] -= 1

    async def no_chores(_role):
        return None

    with monkeypatch.context() as during:
        during.setattr(collector, "_now", lambda: at)
        during.setattr(flusher.asyncio, "sleep", one_pass)
        during.setattr(flusher, "_periodic", no_chores)
        with pytest.raises(asyncio.CancelledError):
            await flusher.run_loop("api", lambda: None)


async def _detect(previous: dict[str, str], current: dict[str, str]):
    return await detectors.CUSTOM[SENSOR_BLIND](
        None,
        RULE_BY_ID[SENSOR_BLIND],
        Window(start=NOW - timedelta(seconds=300), end=NOW),
        TickContext(
            db=None,
            sensors={key: SensorReading(state, NOW) for key, state in current.items()},
            previous_sensors={key: SensorReading(state, NOW) for key, state in previous.items()},
            now=NOW,
        ),
    )


async def test_sensor_blind_fires(client):
    await _verified(NOW - timedelta(seconds=10))
    await run_tick(now=NOW)
    await run_tick(now=NOW + timedelta(seconds=60))
    await _identity_blind(NOW + timedelta(seconds=110))

    [alert] = await _ticked(SENSOR_BLIND, NOW + timedelta(seconds=120))

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.severity == "high"
    assert alert.evidence["observed"] == 1


async def test_a_sensor_move_survives_a_failed_run_of_the_rule(client, monkeypatch):
    await _verified(NOW - timedelta(seconds=10))
    await run_tick(now=NOW)
    await run_tick(now=NOW + timedelta(seconds=60))
    await _identity_blind(NOW + timedelta(seconds=110))

    async def refused(*_args):
        raise OSError

    with monkeypatch.context() as during:
        during.setitem(detectors.CUSTOM, SENSOR_BLIND, refused)
        failed = await run_tick(now=NOW + timedelta(seconds=120))
    assert failed.failed_rules == (SENSOR_BLIND,)

    assert len(await _ticked(SENSOR_BLIND, NOW + timedelta(seconds=180))) == 1


async def test_a_failed_first_tick_leaves_the_next_tick_its_own_readings(client, monkeypatch):
    async def refused(*_args):
        raise OSError

    await _verified(NOW - timedelta(seconds=10))
    with monkeypatch.context() as during:
        during.setitem(detectors.CUSTOM, SENSOR_BLIND, refused)
        await run_tick(now=NOW)
    await run_tick(now=NOW + timedelta(seconds=60))
    await _identity_blind(NOW + timedelta(seconds=110))

    assert len(await _ticked(SENSOR_BLIND, NOW + timedelta(seconds=120))) == 1


async def test_lost_client_identity_fires_behind_the_workers_own_mode(client, monkeypatch):
    """Both deployments pin the worker to `unverified_proxy`, so only the API's rows count."""
    monkeypatch.setattr(get_settings(), "client_ip_mode", "unverified_proxy")
    await _verified(NOW - timedelta(seconds=10))
    await run_tick(now=NOW)
    assert await _ticked(SENSOR_BLIND, NOW + timedelta(seconds=60)) == []
    await _identity_blind(NOW + timedelta(seconds=110))

    [alert] = await _ticked(SENSOR_BLIND, NOW + timedelta(seconds=120))

    assert alert.evidence["observed"] == 1


async def test_a_recovered_rule_drops_the_kept_readings(client, monkeypatch):
    await run_tick(now=NOW)

    async def refused(*_args):
        raise OSError

    with monkeypatch.context() as during:
        during.setitem(detectors.CUSTOM, SENSOR_BLIND, refused)
        await run_tick(now=NOW + timedelta(seconds=60))
    async with db.SessionLocal() as session:
        assert "sensor_blind_base" in await state.read_tick(session)

    await run_tick(now=NOW + timedelta(seconds=120))

    async with db.SessionLocal() as session:
        assert "sensor_blind_base" not in await state.read_tick(session)


async def test_sensor_blind_fires_when_a_flusher_stops_landing(client):
    await _keepalive(NOW)
    await run_tick(now=NOW)
    await run_tick(now=NOW + timedelta(seconds=200))

    [alert] = await _ticked(SENSOR_BLIND, NOW + timedelta(seconds=400))

    # `collector` and `http`, each from live to degraded.
    assert alert.evidence["observed"] == 2


async def test_sensor_blind_fires_when_the_tick_went_quiet(client):
    await run_tick(now=NOW)
    await run_tick(now=NOW + timedelta(seconds=60))

    [alert] = await _ticked(SENSOR_BLIND, NOW + timedelta(minutes=30))

    assert alert.evidence["observed"] >= 1
    assert alert.first_seen_at.replace(tzinfo=UTC) == NOW + timedelta(minutes=30)


@pytest.mark.parametrize("state", ["blind", "degraded", "stale", "unsupported"])
async def test_sensor_blind_fires_from_live(state):
    [fire] = await _detect({"kms": "live"}, {"kms": state})

    assert (fire.rule_id, fire.entity_type, fire.entity_key) == (
        SENSOR_BLIND,
        "instance",
        "instance",
    )
    assert (fire.observed, fire.evidence_until) == (1, NOW)


async def test_sensor_blind_folds_every_sensor_into_one_fire(client):
    [fire] = await _detect(
        {"kms": "live", "mail": "live", "http": "live"},
        {"kms": "blind", "mail": "degraded", "http": "live"},
    )
    assert fire.observed == 2


async def test_sensor_blind_near_miss(client):
    await run_tick(now=NOW)
    await run_tick(now=NOW + timedelta(seconds=60))
    assert await _ticked(SENSOR_BLIND, NOW + timedelta(seconds=120)) == []


@pytest.mark.parametrize(
    "before, after",
    [
        ("off", "live"),
        ("live", "off"),
        ("live", "live"),
        ("stale", "blind"),
        ("degraded", "blind"),
        ("off", "blind"),
        ("unsupported", "stale"),
    ],
)
async def test_sensor_blind_needs_a_move_from_live(before, after):
    assert await _detect({"kms": before}, {"kms": after}) == []


async def test_the_first_tick_is_not_a_sensor_going_blind(client):
    assert await _ticked(SENSOR_BLIND, NOW) == []


async def test_a_sensor_with_no_earlier_reading_stays_quiet():
    assert await _detect({}, {"kms": "blind"}) == []


async def test_the_second_tick_after_a_gap_stays_quiet(client):
    await run_tick(now=NOW)
    await run_tick(now=NOW + timedelta(seconds=60))
    [alert] = await _ticked(SENSOR_BLIND, NOW + timedelta(minutes=30))

    [again] = await _ticked(SENSOR_BLIND, NOW + timedelta(minutes=31))

    assert (again.id, again.occurrences) == (alert.id, 1)


async def test_an_api_unverified_by_design_raises_no_sensor_alert(client, monkeypatch):
    """Quiet spells between unverified sign-ins must not read as identity being lost."""
    monkeypatch.setattr(get_settings(), "client_ip_mode", "unverified_proxy")
    for minute in range(15):
        await _api_keepalive(monkeypatch, NOW + timedelta(minutes=minute, seconds=-10))
        if minute in (7, 14):
            await _identity_blind(NOW + timedelta(minutes=minute, seconds=-10))
        assert await _ticked(SENSOR_BLIND, NOW + timedelta(minutes=minute)) == []

    async with db.SessionLocal() as session:
        stored = await state.read_tick(session)
    assert stored["sensors"]["client_identity"]["state"] == "blind"


async def test_a_verified_api_stays_live_through_a_quiet_spell_and_fires_once_on_loss(client):
    await _verified(NOW - timedelta(seconds=10))
    for minute in range(11):
        assert await _ticked(SENSOR_BLIND, NOW + timedelta(minutes=minute)) == []
    async with db.SessionLocal() as session:
        stored = await state.read_tick(session)
    assert stored["sensors"]["client_identity"]["state"] == "live"
    await _identity_blind(NOW + timedelta(minutes=10, seconds=50))

    [alert] = await _ticked(SENSOR_BLIND, NOW + timedelta(minutes=11))

    assert alert.evidence["observed"] == 1
