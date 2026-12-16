"""Wire and HTTP contract; twins decode these same server-owned policy outputs."""

import datetime as dt
import json
from pathlib import Path

import pytest

from app.main import app
from app.schemas.measurement_summary import RangeStatesOut, SeriesSummaryOut, TargetPromptOut
from app.services.measurement_summary import summary_for_egress
from tests.test_measurement_summary import _auth, _seed
from tests.test_measurement_summary import rclient as rclient
from tests.test_measurement_summary_loader import BOUNDS, _ctx, summary

FIXTURES = Path(__file__).parent / "fixtures"
WIRE = json.loads((FIXTURES / "measurement_summary_contract_v1.json").read_text())
VECTORS = json.loads((FIXTURES / "measurement_summary_policy_v1.json").read_text())


def test_missing_range_states_are_unknown_not_open_bounds():
    # ↔ native MeasurementCanonicalContractTest(s): missing state must fail closed.
    assert set(RangeStatesOut.model_validate({}).model_dump().values()) == {"unavailable"}
    assert RangeStatesOut.model_validate({"low": "absent"}).low == "absent"


@pytest.mark.parametrize("source", ["condition", "general", "personal"])
def test_egress_projection_does_not_mutate_owner_policy(source):
    owner = SeriesSummaryOut.model_validate(WIRE["condition_summaries"]["condition"])
    owner.resolved_range.sources.high = source
    owner.resolved_range.label = {
        "condition": "Condition-based target",
        "general": "General reference",
        "personal": "Personal target",
    }[source]
    owner.prompts = [TargetPromptOut()]
    before = owner.model_dump()
    shared = summary_for_egress(owner)
    assert shared.prompts == []
    # The suggestion is the owner's affordance: it never leaves with a shared summary.
    assert owner.suggested_range is not None and shared.suggested_range is None
    assert shared.resolved_range.label == "Shared target"
    assert shared.resolved_range.sources.high == "shared"
    assert owner.model_dump() == before
    assert owner.prompts[0].action == "edit_metric_range"
    assert summary_for_egress(shared) == shared


def test_all_condition_vectors_have_resolved_wire_outputs():
    # Deduplicate identical outputs, never implement a condition matcher in a client.
    assert set(WIRE.get("condition_summaries", {})) == {"general", "condition"}
    assert set(WIRE.get("accepted_condition_summaries", {})) == {"general", "condition"}
    for vector in VECTORS["condition_context"]["cases"]:
        source = vector["range_source"]
        # Nothing accepted: the vector's band is only a SUGGESTION and judges nothing.
        out = SeriesSummaryOut.model_validate(WIRE["condition_summaries"][source])
        assert out.policy_version == out.canonical_version == 1 and out.complete
        assert out.resolved_range.label == "No reference"
        assert [out.resolved_range.low, out.resolved_range.high] == [None, None]
        assert [out.suggested_range.low, out.suggested_range.high] == vector["glucose_range"]
        assert out.suggested_range.sources.high == source
        assert out.counts is None and out.percentages is None
        assert not [v for v in out.verdicts if v.basis in ("latest_reading", "window_mean")]
        # Accepted (stored as the person's own range): the numbers the vector always pinned.
        out = SeriesSummaryOut.model_validate(WIRE["accepted_condition_summaries"][source])
        assert out.policy_version == out.canonical_version == 1 and out.complete
        assert [out.resolved_range.low, out.resolved_range.high] == vector["glucose_range"]
        assert out.resolved_range.sources.high == "personal"
        assert out.counts.within == vector["within_count"]
        assert out.counts.denominator == 5
        assert out.percentages.within == vector["within_percent"]
        assert out.percentages.denominator == 3600
        assert out.percentages.denominator_unit == "seconds"
        assert [v.code for v in out.verdicts if v.basis == "latest_reading"] == [
            vector["range_verdict"]
        ]


def test_suggestion_cases_never_judge_and_one_sided_cases_never_say_within():
    cases = {n: SeriesSummaryOut.model_validate(c) for n, c in WIRE["cases"].items()}
    for name in (
        "glucose_suggested_only",
        "glucose_condition_suggested_only",
        "bp_suggested_only",
    ):
        out = cases[name]
        assert out.resolved_range.label == "No reference"
        assert out.suggested_range is not None
        assert out.counts is None and out.percentages is None and out.bands == []
        if name != "bp_suggested_only":  # BP staging is a fixed-limit exemption
            assert not [v for v in out.verdicts if v.basis in ("latest_reading", "window_mean")]
    assert cases["glucose_suggested_only"].suggested_range.label == "General reference"
    condition = cases["glucose_condition_suggested_only"].suggested_range
    assert condition.label == "Condition-based target"
    assert (condition.low, condition.high) == (3.9, 10)
    one_sided = cases["glucose_high_only"]
    assert (one_sided.resolved_range.low, one_sided.resolved_range.high) == (None, 10)
    assert one_sided.counts is None and one_sided.percentages is None and one_sided.bands == []
    assert not any(v.code == "normal_range" for v in one_sided.verdicts)
    # The suggestion fills only what the person has not set (the low edge).
    assert (one_sided.suggested_range.low, one_sided.suggested_range.high) == (3.9, None)


def test_summary_schema_and_additive_carriers_preserve_contract():
    schemas = app.openapi()["components"]["schemas"]
    assert {"metric_type", "n"} <= set(schemas["SeriesSummaryOut"]["required"])
    for raw in WIRE["cases"].values():
        out = SeriesSummaryOut.model_validate(raw)
        assert out.n_total == out.n + out.excluded_unconvertible
        assert out.complete and out.policy_version == out.canonical_version == 1
        assert out.window_start != out.start and out.window_end_exclusive != out.end
    assert schemas["SeriesSummaryOut"]["properties"]["complete"]["default"] is False
    assert "measurement_summaries" in schemas["ReportOut"]["properties"]
    assert "measurement_summary" in schemas["TileResult"]["properties"]
    assert "missing_pair" in schemas["TileResult"]["properties"]["reason"]["anyOf"][0]["enum"]
    for path in (
        "/families/{family_id}/measurements/summary",
        "/families/{family_id}/members/{member_id}/report",
        "/shared/report/{token}",
    ):
        for response in app.openapi()["paths"][path]["get"]["responses"].values():
            assert response["description"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "values,counts", [([54, 70, 180, 250], None), ([54, 70, 100, 180, 250], [0, 1, 3, 1, 0])]
)
async def test_literal_consensus_http_respects_sufficiency(rclient, values, counts):
    token, fid, member = await _ctx(rclient, "consensus-contract@example.com")
    await _seed(
        rclient,
        token,
        fid,
        member,
        [
            (dt.datetime(2026, 10, 16, 8, tzinfo=dt.UTC) + dt.timedelta(minutes=15 * i), v)
            for i, v in enumerate(values)
        ],
        unit="mg/dL",
    )
    response = await summary(
        rclient, token, fid, member, bands="54,70,180,250", threshold_unit="mg/dL"
    )
    assert response.status_code == 200, response.text
    out = response.json()[0]
    assert out["complete"] and out["n"] == len(values)
    if counts is None:
        assert out["bands"] == [] and out["consensus_distributions"] == {}
        assert out["percentages"] is None
    else:
        assert [b["count"] for b in out["bands"]] == counts
        distribution = out["consensus_distributions"]["mg/dL"]
        assert [b["count"] for b in distribution["bands"]] == counts
        assert distribution["percentages"] is not None
        assert distribution["bands"][1]["lo"] == 54
        assert distribution["bands"][1]["lo_inclusive"] is True
    # Existing requests without bands still return an array.
    old = await summary(rclient, token, fid, member)
    assert old.status_code == 200 and isinstance(old.json(), list)


@pytest.mark.asyncio
async def test_typed_contract_refusals_leave_session_usable(rclient):
    token, fid, member = await _ctx(rclient, "refusal-contract@example.com")
    for params, code in [
        ({"bands": "54,70,180,250"}, "measurement_threshold_unit_invalid"),
        ({"start": "2026-10-03T00:00:00"}, "measurement_window_invalid"),
        ({"tz": "invalid/zone"}, "measurement_window_invalid"),
    ]:
        response = await summary(rclient, token, fid, member, **params)
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == code
        assert (await rclient.get("/me", headers=_auth(token))).status_code == 200


def test_consensus_round_trip_owns_exact_edge_without_rounding_neighbours():
    import math
    from uuid import UUID

    from app.models.measurement import MetricType
    from app.services.measurement_policy import PolicyContext, resolve_measurement_policy
    from app.services.measurement_summary import (
        SummaryReading,
        SummarySeriesKey,
        reduce_measurement_summary,
    )
    from app.services.measurement_units import convert_metric_value
    from app.services.measurement_window import parse_measurement_window

    metric = MetricType.blood_glucose
    edge = convert_metric_value(metric, 250, "mg/dL", "mmol/L").value
    for value, expected in [
        (math.nextafter(edge, -math.inf), 3),
        (edge, 3),
        (math.nextafter(edge, math.inf), 4),
    ]:
        out = reduce_measurement_summary(
            [
                SummaryReading(
                    UUID(int=i + 1),
                    dt.datetime(2026, 10, 16, 8, tzinfo=dt.UTC) + dt.timedelta(minutes=15 * i),
                    value,
                    None,
                )
                for i in range(5)
            ],
            key=SummarySeriesKey(UUID(int=100), metric, None, "mmol/L"),
            policy=resolve_measurement_policy(
                metric, "mmol/L", None, PolicyContext(), custom_metric=None
            ),
            window=parse_measurement_window(**BOUNDS),
            generated_at=dt.datetime(2026, 10, 17, tzinfo=dt.UTC),
            complete=True,
        )
        bands = out.consensus_distributions["mg/dL"].bands
        assert [b.count for b in bands] == [5 if i == expected else 0 for i in range(5)]
        assert [b.seconds for b in bands] == [3600 if i == expected else 0 for i in range(5)]


def test_four_exact_native_consensus_edges_have_literal_inclusivity():
    from app.services.measurement_policy import glucose_consensus_bands
    from app.services.measurement_summary import integrate_bands

    at = dt.datetime(2026, 10, 16, 8, tzinfo=dt.UTC)
    bands = integrate_bands(
        [(at + dt.timedelta(minutes=15 * i), v) for i, v in enumerate([54, 70, 180, 250])],
        glucose_consensus_bands("mg/dL"),
    )
    assert [b.count for b in bands] == [0, 1, 2, 1, 0]
