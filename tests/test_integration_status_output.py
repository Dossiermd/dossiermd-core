"""Direct connector output has one public shape and never exposes credentials."""

import datetime
import uuid

import pytest

from app.api.integrations import _out
from app.models.integration import Integration


# Strava is switched off and always reads as stopped: pinned by tests/test_strava_off.py.
@pytest.mark.parametrize("provider", ["polar", "withings", "oura", "fitbit", "dexcom"])
def test_direct_connector_output_keeps_existing_semantics_without_polar_state(provider):
    completed = datetime.datetime(2026, 9, 10, 8, 30, tzinfo=datetime.UTC)
    row = Integration(
        id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        provider=provider,
        status="error",
        credentials_ciphertext=b"ciphertext",
        last_error="partial: spo2",
        last_synced_at=completed,
        reading_count=37,
    )
    payload = _out(row, "Jane").model_dump()
    assert payload == {
        "id": row.id,
        "provider": provider,
        "beta": True,
        "member_id": row.member_id,
        "member_name": "Jane",
        "status": "error",
        "region": None,
        "last_synced_at": completed,
        "last_error": "partial: spo2",
        "reading_count": 37,
        "unavailable": [],
    }
