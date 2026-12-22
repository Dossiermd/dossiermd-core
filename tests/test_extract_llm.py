"""Unit tests for the LLM second reader's MERGE (pure — no network, no DB).

The merge is the safety-critical half: the deterministic regexes are the floor and the second
reader is only ever allowed to ADD to them or annotate them. A regression here would let a
model quietly delete or demote a reading the regexes found, which is exactly the failure mode
the second-reader design exists to avoid.
"""

from __future__ import annotations

import pytest

from app.services.extract import Candidate, LabCandidate
from app.services.extract_llm import (
    LLM_ONLY_CONFIDENCE,
    _coerce_labs,
    _coerce_measurements,
    merge_labs,
    merge_measurements,
)


def _m(metric: str, value: float, unit: str = "mmol/L", **kw) -> Candidate:
    return Candidate(
        metric_type=metric, value=value, value2=None, unit=unit, label=f"{value}", **kw
    )


def _l(analyte: str, value: float, unit: str = "nmol/L", **kw) -> LabCandidate:
    return LabCandidate(
        analyte=analyte, analyte_label=analyte.title(), value=value, unit=unit, **kw
    )


# --- the invariant that matters most ---------------------------------------------------------


def test_merge_never_drops_a_regex_candidate():
    """Whatever the second reader says — nothing, garbage, or a contradiction — every reading
    the regexes found must survive the merge. This is the whole safety argument."""
    regex = [_m("blood_glucose", 5.6), _m("heart_rate", 72, "bpm")]

    for llm in (
        [],  # said nothing
        [_m("weight", 82, "kg")],  # found something unrelated
        [_m("blood_glucose", 56.0)],  # contradicted a reading
    ):
        merged = merge_measurements(regex, llm)
        for original in regex:
            assert any(
                c.metric_type == original.metric_type and c.value == original.value for c in merged
            ), f"regex candidate {original.metric_type} lost when llm={llm}"


def test_merge_of_empty_llm_is_identity_on_values():
    """The no-AI-configured path (the default) must behave exactly like today."""
    regex = [_m("blood_glucose", 5.6), _m("heart_rate", 72, "bpm")]
    merged = merge_measurements(regex, [])
    assert [(c.metric_type, c.value) for c in merged] == [
        ("blood_glucose", 5.6),
        ("heart_rate", 72),
    ]
    assert all(c.source == "regex" and c.confidence == 1.0 and c.conflict is None for c in merged)


# --- provenance ------------------------------------------------------------------------------


def test_agreement_is_marked_both_and_not_duplicated():
    merged = merge_measurements([_m("blood_glucose", 5.6)], [_m("blood_glucose", 5.6)])
    assert len(merged) == 1
    assert merged[0].source == "both"
    assert merged[0].confidence == 1.0
    assert merged[0].conflict is None


def test_llm_only_candidate_is_added_with_low_confidence():
    merged = merge_measurements([_m("blood_glucose", 5.6)], [_m("weight", 82, "kg")])
    extra = [c for c in merged if c.metric_type == "weight"]
    assert len(extra) == 1
    assert extra[0].source == "llm"
    assert extra[0].confidence == LLM_ONLY_CONFIDENCE, "LLM-only rows must not be pre-ticked"


def test_disagreement_annotates_one_row_rather_than_emitting_two():
    """A same-metric/different-value pair is one reading to adjudicate, not two to choose
    between — showing both as separate candidates would invite importing the wrong one."""
    merged = merge_measurements([_m("blood_glucose", 5.6)], [_m("blood_glucose", 56.0)])
    assert len(merged) == 1
    row = merged[0]
    assert row.value == 5.6, "the regex value stays authoritative"
    assert row.source == "regex"
    assert row.conflict and "56" in row.conflict


def test_labs_merge_mirrors_measurements():
    merged = merge_labs(
        [_l("vitamin_d", 72.0), _l("hemoglobin", 14.2, "g/dL")],
        [_l("vitamin_d", 72.0), _l("ferritin", 30.0, "ug/L")],
    )
    by = {c.analyte: c for c in merged}
    assert by["vitamin_d"].source == "both"
    assert by["hemoglobin"].source == "regex"
    assert by["ferritin"].source == "llm"
    assert by["ferritin"].confidence == LLM_ONLY_CONFIDENCE


def test_second_reader_only_annotates_a_lab_range_or_flag():
    """What only the second reader saw never becomes the row's range or flag, but it does stop
    the review filling in a suggested range against the report."""
    seen = _l("alt", 52.0, "U/L", ref_high=41.0, report_flag="high")
    (row,) = merge_labs([_l("alt", 52.0, "U/L")], [seen])
    assert (row.ref_high, row.report_flag, row.range_unread) == (None, None, True)
    assert row.conflict == "second reader read range high 41 and marker high"

    (row,) = merge_labs([seen], [_l("alt", 52.0, "U/L")])
    assert (row.ref_high, row.report_flag, row.range_unread) == (41, "high", False)
    assert row.conflict is None

    (row,) = merge_labs([seen], [_l("alt", 52.0, "U/L", report_flag="abnormal")])
    assert (row.range_unread, row.conflict) == (False, None)

    (row,) = merge_labs([seen], [_l("alt", 52.0, "U/L", ref_high=40.0, report_flag="low")])
    assert (row.ref_high, row.report_flag, row.range_unread) == (41, "high", True)
    assert row.conflict == "second reader read range high 40 and marker low"


def test_a_range_only_the_second_reader_saw_survives_a_disagreement_or_an_odd_bound():
    regex = _l("alt", 52.0, "U/L")
    (row,) = merge_labs([regex], [_l("alt", 62.0, "U/L", ref_high=41.0)])
    assert (row.value, row.ref_high, row.range_unread) == (52, None, True)
    assert row.conflict == "second reader read 62 U/L"

    normal = _l("alt", 30.0, "U/L", ref_low=10, ref_high=40)
    (row,) = merge_labs([normal], [_l("alt", 30.0, "U/L", report_flag="high")])
    assert (row.ref_low, row.ref_high, row.range_unread) == (None, None, True)

    # The other value's marker says nothing about this one.
    (row,) = merge_labs([normal], [_l("alt", 62.0, "U/L", report_flag="high")])
    assert (row.ref_low, row.ref_high, row.range_unread) == (10, 40, False)

    twice = [_l("alt", 52.0, "U/L", report_flag="high"), _l("alt", 52.0, "U/L")]
    (row,) = merge_labs([regex], twice)
    assert (row.range_unread, row.conflict) == (True, "second reader read marker high")

    (row,) = merge_labs([regex], _coerce_labs([{"name": "ALT", "value": 52, "ref_high": "< 41"}]))
    assert (row.ref_high, row.range_unread) == (None, True)


# --- the model is not trusted -----------------------------------------------------------------


def test_model_cannot_invent_a_metric_type():
    """Anything outside our own MetricType enum is dropped, not passed through — the model
    proposes, the server's vocabulary decides."""
    got = _coerce_measurements(
        [
            {"metric_type": "blood_glucose", "value": 5.6, "unit": "mmol/L"},
            {"metric_type": "vibes", "value": 11, "unit": "chakras"},
            {"metric_type": "MOOD_LEVEL_9000", "value": 3},
        ]
    )
    assert [c.metric_type for c in got] == ["blood_glucose"]


def test_model_cannot_invent_a_lab_analyte():
    got = _coerce_labs(
        [
            {"name": "Vitamin D", "value": 72, "unit": "nmol/L"},
            {"name": "Midichlorian count", "value": 20000},
        ]
    )
    assert [c.analyte for c in got] == ["vitamin_d"]


def test_model_lab_flag_and_one_sided_range_are_mapped_not_trusted():
    got = _coerce_labs(
        [
            {"name": "ALT", "value": 52, "ref_low": None, "ref_high": 41, "flag": "H"},
            {
                "name": "Ferritin",
                "value": 5,
                "ref_low": "15",
                "ref_high": "see below",
                "flag": "LL",
            },
            {"name": "Sodium", "value": 142, "flag": "normal"},
            {"name": "Potassium", "value": 6.9, "flag": "CRITICAL"},
            {"name": "Creatinine", "value": 82, "flag": 1},
        ]
    )
    assert [(c.ref_low, c.ref_high, c.report_flag) for c in got] == [
        (None, 41, "high"),
        (None, None, "critical_low"),  # half a range could call a value normal
        (None, None, None),
        (None, None, "abnormal"),
        (None, None, None),
    ]


def test_malformed_model_output_is_survivable():
    """A model returning the wrong shape must yield nothing, never raise — the regex result
    has to stand on its own."""
    for junk in (None, "not a list", [None, 3, "x"], [{"value": 5.6}], [{"metric_type": "weight"}]):
        assert _coerce_measurements(junk) == []
        assert _coerce_labs(junk) == []


def test_non_numeric_value_is_dropped_not_coerced():
    assert _coerce_measurements([{"metric_type": "weight", "value": "heavy"}]) == []
    assert _coerce_measurements([{"metric_type": "weight", "value": None}]) == []


# --- provenance is derived from the document, never asserted by the model ---------------------

_REPORT = """Acme Pathology Report
Collected: 05/06/2025
Haemoglobin 14.2 g/dL (13.0 - 17.0)
Vitamin D 72 nmol/L (50 - 125)
Weight 82 kg
"""


def test_context_comes_from_the_document_not_the_model():
    """Observed with a real local model: it attributed BOTH analytes to the unrelated
    "Collected:" header. `context` is the line a human reads to check a value before importing
    it, so it must be located in the document — a fabricated one is worse than none."""
    got = _coerce_labs(
        [
            {
                "name": "Vitamin D",
                "value": 72,
                "unit": "nmol/L",
                "context": "Collected: 05/06/2025",
            },
            {"name": "Haemoglobin", "value": 14.2, "context": "Collected: 05/06/2025"},
        ],
        _REPORT,
    )
    by = {c.analyte: c for c in got}
    assert by["vitamin_d"].context == "Vitamin D 72 nmol/L (50 - 125)"
    assert by["hemoglobin"].context == "Haemoglobin 14.2 g/dL (13.0 - 17.0)"


def test_context_is_empty_when_the_value_is_not_in_the_document():
    """A hallucinated value has no source line — say so rather than borrowing one."""
    got = _coerce_measurements([{"metric_type": "weight", "value": 999}], _REPORT)
    assert got[0].context == ""


def test_integer_valued_reading_still_finds_its_line():
    got = _coerce_measurements([{"metric_type": "weight", "value": 82.0, "unit": "kg"}], _REPORT)
    assert got[0].context == "Weight 82 kg"


def test_model_supplied_string_numbers_are_accepted():
    """Small models ignore JSON-schema types and return numbers as strings (observed with
    llama3.2:3b) — that must not silently drop every reading."""
    got = _coerce_measurements([{"metric_type": "weight", "value": "82", "unit": "kg"}], _REPORT)
    assert [c.value for c in got] == [82.0]


def test_null_valued_placeholder_rows_are_dropped():
    """Observed: the model emits a row per metric it knows about, with value=null for the ones
    absent from the document."""
    got = _coerce_measurements(
        [
            {"metric_type": "weight", "value": "82"},
            {"metric_type": "heart_rate", "value": None, "unit": None},
            {"metric_type": "steps", "value": None},
        ],
        _REPORT,
    )
    assert [c.metric_type for c in got] == ["weight"]


# Raw network bytes are bounded before optional JSON reaches the isolated reader.


@pytest.mark.security_foundation
@pytest.mark.parametrize("size", [200000, 200001])
@pytest.mark.parametrize("length", [None, "1"])
async def test_second_read_stream_bounds_ignore_content_length(monkeypatch, size, length):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import UUID

    import httpx

    from app.services import extract_llm, parser_algorithms
    from app.services.extract import CandidateResult

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            for offset in range(0, size, 4096):
                yield b" " * min(4096, size - offset)

    def respond(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(
            200, headers={} if length is None else {"content-length": length}, stream=Body()
        )

    original = httpx.AsyncClient

    async def ai_client(timeout):
        return original(transport=httpx.MockTransport(respond), timeout=timeout)

    monkeypatch.setattr(extract_llm, "ai_service_client", ai_client)
    monkeypatch.setattr(
        extract_llm,
        "get_settings",
        lambda: SimpleNamespace(ai_service_url="http://synthetic-ai", ai_extract_timeout=5),
    )
    monkeypatch.setattr(extract_llm, "llm_second_read_enabled", lambda: True)
    reader = AsyncMock(return_value=CandidateResult((), (), None))
    monkeypatch.setattr(parser_algorithms, "second_read_candidates_isolated", reader)
    assert await extract_llm.second_read("Weight 82 kg", family_id=UUID(int=1)) == ([], [])
    assert reader.await_count == (1 if size == 200000 else 0)
    if reader.await_count:
        assert len(reader.call_args.args[1]) == 200000
        assert reader.call_args.kwargs["family_id"] == UUID(int=1)


@pytest.mark.security_foundation
@pytest.mark.parametrize("compressed", [False, True])
async def test_second_read_compression_and_runner_failure(monkeypatch, compressed):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import UUID

    import httpx

    from app.services import extract_llm, parser_algorithms
    from parser_runner.contract import ParserCode, ParserFailure

    reads = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            reads.append(True)
            yield b"{}"

    def respond(request):
        return httpx.Response(
            200, headers={"content-encoding": "gzip"} if compressed else {}, stream=Body()
        )

    original = httpx.AsyncClient

    async def ai_client(timeout):
        return original(transport=httpx.MockTransport(respond), timeout=timeout)

    monkeypatch.setattr(extract_llm, "ai_service_client", ai_client)
    monkeypatch.setattr(
        extract_llm,
        "get_settings",
        lambda: SimpleNamespace(ai_service_url="http://synthetic-ai", ai_extract_timeout=5),
    )
    monkeypatch.setattr(extract_llm, "llm_second_read_enabled", lambda: True)
    reader = AsyncMock(side_effect=ParserFailure(ParserCode.parser_unavailable))
    monkeypatch.setattr(parser_algorithms, "second_read_candidates_isolated", reader)
    if compressed:
        assert await extract_llm.second_read("Weight 82 kg", family_id=UUID(int=1)) == ([], [])
        assert reads == []
        reader.assert_not_awaited()
    else:
        with pytest.raises(ParserFailure, match="parser_unavailable"):
            await extract_llm.second_read("Weight 82 kg", family_id=UUID(int=1))
        assert reads == [True]


@pytest.mark.parametrize(
    ("seen", "ref_high", "flag", "unread"),
    [
        ({"flag": "(H)"}, None, "high", False),
        ({"flag": "H*"}, None, "high", False),
        ({"flag": "*"}, None, None, True),
        ({"flag": "Normal"}, None, None, False),
        ({"flag": "-"}, None, None, False),
        ({"flag": "Within range"}, None, None, False),
        ({"ref_low": "N/A", "ref_high": "none"}, None, None, False),
        ({"ref_high": "< 41"}, 41, None, False),
        ({"ref_high": "41 U/L"}, 41, None, False),
        ({"unit": "10^9/L", "ref_high": "(41 x10^3/uL)"}, 41, None, False),
        ({"unit": "mL/min/1.73m2", "ref_high": "41 mL/min/1.73 m2"}, 41, None, False),
        ({"ref_high": "5,1"}, 5.1, None, False),
        ({"ref_high": "1,234"}, None, None, True),
        ({"ref_low": "3.5-5.1"}, 5.1, None, False),
        ({"ref_low": "3.5 to 5.1 IU/L", "ref_high": "3.5 to 5.1 IU/L"}, 5.1, None, False),
        # A cut-off's name, another unit or a marker is not part of a usual range.
        ({"ref_low": "50-60 borderline"}, None, None, True),
        ({"ref_low": 50, "ref_high": "60 borderline"}, None, None, True),
        ({"ref_low": "7 mg/dL", "ref_high": "60 mg/dL"}, None, None, True),
        ({"ref_low": "10-52 H"}, None, None, True),
        ({"flag": "Within reference range"}, None, None, False),
        ({"flag": "(N)"}, None, None, False),
        ({"ref_high": "41 to 50"}, 50, None, False),
        pytest.param({"ref_high": "1a" * 32_000 + "!"}, None, None, True, id="long bound"),
        pytest.param({"ref_low": "1-1" + "." * 60_000 + "\n1"}, None, None, True, id="long range"),
        ({"ref_high": "> 41"}, None, None, True),
    ],
)
def test_the_second_reader_copies_markers_and_bounds_as_printed(seen, ref_high, flag, unread):
    (c,) = _coerce_labs([{"name": "ALT", "value": 52, **seen}])
    assert (c.ref_high, c.report_flag, c.range_unread) == (ref_high, flag, unread)
    assert not unread or c.ref_low is None
    normal = _l("alt", 52.0, "U/L", ref_low=10, ref_high=60)
    (row,) = merge_labs([normal], [c])
    kept = (ref_high, flag, unread) == (None, None, False)
    assert (row.ref_high, row.range_unread) == ((60, False) if kept else (None, True))


def test_a_lower_limit_of_zero_is_no_disagreement():
    (row,) = merge_labs(
        [_l("alt", 30.0, "U/L", ref_high=41.0)],
        [_l("alt", 30.0, "U/L", ref_low=0.0, ref_high=41.0)],
    )
    assert (row.ref_high, row.range_unread, row.conflict) == (41, False, None)


def test_a_critical_marker_only_the_second_reader_saw_is_raised():
    seen = _coerce_labs([{"name": "Potassium", "value": 6.9, "flag": "CRITICAL"}])
    high = _l("potassium", 6.9, "mmol/L", ref_low=3.5, ref_high=5.1, report_flag="high")
    (row,) = merge_labs([high], seen)
    assert (row.ref_high, row.report_flag, row.range_unread) == (5.1, "high", True)
    assert row.conflict == "second reader read marker abnormal"
