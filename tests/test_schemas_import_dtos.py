"""The file-import DTO contract — the five names web, Android and iOS all derive from.

These are shape assertions, not behaviour: they exist because the counts have exactly five
names across the whole feature and the previous attempt invented rival ones
(`parsed`/`failed`/`duplicate`). A test that pins the field NAMES turns a rename into a
red build instead of three clients quietly disagreeing about what a number means.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from pydantic import ValidationError

from app.models.measurement import MetricType
from app.schemas import (
    ImportIssue,
    ImportLimits,
    ImportPreviewOut,
    ImportRejection,
    ImportRunListOut,
    ImportRunOut,
    ImportSeriesSummary,
    MeasurementImportResult,
)


def _limits() -> ImportLimits:
    return ImportLimits(max_import_rows=10_000, max_parse_rows=20_000, max_upload_mb=25)


def test_limits_is_a_nested_object_not_flat_fields():
    """ONE model on ONE field name, carried by BOTH the preview and the history list,
    so the page can state 'up to 25 MB' on first paint without a second round trip."""
    assert set(ImportLimits.model_fields) == {
        "max_import_rows",
        "max_parse_rows",
        "max_upload_mb",
    }
    for model in (ImportPreviewOut, ImportRunListOut):
        assert model.model_fields["limits"].annotation is ImportLimits
    # No flat ceiling leaked onto any DTO.
    for model in (ImportPreviewOut, ImportRunOut, ImportRunListOut):
        assert "max_upload_mb" not in model.model_fields


def test_preview_carries_staged_and_never_created():
    """'would be written' and 'was written' are DIFFERENT names."""
    assert "staged" in ImportPreviewOut.model_fields
    assert "created" not in ImportPreviewOut.model_fields
    assert "created" in ImportRunOut.model_fields
    assert "staged" not in ImportRunOut.model_fields


def test_the_five_count_names_are_the_only_count_names():
    """rows / skipped / duplicates / truncated / rejected. Nothing else."""
    banned = {"parsed", "duplicate", "failed", "new", "ok", "bad", "total", "count"}
    for model in (ImportPreviewOut, ImportRunOut):
        assert not (set(model.model_fields) & banned), model.__name__
    for name in ("rows", "skipped", "duplicates", "truncated"):
        assert name in ImportPreviewOut.model_fields
        assert name in ImportRunOut.model_fields
    # Itemised on the preview, an integer on the run.
    assert ImportPreviewOut.model_fields["rejected"].annotation == list[ImportRejection]
    assert "rejected_count" in ImportRunOut.model_fields
    assert "rejected" not in ImportRunOut.model_fields


def test_field_is_format_never_fmt():
    """R4. The LEGACY endpoint keeps its `fmt` Form field; every NEW DTO says `format`."""
    for model in (ImportPreviewOut, ImportRunOut):
        assert "format" in model.model_fields and "fmt" not in model.model_fields


def test_filename_is_non_null_everywhere():
    """no client ever writes a `?? "file"` fallback — the server substitutes 'import'."""
    for model in (ImportPreviewOut, ImportRunOut):
        assert model.model_fields["filename"].annotation is str
    with pytest.raises(ValidationError):
        ImportRunOut(
            id=uuid.uuid4(),
            member_id=uuid.uuid4(),
            format="csv",
            filename=None,
            status="completed",
            rows=1,
            created=1,
            duplicates=0,
            skipped=0,
            truncated=0,
            rejected_count=0,
            created_at=datetime.datetime.now(tz=datetime.UTC),
        )


def test_status_and_detection_are_literals_not_enums():
    """string Literals, so no new SQLAlchemy enum, no ALTER TYPE migration, and
    tests/test_enum_drift.py stays untouched."""
    now = datetime.datetime.now(tz=datetime.UTC)
    run = ImportRunOut(
        id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        format="csv",
        filename="readings.csv",
        status="completed",
        rows=3,
        created=3,
        duplicates=0,
        skipped=0,
        truncated=0,
        rejected_count=0,
        created_at=now,
    )
    assert run.status == "completed" and run.completed_at is None
    with pytest.raises(ValidationError):
        run.model_copy(update={"status": "half_done"}).model_validate(
            run.model_dump() | {"status": "half_done"}
        )


def test_preview_round_trips_with_a_series_summary():
    now = datetime.datetime.now(tz=datetime.UTC)
    preview = ImportPreviewOut(
        run_id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        format="csv",
        detection="unknown",
        filename="readings.csv",
        rows=3,
        staged=2,
        duplicates=1,
        skipped=0,
        truncated=0,
        normalised_units={"Kilogrammes": "kg"},
        span_start=now,
        span_end=now,
        series=[
            ImportSeriesSummary(
                metric_type=MetricType.weight,
                label="Weight",
                unit="kg",
                count=2,
                min_value=80.0,
                max_value=81.2,
                first_at=now,
                last_at=now,
            )
        ],
        warnings=["only the first 10000 new readings will be imported"],
        errors=["row 4: could not parse 'notanumber'"],
        limits=_limits(),
        expires_at=now + datetime.timedelta(hours=24),
    )
    # The invariant every implementation must hold on a preview.
    assert preview.rows == preview.staged + preview.duplicates + len(preview.rejected)
    assert preview.series[0].unit == "kg"
    assert preview.issues is None
    assert preview.series[0].min_value2 is None
    assert preview.series[0].max_value2 is None
    assert preview.series[0].value2_count is None
    assert ImportRunListOut(limits=_limits()).runs == []


@pytest.mark.parametrize(
    "change",
    [
        {"row": 0},
        {"row": -1},
        {"column": "PATIENT_HEADER"},
        {"value": "x" * 81},
        {"message": "x" * 241},
        {"code": "ValueError"},
    ],
)
def test_import_issue_fields_are_closed_and_bounded(change):
    with pytest.raises(ValidationError):
        ImportIssue.model_validate({"code": "not_number", "message": "enter a number."} | change)


def test_import_issue_codes_and_response_caps():
    assert set(ImportIssue.model_json_schema()["properties"]["code"]["enum"]) == {
        "not_number",
        "missing_value",
        "invalid_date",
        "invalid_bp",
        "unsupported_row",
        "unreadable_file",
    }
    issue = ImportIssue(code="unreadable_file", message="fixed")
    assert MeasurementImportResult(created=0, skipped=0).issues is None
    assert MeasurementImportResult(created=0, skipped=0, issues=[]).issues == []
    with pytest.raises(ValidationError):
        MeasurementImportResult(created=0, skipped=0, issues=[issue] * 26)
    assert set(ImportIssue.model_fields) == {"row", "column", "code", "value", "message"}
