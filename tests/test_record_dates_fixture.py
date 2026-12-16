"""The client twin fixture agrees with the server's one date normaliser.

`tests/fixtures/record_dates_v1.json` pins the web/Android/iOS record date helpers. Here the
server checks its update bodies are accepted exactly as written and its invalid editor states
are refused, so a client can never ship a body the server would reject or reshape."""

import json
from datetime import date
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.services.records import normalise_record_date, record_date_fields

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "record_dates_v1.json").read_text())


def _typed(body: dict) -> dict:
    return {
        key: date.fromisoformat(value) if key in ("occurred_on", "ended_on") and value else value
        for key, value in body.items()
    }


@pytest.mark.parametrize("case", FIXTURE["update_bodies"], ids=lambda case: case["name"])
def test_client_update_bodies_are_accepted_verbatim(case):
    state = normalise_record_date(None, _typed(case["dates"]))
    assert record_date_fields(state) == _typed(case["dates"])


def _form_body(form: dict) -> dict:
    """The twin builder's rule, restated: send exactly the selected mode's fields."""
    year = form["occurred_year"]
    parsed = int(year) if year.isdigit() else year or None
    return {
        "date_precision": form["precision"],
        "occurred_on": date.fromisoformat(form["occurred_on"])
        if form["precision"] == "day" and form["occurred_on"]
        else None,
        "occurred_year": parsed if form["precision"] == "year" else None,
        "occurred_on_approximate": form["approximate"] and form["precision"] != "unknown",
        "ended_on": date.fromisoformat(form["ended_on"]) if form["ended_on"] else None,
    }


@pytest.mark.parametrize("form", FIXTURE["invalid_forms"])
def test_invalid_editor_states_are_refused_by_the_server(form):
    with pytest.raises(HTTPException) as error:
        normalise_record_date(None, _form_body(form))
    assert error.value.status_code == 422
