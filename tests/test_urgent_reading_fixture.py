"""The urgent-reading triggers all clients prompt on, pinned to the server's rule."""

import datetime as dt
import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.models.measurement import MetricType
from app.services.measurement_policy import measurement_urgency
from app.services.measurement_units import convert_metric_value

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "urgent_reading_v1.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", FIXTURE["triggers"], ids=lambda c: c["id"])
def test_server_trigger(case: dict) -> None:
    urgency = measurement_urgency(
        MetricType(case["metric"]),
        case["value"],
        case["value2"],
        observation_id=uuid4(),
        observed_at=dt.datetime(2026, 12, 20, 8, tzinfo=dt.UTC),
    )
    assert (urgency.trigger if urgency else None) == case["trigger"]


def test_the_mg_dl_wording_matches_the_limit() -> None:
    """54 mg/dL, as an entry in that unit is stored, prompts; 55 does not."""
    for mg_dl, expected in ((54, "glucose_very_low"), (55, None)):
        urgency = measurement_urgency(
            MetricType.blood_glucose,
            convert_metric_value(MetricType.blood_glucose, mg_dl, "mg/dL", "mmol/L").value,
            None,
            observation_id=uuid4(),
            observed_at=dt.datetime(2026, 12, 20, 8, tzinfo=dt.UTC),
        )
        assert (urgency.trigger if urgency else None) == expected
