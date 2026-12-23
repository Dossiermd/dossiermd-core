"""Shared fixtures for tests about stored readings and the values derived from them."""

import datetime
import json
import uuid

from app import db
from app.models.measurement import Measurement, MetricType, ObservationSource
from app.security.principal import Principal
from app.services.measurement import decrypt_measurement
from tests.device_transport import open_family_cipher

ROLLUP_PRINCIPAL = Principal.worker("test-rollups")
AT = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


def derived_pair(cipher, row):
    """What a read derives from the one stored value; fails unless it converted."""
    reading = decrypt_measurement(cipher, row)
    assert (reading.canonical_status, reading.canonical_version) == ("ready", 1)
    return {"value": reading.canonical_value, "value2": reading.canonical_value2}


async def seed_readings(fid, mid, n):
    """``n`` rows stored without touching the rollup cache, one minute apart, 90.091 mg/dL."""
    ids = sorted(uuid.uuid4() for _ in range(n))
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, ROLLUP_PRINCIPAL, reason="reading fixture") as c:
            for i, rid in enumerate(ids):
                m = Measurement(
                    id=rid,
                    family_id=fid,
                    member_id=mid,
                    metric_type=MetricType.blood_glucose,
                    unit="mg/dL",
                    measured_at=AT + datetime.timedelta(minutes=i),
                    source=ObservationSource.manual,
                    value_ciphertext=b"",
                )
                m.value_ciphertext = c.encrypt_str(
                    json.dumps({"value": 90.091, "value2": None}),
                    context=m.aad_context("value_ciphertext"),
                )
                s.add(m)
        await s.commit()
    return ids
