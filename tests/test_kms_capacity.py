"""The KMS load driver's report is closed and needs real observations.

These test the DRIVER (scripts/kms_load.py), not the service's capacity: real multi-family
socket overlap on the candidate images is the owner's capacity gate.
"""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "kms_load", Path(__file__).resolve().parents[1] / "scripts" / "kms_load.py"
)
kms_load = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(kms_load)


def _class(admitted: int, offered: int | None = None) -> dict:
    return {
        "offered": admitted if offered is None else offered,
        "admitted": admitted,
        "refused": 0,
        "timeouts": 0,
        "errors": 0,
        "p50_s": 0.01,
        "p95_s": 0.02,
        "max_s": 0.03,
    }


GOOD = {
    "version": 1,
    "scenario": "service",
    "max_in_flight": 64,
    "stages": [
        {
            "offered_rate_per_s": 100,
            "duration_s": 15,
            "achieved_rate_per_s": 99.9,
            "in_flight_peak": 18,
            "classes": {"family_a": _class(600), "family_b": _class(29), "probe": _class(15)},
        }
    ],
}


def test_a_complete_report_validates():
    assert kms_load.validate_report(copy.deepcopy(GOOD)) == GOOD


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.update(version=2),
        lambda r: r.update(extra=1),
        lambda r: r.update(stages=[]),
        lambda r: r["stages"][0]["classes"].pop("probe"),
        lambda r: r["stages"][0]["classes"]["family_b"].update(admitted=0),
        lambda r: r["stages"][0]["classes"]["family_a"].update(admitted=0),
        lambda r: r["stages"][0]["classes"]["probe"].update(offered=0),
        lambda r: r["stages"][0].update(in_flight_peak=65),
    ],
)
def test_an_incomplete_or_unbounded_report_is_rejected(mutate):
    report = copy.deepcopy(GOOD)
    mutate(report)
    with pytest.raises(ValueError):
        kms_load.validate_report(report)


def test_the_driver_takes_credentials_from_the_environment_only():
    source = (Path(__file__).resolve().parents[1] / "scripts" / "kms_load.py").read_text()
    assert 'os.environ["KMS_LOAD_SERVICE_TOKEN"]' in source
    assert "--token" not in source
