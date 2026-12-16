"""Keep EventUpdate's existing null guard intact when sharing it with other PATCH schemas."""

import pytest
from pydantic import ValidationError

from app.schemas import DocumentUpdate, EventUpdate, LabPanelUpdate, RecordUpdate, SupplementUpdate


@pytest.mark.parametrize(
    "schema", [DocumentUpdate, EventUpdate, RecordUpdate, LabPanelUpdate, SupplementUpdate]
)
def test_omitted_patch_fields_are_not_updates(schema):
    assert schema().model_dump(exclude_unset=True) == {}


@pytest.mark.parametrize(
    "field", ["title", "event_type", "scheduled_for", "reminder_days_before", "status"]
)
def test_event_patch_still_rejects_required_null(field):
    with pytest.raises(ValidationError) as caught:
        EventUpdate.model_validate({field: None})
    assert caught.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize(
    ("schema", "payload"),
    [
        (DocumentUpdate, {"document_type": "other"}),
        (
            RecordUpdate,
            {
                "record_type": "note",
                "title": "",
                "occurred_on_approximate": False,
                "exclude_from_processing": False,
                "is_hereditary": False,
            },
        ),
        (EventUpdate, {"title": "Synthetic event", "notes": None, "reminder_days_before": 0}),
        (LabPanelUpdate, {"lab_name": None, "notes": None, "document_id": None}),
        (SupplementUpdate, {"started_on": None, "ended_on": None, "active": False}),
    ],
)
def test_patch_accepts_nullable_and_non_null_values(schema, payload):
    assert schema.model_validate(payload).model_dump(exclude_unset=True) == payload


def test_document_patch_keeps_name_validation_and_required_type_guard():
    assert DocumentUpdate.model_validate(
        {"document_type": "lab_report", "display_name": "  Synthetic lab report  "}
    ).model_dump(exclude_unset=True) == {
        "document_type": "lab_report",
        "display_name": "Synthetic lab report",
    }
    assert DocumentUpdate(display_name=None).model_dump(exclude_unset=True) == {
        "display_name": None
    }
    with pytest.raises(ValidationError) as caught:
        DocumentUpdate.model_validate({"document_type": None, "display_name": "bad/name"})
    assert {error["loc"] for error in caught.value.errors()} == {
        ("document_type",),
        ("display_name",),
    }
