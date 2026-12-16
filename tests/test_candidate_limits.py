"""Candidate input admission, shared context and optional reader provenance."""

import json
from unittest.mock import Mock

import pytest

from app.services import extract
from parser_runner.contract import ParserFailure

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize(
    "text",
    [
        "Respiratory rate: 16 /min",
        "RESPIRATIONS 16",
        "Respiration\n16",
        "respiration_rate 16",
        "Respiratory16",
    ],
)
def test_respiratory_keyword_keeps_complete_reading(text):
    rows = extract.extract_measurements(text)
    assert [(row.metric_type, row.value, row.unit) for row in rows] == [
        ("respiratory_rate", 16, "/min")
    ]


def test_respiratory_keyword_is_not_inside_another_word():
    assert extract.extract_measurements("nonrespiratory 16") == []


def test_candidate_context_is_built_once_per_line(monkeypatch):
    dates = Mock(wraps=extract._find_datetime)
    monkeypatch.setattr(extract, "_find_datetime", dates)
    rows = extract.extract_measurements("Weight 82 kg " * 2000)
    assert len(rows) == 1
    assert dates.call_count <= 1


@pytest.mark.parametrize(
    "text", ["é" * 32769, ("x\n" * (2 * 1024**2)) + "x"], ids=["line-bytes", "text-bytes"]
)
def test_extraction_budget_is_before_regex(text, monkeypatch):
    class Pattern:
        def finditer(self, text):
            pytest.fail("regex before text admission")

    monkeypatch.setattr(extract, "_PATTERNS", [("weight", "kg", Pattern())])
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        extract.extract_measurements(text)


def test_combined_candidate_cap_refuses():
    # Distinct timestamps keep all legitimate weight readings, plus a lab.
    text = "\n".join(
        f"Weight 82 kg 2025-01-{i // 1440 + 1:02} {i % 1440 // 60:02}:{i % 60:02}"
        for i in range(2000)
    )
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        extract.extract_measurements(text + "\nSodium 142 mmol/L")


def test_extract_golden_crossline_and_qualifier():
    rows = extract.extract_measurements(
        "Date 05/06/2025\nWeight\n82 kg\nMean SpO2 96% 2025-06-07\nPulse 84 bpm 2025-06-08\nPulse 84 bpm 2025-06-09"
    )
    assert [(c.metric_type, c.value, c.context, c.measured_at, c.qualifier) for c in rows] == [
        ("weight", 82, "Weight 82 kg", None, None),
        ("heart_rate", 84, "Pulse 84 bpm 2025-06-08", "2025-06-08T00:00:00", None),
        ("heart_rate", 84, "Pulse 84 bpm 2025-06-09", "2025-06-09T00:00:00", None),
        ("oxygen_saturation", 96, "Mean SpO2 96% 2025-06-07", "2025-06-07T00:00:00", "mean"),
    ]


def test_legacy_candidates_ciphertext_budget_precedes_decryption():
    from app.security.envelope import MAX_ENVELOPE_OVERHEAD
    from app.services.documents import load_llm_candidates
    from app.services.parser_limits import MAX_SECOND_READER_BYTES

    cipher = Mock()
    # One byte past the largest framing any envelope version adds (46 for a v3 batch row; it
    # was 29 while v2 was the largest), so no admissible plaintext could be this long.
    oversized = b"x" * (MAX_SECOND_READER_BYTES + MAX_ENVELOPE_OVERHEAD + 1)
    assert (MAX_SECOND_READER_BYTES, MAX_ENVELOPE_OVERHEAD) == (200000, 46)
    assert load_llm_candidates(oversized, cipher, b"doc") is None
    cipher.decrypt.assert_not_called()
    cipher.decrypt_str.assert_not_called()


@pytest.mark.parametrize("size,accepted", [(200000, True), (200001, False)])
def test_legacy_candidates_plaintext_byte_limit(size, accepted):
    from app.services.documents import load_llm_candidates

    cipher = Mock()
    cipher.decrypt.return_value = b" " * size
    cipher.decrypt_str.return_value = " " * size
    result = load_llm_candidates(b"x" * (size + 28), cipher, b"doc")
    assert (result is not None) is accepted
    if accepted:
        assert result == b" " * size


@pytest.mark.parametrize(
    "payload",
    [
        json.dumps({"measurements": [{}] * 2001}).encode(),
        b" " * 200001,
        b'{"labs":' + b"[" * 9 + b"]" * 9 + b"}",
        b'{"measurements":[{"metric_type":"weight","value":NaN}]}',
        b'{"measurements":[{"value":{"value":82}}]}',
        b'{"measurements":[{"value":82,"value":83}]}',
        b'{"measurements":{},"labs":[]}',
    ],
    ids=["rows", "bytes", "depth", "nonfinite", "nested-row", "duplicate-key", "wrong-list"],
)
def test_candidate_payload_admission_precedes_expansion(payload, monkeypatch):
    from parser_runner import algorithms

    loads = Mock(side_effect=AssertionError("JSON expansion before admission"))
    monkeypatch.setattr(json, "loads", loads)
    result = algorithms.candidate_operation("Weight 82 kg", payload, mode="review")
    assert [c.value for c in result.measurements] == [82]
    loads.assert_not_called()


def test_second_reader_context_uses_batched_substrings():
    index = extract.SourceContextIndex(
        "Header 172\nweight 72 distant\nSodium 142 mmol/L\nweight 72 again"
    )
    assert index.find_many(((72, "weight"), (72, "absent"), (42, "sodium"), (99, "absent"))) == (
        "weight 72 distant",
        "Header 172",
        "Sodium 142 mmol/L",
        "",
    )


@pytest.mark.parametrize("size,refused", [(65536, False), (65537, True)])
def test_exact_context_utf8_boundary(size, refused):
    text = "é" * (size // 2) + ("x" if size % 2 else "")
    if refused:
        with pytest.raises(ParserFailure, match="input_limit_exceeded"):
            extract.SourceContextIndex(text)
    else:
        assert extract.SourceContextIndex(text).text == text


def test_merge_cap_precedes_next_candidate_allocation(monkeypatch):
    from parser_runner import algorithms

    measurements = [extract.Candidate("heart_rate", i, None, "bpm", str(i)) for i in range(2000)]
    labs = [extract.LabCandidate("sodium", "Sodium", 142, "mmol/L")]
    allocated = Mock(wraps=algorithms._replace)
    monkeypatch.setattr(algorithms, "_replace", allocated)
    assert len(algorithms.merge_measurements(measurements, [])) == 2000
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        algorithms.merge_labs(labs, [], maximum=0)
    assert allocated.call_count == 2000


@pytest.mark.parametrize("separator", ["\r", "\u2028"])
def test_context_span_cannot_exceed_line_budget_with_other_separators(separator):
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        extract.extract_candidates(("Weight 82 kg" + separator) * 6000)


def test_crossline_candidate_span_has_its_own_context_budget():
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        extract.extract_candidates("Weight 82" + " \n" * 40000 + "kg")
