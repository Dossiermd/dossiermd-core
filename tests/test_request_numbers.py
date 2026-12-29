"""Decimals in request bodies are JSON numbers: text such as "6.2" is refused, not converted."""

from __future__ import annotations

import datetime
import json

import pytest
from pydantic import BaseModel, ValidationError

from app import schemas
from app.export.portable import _archive_supply
from app.main import app
from tests.test_lifestyle import _auth, _ctx

# Recorded by a phone's GPS or read from a route file, never typed.
NOT_TYPED = {"RoutePoint"}
# Also read back from stored rows, so the request fields that hold it refuse text for it.
SHARED = {"Nutrients"}


def _number(schema: object) -> str | None:
    """ "plain", or "dict" / "list" for a collection of numbers."""
    if not isinstance(schema, dict):
        return None
    if schema.get("type") == "number":
        return "plain"
    for key, kind in (("additionalProperties", "dict"), ("items", "list")):
        if _number(schema.get(key)):
            return kind
    return next((kind for part in schema.get("anyOf", []) if (kind := _number(part))), None)


def _number_fields(part_of_operation: str) -> list[tuple[str, str, str]]:
    spec = app.openapi()
    components = spec["components"]["schemas"]
    seen: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            name = str(node.get("$ref", "")).rpartition("/")[2]
            if name and name not in seen:
                seen.add(name)
                walk(components[name])
            for part in node.values():
                walk(part)
        elif isinstance(node, list):
            for part in node:
                walk(part)

    for path in spec["paths"].values():
        for operation in path.values():
            walk(operation.get(part_of_operation))
    return [
        (model, field, kind)
        for model in sorted(seen - NOT_TYPED - SHARED)
        for field, schema in components[model].get("properties", {}).items()
        if (kind := _number(schema))
    ]


def _refused(model: type[BaseModel], field: str, kind: str, value: object) -> bool:
    body = {
        "plain": value,
        "nutrients": {"calories": value},
        "dict": {"k": value},
        "list": [value],
    }[kind]
    try:
        model.model_validate_json(json.dumps({field: body}))
    except ValidationError as exc:
        return any(
            e["type"] in ("float_type", "float_parsing") and e["loc"][:1] in ((field,), ())
            for e in exc.errors()
        )
    return False


def test_every_decimal_request_field_refuses_text():
    fields = _number_fields("requestBody")
    assert {"MeasurementCreate", "DoseLogCreate", "SocialHistoryUpdate", "SleepEntryCreate"} <= {
        model for model, _, _ in fields
    }
    lax, picky = [], []
    for name, field, kind in fields:
        model = getattr(schemas, name)
        if not all(_refused(model, field, kind, bad) for bad in ("6.2", "6,2", "", True)):
            lax.append(f"{name}.{field}")
        if any(_refused(model, field, kind, good) for good in (6.2, 6, 6.0)):
            picky.append(f"{name}.{field}")
    assert not lax, f"use RequestNumber: {lax}"
    assert not picky


def test_what_is_already_stored_can_still_be_read():
    """An imported archive's payloads are stored as they are: text in one must not fail a page."""
    fields = _number_fields("responses")
    assert {"SocialHistoryOut", "WeightGoalOut", "WorkoutSetOut", "RoutineSetOut"} <= {
        model for model, _, _ in fields
    }
    strict = [
        f"{name}.{field}"
        for name, field, kind in fields
        if (model := getattr(schemas, name, None)) and _refused(model, field, kind, "6.2")
    ]
    assert not strict, f"use float: {strict}"


def test_an_archived_supply_with_text_still_imports():
    archived = {"unit": "tablet", "per_dose": "1", "pack_size": "30", "warn_left": "5"}
    settings, _, _ = _archive_supply({"supply": archived})
    assert settings is not None
    assert (settings["per_dose"], settings["pack_size"], settings["warn_left"]) == (1, 30, 5)
    with pytest.raises(ValueError):
        _archive_supply({"supply": archived | {"per_dose": "0"}})


@pytest.mark.asyncio
async def test_the_api_refuses_text_and_takes_what_the_phones_queue(client):
    """Android writes 70.0 and iOS writes 70 for the same reading; a queued body replays as it is."""
    token, unit_id, me = await _ctx(client, "numbers@example.com")
    base = f"/families/{unit_id}"
    day = datetime.datetime.now(datetime.UTC).date() - datetime.timedelta(days=1)
    at = f"{day}T08:00:00Z"
    measurement = f'"member_id":"{me}","metric_type":"weight","unit":"kg","measured_at":"{at}"'
    dose = f'"member_id":"{me}","kind":"insulin","name":"Rapid","taken_at":"{at}","unit":"units"'
    sleep = f'"member_id":"{me}","night_of":"{day}"'
    cases = {
        ("POST", f"{base}/measurements"): (measurement, "value", ("70.0", "70", "70.4")),
        ("POST", f"{base}/doses"): (dose, "amount", ("6.0", "6", "6.5")),
        ("POST", f"{base}/sleep-entries"): (sleep, "duration_min", ("450.0",)),
        ("PUT", f"{base}/members/{me}/social-history"): (
            '"smoking_status":"former"',
            "smoking_years",
            ("8.0", "8", "8.5"),
        ),
    }
    headers = _auth(token) | {"Content-Type": "application/json"}
    for (method, url), (rest, field, numbers) in cases.items():
        text = await client.request(
            method, url, content=f'{{{rest},"{field}":"{numbers[0]}"}}', headers=headers
        )
        assert text.status_code == 422, (url, text.text)
        assert text.json()["detail"][0]["loc"] == ["body", field]
        for number in numbers:
            sent = await client.request(
                method, url, content=f'{{{rest},"{field}":{number}}}', headers=headers
            )
            assert sent.status_code in (200, 201), (url, number, sent.text)

    # A text value refuses the whole upload: a row that is only skipped is easy to miss.
    url = f"{base}/measurements/batch"
    good = f'{{{measurement},"value":71}}'
    refused = await client.post(
        url,
        content=f'{{"measurements":[{good},{{{measurement},"value":"72.5"}}]}}',
        headers=headers,
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"][0]["loc"] == ["body", "measurements", 1]
    stored = await client.post(url, content=f'{{"measurements":[{good}]}}', headers=headers)
    assert stored.status_code == 201
    assert len(stored.json()) == 1
