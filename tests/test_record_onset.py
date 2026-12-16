"""Typed onset age over the encrypted record details (pure normaliser)."""

import pytest
from fastapi import HTTPException

from app.services.record_onset import (
    RecordOnset,
    normalise_imported_record_onset,
    normalise_record_onset,
    onset_fields,
    onset_from_details,
    onset_from_payload,
)

INVALID = {"code": "invalid_onset_age", "message": "Enter an age from 0 to 130, or choose unknown."}


def _refused(caught: pytest.ExceptionInfo[HTTPException]) -> None:
    assert caught.value.status_code == 422
    assert caught.value.detail == INVALID


def test_unrelated_details_replacement_preserves_onset():
    current = {
        "severity": "mild",
        "onset_age_years": "42",
        "onset_age_precision": "approximate",
    }
    result = normalise_record_onset(current, {"details": {"severity": "moderate"}})
    assert result == {
        "severity": "moderate",
        "onset_age_years": "42",
        "onset_age_precision": "approximate",
    }
    assert onset_fields(result) == {
        "onset_age_years": 42,
        "onset_age_precision": "approximate",
    }


def test_deliberate_clear_keeps_other_details():
    current = {"severity": "mild", "onset_age_years": "42", "onset_age_precision": "years"}
    cleared = normalise_record_onset(
        current, {"onset_age_years": None, "onset_age_precision": "unknown"}
    )
    assert cleared == {"severity": "mild"}
    assert onset_from_details(cleared) == RecordOnset(None, "unknown")
    assert onset_from_details(None) == RecordOnset(None, "unknown")


def test_null_details_clears_ordinary_details_but_keeps_onset():
    current = {"severity": "mild", "onset_age_years": "42", "onset_age_precision": "years"}
    assert normalise_record_onset(current, {"details": None}) == {
        "onset_age_years": "42",
        "onset_age_precision": "years",
    }


@pytest.mark.parametrize("years", [-1, 131, True, 42.5, "42"])
def test_typed_invalid_age_refused_without_echo(years):
    with pytest.raises(HTTPException) as caught:
        normalise_record_onset(None, {"onset_age_years": years, "onset_age_precision": "years"})
    _refused(caught)
    assert str(years) not in str(caught.value.detail)


def test_duplicate_raw_conflict_refused():
    with pytest.raises(HTTPException) as caught:
        normalise_record_onset(
            None,
            {
                "onset_age_years": 42,
                "onset_age_precision": "years",
                "details": {"onset_age_years": "41", "onset_age_precision": "years"},
            },
        )
    _refused(caught)


@pytest.mark.parametrize(
    "years,precision,stored",
    [
        (0, "years", {"onset_age_years": "0", "onset_age_precision": "years"}),
        (130, "years", {"onset_age_years": "130", "onset_age_precision": "years"}),
        (42, "approximate", {"onset_age_years": "42", "onset_age_precision": "approximate"}),
        (None, "unknown", None),
    ],
)
def test_valid_typed_pairs(years, precision, stored):
    changes = {"onset_age_years": years, "onset_age_precision": precision}
    assert normalise_record_onset(None, changes) == stored
    assert onset_from_details(stored) == RecordOnset(years, precision)


@pytest.mark.parametrize(
    "changes",
    [
        {"onset_age_years": None, "onset_age_precision": "years"},
        {"onset_age_years": None, "onset_age_precision": "approximate"},
        {"onset_age_years": 42, "onset_age_precision": "unknown"},
        {"onset_age_years": 42, "onset_age_precision": None},
        {"onset_age_years": 42, "onset_age_precision": "decade"},
        {"onset_age_precision": "years"},
    ],
)
def test_invalid_typed_pairs(changes):
    with pytest.raises(HTTPException) as caught:
        normalise_record_onset(None, changes)
    _refused(caught)


def test_identical_raw_and_typed_duplicates_are_stored_once():
    changes = {
        "onset_age_years": 42,
        "onset_age_precision": "years",
        "details": {"severity": "mild", "onset_age_years": "42", "onset_age_precision": "years"},
    }
    assert normalise_record_onset(None, changes) == {
        "severity": "mild",
        "onset_age_years": "42",
        "onset_age_precision": "years",
    }


def test_raw_only_interactive_pair_is_strict():
    ok = normalise_record_onset(
        None, {"details": {"onset_age_years": "7", "onset_age_precision": "approximate"}}
    )
    assert onset_from_details(ok) == RecordOnset(7, "approximate")
    for raw in (
        {"onset_age_years": "+7", "onset_age_precision": "years"},
        {"onset_age_years": "07.0", "onset_age_precision": "years"},
        {"onset_age_years": "7"},
    ):
        with pytest.raises(HTTPException) as caught:
            normalise_record_onset(None, {"details": raw})
        _refused(caught)


def test_single_typed_field_merges_with_established_pair():
    current = {"onset_age_years": "42", "onset_age_precision": "years"}
    merged = normalise_record_onset(current, {"onset_age_precision": "approximate"})
    assert onset_from_details(merged) == RecordOnset(42, "approximate")
    with pytest.raises(HTTPException):
        normalise_record_onset(current, {"onset_age_precision": "unknown"})


def test_unrelated_edit_preserves_malformed_stored_bytes():
    current = {"severity": "mild", "onset_age_years": "forty-two"}
    assert normalise_record_onset(current, {"details": {"severity": "moderate"}}) == {
        "severity": "moderate",
        "onset_age_years": "forty-two",
    }
    assert onset_from_details(current) == RecordOnset(None, "unknown")
    # A deliberate replacement corrects it.
    fixed = normalise_record_onset(current, {"onset_age_years": 42, "onset_age_precision": "years"})
    assert fixed == {"severity": "mild", "onset_age_years": "42", "onset_age_precision": "years"}


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({}, RecordOnset(None, "unknown")),
        (
            {"onset_age_years": 42, "onset_age_precision": "approximate"},
            RecordOnset(42, "approximate"),
        ),
        ({"onset_age_years": "42", "onset_age_precision": "years"}, RecordOnset(None, "unknown")),
        ({"onset_age_years": True, "onset_age_precision": "years"}, RecordOnset(None, "unknown")),
        ({"onset_age_years": 42, "onset_age_precision": "unknown"}, RecordOnset(None, "unknown")),
    ],
)
def test_shared_payload_reads_never_coerce(payload, expected):
    assert onset_from_payload(payload) == expected


@pytest.mark.parametrize(
    "raw",
    [
        {"onset_age_years": "forty-two", "onset_age_precision": "years"},
        {"onset_age_years": "42"},
        {"onset_age_years": "131", "onset_age_precision": "years"},
        {"onset_age_years": "42", "onset_age_precision": "unknown"},
    ],
)
@pytest.mark.parametrize("typed", [{}, {"onset_age_years": None, "onset_age_precision": "unknown"}])
def test_archive_legacy_invalid_pair_is_preserved_as_unknown(raw, typed):
    details = {"severity": "mild", **raw}
    payload = {"details": details, **typed}
    imported = normalise_imported_record_onset(payload)
    assert imported == details
    assert onset_from_details(imported) == RecordOnset(None, "unknown")
    assert (
        normalise_imported_record_onset({"details": imported, **onset_fields(imported)}) == details
    )
    with pytest.raises(HTTPException) as caught:
        normalise_record_onset(None, payload)
    _refused(caught)


@pytest.mark.parametrize(
    "raw,typed",
    [
        (
            {"onset_age_years": "42", "onset_age_precision": "years"},
            {"onset_age_years": 43, "onset_age_precision": "years"},
        ),
        (
            {"onset_age_years": "42", "onset_age_precision": "years"},
            {"onset_age_years": None, "onset_age_precision": "unknown"},
        ),
        (
            {"onset_age_years": "bad", "onset_age_precision": "years"},
            {"onset_age_years": 42, "onset_age_precision": "years"},
        ),
        ({}, {"onset_age_years": True, "onset_age_precision": "years"}),
    ],
)
def test_archive_known_conflicts_and_invalid_typed_pairs_still_refuse(raw, typed):
    with pytest.raises(HTTPException) as caught:
        normalise_imported_record_onset({"details": raw, **typed})
    _refused(caught)


def test_archive_valid_rows_round_trip():
    payload = {
        "details": {"severity": "mild", "onset_age_years": "42", "onset_age_precision": "years"},
        "onset_age_years": 42,
        "onset_age_precision": "years",
    }
    assert normalise_imported_record_onset(payload) == payload["details"]
    assert normalise_imported_record_onset({"details": None}) is None
