"""Decimals in request bodies are JSON numbers: text such as "6.2" is refused, not converted."""

from __future__ import annotations

import datetime
import json

import pytest
from pydantic import BaseModel, ValidationError

from app import schemas
from app.main import app
from tests.test_lifestyle import _auth, _ctx

# Recorded by a phone's GPS or read from a route file, never typed.
NOT_TYPED = {"RoutePoint"}
# Also read back from stored rows, so its holders refuse text for it (tested below).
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


def _request_number_fields() -> list[tuple[str, str, str]]:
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
            walk(operation.get("requestBody"))
    return [
        (model, field, kind)
        for model in sorted(seen - NOT_TYPED - SHARED)
        for field, schema in components[model].get("properties", {}).items()
        if (kind := _number(schema))
    ]


def _refused(model: type[BaseModel], field: str, kind: str, value: object) -> bool:
    body = {"plain": value, "dict": {"k": value}, "list": [value]}[kind]
    try:
        model.model_validate_json(json.dumps({field: body}))
    except ValidationError as exc:
        return any(
            e["type"] in ("float_type", "float_parsing") and e["loc"][:1] in ((field,), ())
            for e in exc.errors()
        )
    return False


def test_every_decimal_request_field_refuses_text():
    fields = _request_number_fields()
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


@pytest.mark.parametrize("model", [schemas.FoodEntryCreate, schemas.FoodEntryItem])
def test_nutrients_in_a_request_refuse_text(model):
    assert _refused(model, "nutrients", "plain", {"calories": "95"}) is True
    assert _refused(model, "nutrients", "plain", {"calories": 95, "iron_mg": 0.2}) is False


@pytest.mark.parametrize(
    "stored",
    [
        lambda m: schemas.Nutrients(calories="95"),
        lambda m: schemas.SocialHistoryOut(member_id=m, cigarettes_per_day="10"),
        lambda m: schemas.WeightGoalOut(member_id=m, target_value="70"),
        lambda m: schemas.WorkoutSetOut(id=m, weight="80", rpe="8"),
    ],
)
def test_what_is_already_stored_can_still_be_read(stored):
    """An imported archive's payloads are stored as they are: text in one must not fail a page."""
    stored("00000000-0000-0000-0000-000000000001")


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
