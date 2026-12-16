"""The contract cases' reducer INPUTS, as one literal fixture.

`measurement_summary_contract_v1.json` holds what the server reducer RETURNED for each case;
this module records what it was GIVEN (readings, series key, resolved policy, window, options),
so the offline viewer's port (`viewer/src/data/measurementSummary.ts`) reduces the very same
inputs and is compared with the very same outputs — never with expectations it produced itself.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

INPUTS = Path(__file__).parent / "fixtures" / "measurement_summary_reducer_inputs_v1.json"


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def capture_contract_inputs() -> dict[str, Any]:
    import tests.test_measurement_summary_policy as cases

    captured: list[dict[str, Any]] = []
    real = cases.reduce_measurement_summary

    def recording(readings, *, key, policy, window, generated_at, complete, **options):
        captured.append(
            {
                "key": {
                    "member_id": str(key.member_id),
                    "metric_type": key.metric_type.value,
                    "custom_metric": key.custom_metric,
                    "unit": key.unit,
                },
                "readings": [
                    {"id": str(r.id), "at": _iso(r.at), "value": r.value, "value2": r.value2}
                    for r in readings
                ],
                "policy": policy.model_dump(mode="json"),
                "window": {
                    "start": _iso(window.start),
                    "end_exclusive": _iso(window.end_exclusive),
                    "tz": window.tz,
                    "assumed_utc": window.assumed_utc,
                },
                "generated_at": _iso(generated_at),
                "complete": complete,
                "hist_bins": options.get("hist_bins", 12),
                "agp_slots": options.get("agp_slots", 0),
                "legacy_bands": options.get("legacy_bands") is not None,
            }
        )
        return real(
            readings,
            key=key,
            policy=policy,
            window=window,
            generated_at=generated_at,
            complete=complete,
            **options,
        )

    cases.reduce_measurement_summary = recording
    try:
        # contract_cases() builds its dict in key order: one reducer call per case, in order.
        names = list(cases.contract_cases())
    finally:
        cases.reduce_measurement_summary = real
    assert len(captured) == len(names)
    return {"fixture_version": 1, "cases": dict(zip(names, captured, strict=True))}


def write_fixture() -> None:
    INPUTS.write_text(json.dumps(capture_contract_inputs(), indent=1) + "\n")
