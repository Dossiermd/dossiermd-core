"""Canonical data is additive output and can never be supplied by a live writer."""

import json
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app import db
from app.main import app
from app.models.measurement import Measurement, MeasurementChunk
from app.schemas import MeasurementCreate, MeasurementOut, MeasurementUpdate
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from tests.test_api_v1 import _mint
from tests.test_api_v1 import fake_redis as fake_redis
from tests.test_measurement_compaction import (
    _auth,
    _compact,
    _ctx,
    _day,
    _fetch_all,
    _seed_device_days,
)

CANONICAL = {
    "canonical_value",
    "canonical_value2",
    "canonical_unit",
    "canonical_status",
    "canonical_version",
}
SUPPLIED = [*sorted(CANONICAL), "canonical_value_ciphertext", "canonical_future_field"]
FORGED = "FORGED-private-ciphertext"
REFUSAL = {
    "code": "server_derived_field",
    "reason": "canonical_* fields are computed by the server and can't be sent.",
}


def _assert_refusal(response):
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == REFUSAL
    assert FORGED not in response.text
    assert "no-store" in response.headers["cache-control"]
    if response.request.url.path.startswith("/api/v1/"):
        from app.schemas.measurement_reference import PublicMeasurementRefusalResponse

        PublicMeasurementRefusalResponse.model_validate(response.json())
        assert response.json()["error"] == {
            "code": "server_derived_field",
            "message": "Measurement entry refused",
        }


def _body(member):
    return {
        "member_id": member,
        "metric_type": "blood_glucose",
        "value": 90.091,
        "unit": "mg/dL",
        "measured_at": "2026-09-01T08:15:00Z",
    }


@pytest.mark.parametrize("key", SUPPLIED)
@pytest.mark.parametrize("value", [FORGED, None])
def test_create_and_patch_refuse_canonical_input(key, value):
    for model, body in (
        (MeasurementCreate, _body(str(uuid.uuid4()))),
        (MeasurementUpdate, {"value": 100}),
    ):
        with pytest.raises(ValidationError) as caught:
            model.model_validate({**body, key: value})
        error = caught.value.errors(include_input=False)
        assert error[0]["type"] == "server_derived_field"
        assert error[0]["msg"] == REFUSAL["reason"]
        assert FORGED not in str(error)


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("key", SUPPLIED)
def test_voice_models_refuse_canonical_input(batch, key):
    from app.schemas import VoiceApplyBatch, VoiceApplyRequest

    action = {"kind": "measurement", **_body(str(uuid.uuid4())), key: FORGED}
    model = VoiceApplyBatch if batch else VoiceApplyRequest
    body = {"actions": [action]} if batch else action
    with pytest.raises(ValidationError) as caught:
        model.model_validate(body)
    assert caught.value.errors(include_input=False)[0]["type"] == "server_derived_field"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("location", ["envelope", "action", "nested"])
@pytest.mark.parametrize("content_type", ["application/json", None, "text/plain"])
async def test_voice_refuses_canonical_before_apply_and_successful_key_replay(
    client, monkeypatch, caplog, batch, location, content_type
):
    token, family, member = await _ctx(client, "canonical-voice@example.com")
    endpoint = f"/families/{family}/voice-intent/{'apply-batch' if batch else 'apply'}"
    action = {"kind": "measurement", **_body(member), "old_client_extra": "ignored"}
    clean = {"actions": [action]} if batch else action
    headers = {**_auth(token), "Idempotency-Key": "voice-canonical-success"}
    first = await client.post(endpoint, headers=headers, json=clean)
    assert first.status_code == 200, first.text
    before = await _snapshot(family)

    async def must_not_apply(*args, **kwargs):
        pytest.fail("canonical request fields must be refused before applying any action")

    monkeypatch.setattr("app.api.voice._apply_one", must_not_apply)
    forged = {**action}
    body = {"actions": [action, forged]} if batch else forged
    if location == "envelope":
        body["canonical_value"] = FORGED
    elif location == "action":
        forged["canonical_value"] = FORGED
    else:
        forged["legacy_extra"] = [{"canonical_future_field": FORGED}]
    for key in ("voice-canonical-success", "voice-canonical-fresh"):
        request_headers = {**headers, "Idempotency-Key": key}
        if content_type:
            request_headers["Content-Type"] = content_type
        response = await client.post(endpoint, headers=request_headers, content=json.dumps(body))
        _assert_refusal(response)
        assert await _snapshot(family) == before
    replay = await client.post(endpoint, headers=headers, json=clean)
    assert replay.status_code == 200, replay.text
    if batch:
        assert replay.json() == {"results": [], "idempotent_replay": True}
    else:
        assert replay.json()["created_id"] == first.json()["created_id"]
    assert FORGED not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route", ["create", "patch", "batch", "v1-create", "v1-batch", "import", "import/preview"]
)
@pytest.mark.parametrize(
    "content_type",
    [
        "application/json",
        None,
        "text/plain",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=not-the-body-boundary",
    ],
)
async def test_measurement_writes_inspect_json_regardless_of_content_type(
    client, route, content_type
):
    token, family, member = await _ctx(client, "canonical-content-type@example.com")
    base = f"/families/{family}/measurements"
    endpoint = base
    method = client.post
    body = {**_body(member), "canonical_value": FORGED}
    if route == "patch":
        created = await client.post(base, headers=_auth(token), json=_body(member))
        assert created.status_code == 201, created.text
        endpoint = f"{base}/{created.json()['id']}"
        method = client.patch
    elif route.startswith("v1"):
        token = await _mint(client, token, ["measurements:read", "measurements:write"])
        endpoint = "/api/v1/measurements"
    elif route.startswith("import"):
        endpoint += f"/{route}"
    if route.endswith("batch"):
        endpoint += "/batch"
        body = {"measurements": [body]}
    headers = _auth(token)
    if content_type:
        headers["Content-Type"] = content_type
    before = await _snapshot(family)
    response = await method(endpoint, headers=headers, content=json.dumps(body))
    if route in {"import", "import/preview"} and content_type in {
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=not-the-body-boundary",
    }:
        # FastAPI parses declared forms before dependencies; malformed forms never reach
        # the JSON refusal. Valid form fields are covered by the multipart regressions.
        expected_status = 400 if content_type.startswith("multipart/") else 422
        assert response.status_code == expected_status, response.text
        assert "server_derived_field" not in response.text
        assert FORGED not in response.text
    else:
        _assert_refusal(response)
    assert await _snapshot(family) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["import/commit", "batch", "v1-batch"])
@pytest.mark.parametrize(
    "content_type",
    [
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=not-the-body-boundary",
        "text/plain",
        None,
    ],
)
@pytest.mark.parametrize("shape", ["object", "nested", "array"])
async def test_raw_json_canonical_preflight_precedes_commit_and_batch(
    client, route, content_type, shape
):
    token, family, member = await _ctx(client, "canonical-raw-json@example.com")
    base = f"/families/{family}/measurements"
    if route == "import/commit":
        preview = await client.post(
            base + "/import/preview",
            headers=_auth(token),
            data={"member_id": member},
            files={
                "file": (
                    "readings.csv",
                    b"metric,value,unit,date\nblood_glucose,90.091,mg/dL,2026-09-01T08:15:00Z\n",
                    "text/csv",
                )
            },
        )
        assert preview.status_code == 201, preview.text
        endpoint = f"{base}/import/{preview.json()['run_id']}/commit"
    else:
        endpoint = base + "/batch?report_rejections=true"
        if route == "v1-batch":
            token = await _mint(client, token, ["measurements:read", "measurements:write"])
            endpoint = "/api/v1/measurements/batch?report_rejections=true"
    forged = {**_body(member), "CANONICAL_value": FORGED}
    if shape == "object":
        body = {"measurements": [_body(member)], "CANONICAL_value": FORGED}
    elif shape == "nested":
        body = {"measurements": [_body(member), {"extra": [forged]}]}
    else:
        body = [_body(member), forged]
    headers = _auth(token)
    if content_type:
        headers["Content-Type"] = content_type
    before = await _snapshot(family)
    _assert_refusal(await client.post(endpoint, headers=headers, content=json.dumps(body)))
    assert await _snapshot(family) == before
    # The preflight must leave both staged commits and ordinary batches usable.
    clean = {} if route == "import/commit" else {"json": {"measurements": [_body(member)]}}
    response = await client.post(endpoint, headers=_auth(token), **clean)
    assert response.status_code == (200 if route == "import/commit" else 201), response.text
    assert len((await _snapshot(family))[0]) == 1


@pytest.mark.parametrize("path", ["/measurements", "/measurements/batch"])
def test_public_measurement_422_declares_actual_envelopes(path):
    from app.api.v1 import api_v1

    spec = api_v1.openapi()
    response = spec["paths"][path]["post"]["responses"]["422"]
    assert response["description"] == "Measurement entry refused or invalid fields"
    schema = response["content"]["application/json"]["schema"]
    assert schema["anyOf"] == [
        {"$ref": "#/components/schemas/PublicMeasurementRefusalResponse"},
        {"$ref": "#/components/schemas/PublicMeasurementValidationResponse"},
    ]
    models = spec["components"]["schemas"]
    refusal = models["PublicMeasurementRefusalResponse"]["properties"]
    assert refusal["error"]["$ref"] == "#/components/schemas/PublicMeasurementRefusalOut"
    assert refusal["detail"]["anyOf"] == [
        {"$ref": "#/components/schemas/MeasurementRefusalOut"},
        {"$ref": "#/components/schemas/MeasurementServerDerivedFieldOut"},
    ]
    validation = models["PublicMeasurementValidationResponse"]
    assert validation["properties"]["error"]["$ref"] == (
        "#/components/schemas/PublicMeasurementValidationOut"
    )
    assert "detail" not in validation["properties"]


@pytest.mark.asyncio
async def test_public_measurement_error_models_decode_live_responses(client):
    from app.schemas.measurement_reference import (
        PublicMeasurementRefusalResponse,
        PublicMeasurementValidationResponse,
    )

    token, _, member = await _ctx(client, "canonical-public-errors@example.com")
    token = await _mint(client, token, ["measurements:read", "measurements:write"])
    for suffix, body, code in (
        ("", {}, "validation_error"),
        ("/batch", {"measurements": "invalid"}, "validation_error"),
        ("", {**_body(member), "unit": "cups"}, "measurement_unit_unsupported"),
        ("", {**_body(member), "value": -1}, "measurement_value_out_of_bounds"),
        ("", {**_body(member), "canonical_value": FORGED}, "server_derived_field"),
        ("/batch", {"measurements": [], "canonical_value": FORGED}, "server_derived_field"),
    ):
        response = await client.post(
            "/api/v1/measurements" + suffix, headers=_auth(token), json=body
        )
        assert response.status_code == 422, response.text
        model = (
            PublicMeasurementValidationResponse
            if code == "validation_error"
            else PublicMeasurementRefusalResponse
        )
        decoded = model.model_validate(response.json())
        assert decoded.error.code == code
        assert FORGED not in response.text


def test_output_is_nullable_described_and_requests_have_no_canonical_properties():
    models = app.openapi()["components"]["schemas"]
    properties = models["MeasurementOut"]["properties"]
    assert CANONICAL <= properties.keys()
    assert not CANONICAL & set(models["MeasurementOut"].get("required", []))
    for key in CANONICAL:
        assert MeasurementOut.model_fields[key].default is None
        assert properties[key]["description"]
        assert {"type": "null"} in properties[key]["anyOf"]
    for model in ("MeasurementCreate", "MeasurementUpdate"):
        assert not any(k.startswith("canonical_") for k in models[model]["properties"])
    legacy = {
        **_body(str(uuid.uuid4())),
        "id": str(uuid.uuid4()),
        "custom_metric": None,
        "value2": None,
        "notes": None,
        "source": "manual",
    }
    out = MeasurementOut.model_validate(legacy)
    assert all(out.model_dump()[key] is None for key in CANONICAL)
    for method, path in (
        ("post", "/families/{family_id}/measurements"),
        ("patch", "/families/{family_id}/measurements/{measurement_id}"),
    ):
        assert app.openapi()["paths"][path][method]["responses"]["422"]["description"] == (
            "Measurement refused or failed validation"
        )


async def _snapshot(family):
    async with db.SessionLocal() as session:
        return [
            list(
                (
                    await session.execute(
                        select(model.__table__)
                        .where(model.family_id == uuid.UUID(family))
                        .order_by(model.id)
                    )
                ).all()
            )
            for model in (Measurement, MeasurementChunk)
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", SUPPLIED)
async def test_http_refusals_leave_raw_and_packed_storage_unchanged(client, caplog, key):
    token, family, member = await _ctx(client, "canonical-contract@example.com")
    base = f"/families/{family}/measurements"
    await _seed_device_days(client, token, family, member, days=[_day(45)])
    await _compact(family)
    packed = (await _fetch_all(client, token, family, member))[0]
    created = await client.post(base, json=_body(member), headers=_auth(token))
    assert created.status_code == 201, created.text
    before = await _snapshot(family)
    forged = {key: FORGED, "value": 100}
    responses = [await client.post(base, json={**_body(member), **forged}, headers=_auth(token))]
    for reading_id in (created.json()["id"], packed["id"]):
        responses.append(
            await client.patch(f"{base}/{reading_id}", json=forged, headers=_auth(token))
        )
    pat = await _mint(client, token, ["measurements:read", "measurements:write"])
    responses.append(
        await client.post(
            "/api/v1/measurements", json={**_body(member), **forged}, headers=_auth(pat)
        )
    )
    for response in responses:
        _assert_refusal(response)
    for batch_base, auth in ((base, token), ("/api/v1/measurements", pat)):
        response = await client.post(
            f"{batch_base}/batch?report_rejections=true",
            headers=_auth(auth),
            json={"measurements": [{**_body(member), **forged}]},
        )
        _assert_refusal(response)
    assert await _snapshot(family) == before
    assert FORGED not in caplog.text
    # A refused old-client write must leave its session usable.
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("public", [False, True])
async def test_old_client_and_idempotent_replay_cannot_authorize_canonical_payload(
    client, fake_redis, public
):
    token, family, member = await _ctx(client, "canonical-replay@example.com")
    endpoint = f"/families/{family}/measurements"
    if public:
        token = await _mint(client, token, ["measurements:read", "measurements:write"])
        endpoint = "/api/v1/measurements"
    headers = {**_auth(token), "Idempotency-Key": str(uuid.uuid4())}
    # Other legacy extra fields remain ignored.
    body = {**_body(member), "old_client_extra": "ignored"}
    first = await client.post(endpoint, json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert all(first.json()[key] is None for key in CANONICAL)
    before = await _snapshot(family)
    refusal = await client.post(endpoint, json={**body, "canonical_value": FORGED}, headers=headers)
    _assert_refusal(refusal)
    replay = await client.post(endpoint, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["idempotent_replay"] is True
    assert not CANONICAL & replay.json().keys()
    # An explicit window: the reading's fixed date must not age out of the 90-day default.
    read = await client.get(
        endpoint, headers=_auth(token), params={"member_id": member, "start": "2026-08-01"}
    )
    assert read.status_code == 200, read.text
    assert read.json()[0]["canonical_value"] == 5
    assert read.json()[0]["canonical_status"] == "ready"
    assert await _snapshot(family) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("public", [False, True])
@pytest.mark.parametrize(
    "mode",
    [
        "",
        "?report_rejections=true",
        "?report_skipped_cloud=true",
        "?report_rejections=true&report_skipped_cloud=true",
    ],
)
@pytest.mark.parametrize("location", ["envelope", "item", "nested"])
async def test_canonical_batch_refuses_whole_request_before_replay(
    client, fake_redis, public, mode, location
):
    token, family, member = await _ctx(client, "canonical-batch@example.com")
    endpoint = f"/families/{family}/measurements/batch"
    if public:
        token = await _mint(client, token, ["measurements:read", "measurements:write"])
        endpoint = "/api/v1/measurements/batch"
    headers = {**_auth(token), "Idempotency-Key": "canonical-batch"}
    clean = {"measurements": [_body(member)]}
    first = await client.post(endpoint + mode, json=clean, headers=headers)
    assert first.status_code == 201, first.text
    before = await _snapshot(family)
    forged = {**_body(member), "measured_at": "2026-09-02T08:15:00Z"}
    body = {"measurements": [forged, {**forged, "measured_at": "2026-09-03T08:15:00Z"}]}
    if location == "envelope":
        body["canonical_value"] = FORGED
    elif location == "item":
        body["measurements"][1]["canonical_value"] = FORGED
    else:
        body["measurements"][1]["legacy_extra"] = [{"canonical_future_field": FORGED}]
    for idem_key in ("canonical-batch", "canonical-batch-new", "canonical-batch-new"):
        response = await client.post(
            endpoint + mode, json=body, headers={**headers, "Idempotency-Key": idem_key}
        )
        _assert_refusal(response)
        assert await _snapshot(family) == before
    if public:
        replay = await client.post(endpoint + mode, json=clean, headers=headers)
        assert replay.status_code == 201, replay.text
        assert replay.json()["idempotent_replay"] is True
        assert len(replay.json()["ids"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["import", "import/preview", "import/commit"])
@pytest.mark.parametrize("declared_length", ["over", "over-with-overhead", None, "invalid", "1"])
# The preflight body cap is the file cap plus the same 1 MiB multipart-envelope allowance
# reject_oversized_body and the body-cap middleware give: "over" (cap + 1) is streamed and
# refused once the envelope allowance is spent; "over-with-overhead" is refused unread.
async def test_import_preflight_caps_body_before_reading_or_parsing(
    client, monkeypatch, endpoint, declared_length
):
    from app import main
    from app.api import measurement

    token, family, _ = await _ctx(client, "canonical-body-cap@example.com")
    settings = measurement.get_settings().model_copy(update={"max_upload_mb": 1})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(measurement, "get_settings", lambda: settings)
    cap = 1 << 20
    chunk_size = cap // 4
    reads = 0
    sent = []
    headers = [
        (b"authorization", f"Bearer {token}".encode()),
        (b"content-type", b"multipart/form-data; boundary=upload"),
    ]
    if declared_length is not None:
        length = {"over": str(cap + 1), "over-with-overhead": str(2 * cap + 1)}.get(
            declared_length, declared_length
        )
        headers.append((b"content-length", length.encode()))

    async def receive():
        nonlocal reads
        reads += 1
        assert reads <= 9, "preflight consumed more than the body cap plus one chunk"
        prefix = (
            b'--upload\r\nContent-Disposition: form-data; name="file"; filename="readings.csv"'
            b"\r\nContent-Type: text/csv\r\n\r\n"
            if reads == 1
            else b""
        )
        body = prefix + b"x" * (chunk_size - len(prefix))
        return {"type": "http.request", "body": body, "more_body": True}

    async def send(message):
        sent.append(message)

    if endpoint == "import/commit":
        endpoint = f"import/{uuid.uuid4()}/commit"
    path = f"/families/{family}/measurements/{endpoint}"
    await app(
        {
            "type": "http",
            "http_version": "1.1",
            "scheme": "http",
            "method": "POST",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 1234),
            "server": ("test", 80),
        },
        receive,
        send,
    )
    assert sent[0]["status"] == 413
    declared_over = declared_length == "over-with-overhead"
    assert reads == (0 if declared_over else 9)
    assert json.loads(b"".join(message.get("body", b"") for message in sent)) == {
        "detail": (
            {
                "code": "input_limit_exceeded",
                "message": "We could not read this file safely. Try a supported format or a smaller file.",
            }
            if not endpoint.endswith("/commit")
            else (
                "upload exceeds the size limit"
                if declared_over
                else "file exceeds the upload size limit"
            )
        )
    }
    assert await _snapshot(family) == [[], []]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["import", "import/preview"])
async def test_import_file_at_the_size_limit_is_accepted(client, monkeypatch, endpoint):
    """The multipart envelope must not push a file AT the published limit over it."""
    from app import main
    from app.api import measurement

    token, family, member = await _ctx(client, "canonical-at-limit@example.com")
    settings = measurement.get_settings().model_copy(update={"max_upload_mb": 1})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(measurement, "get_settings", lambda: settings)
    head = b"metric,value,unit,date\nblood_glucose,90,mg/dL,2026-09-01T08:15:00Z\n"
    data = head + b"\n" * ((1 << 20) - len(head))
    response = await client.post(
        f"/families/{family}/measurements/{endpoint}",
        headers=_auth(token),
        data={"member_id": member},
        files={"file": ("readings.csv", data, "text/csv")},
    )
    assert response.status_code == 201, response.text
    assert response.json()["staged" if endpoint == "import/preview" else "created"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["import", "import/preview"])
async def test_multipart_csv_import_skips_json_decoder(client, monkeypatch, endpoint):
    from starlette.requests import Request

    token, family, member = await _ctx(client, "canonical-csv-no-json@example.com")

    async def must_not_decode_json(self):
        pytest.fail("a multipart CSV upload must never enter the JSON decoder")

    monkeypatch.setattr(Request, "json", must_not_decode_json)
    base = f"/families/{family}/measurements"
    response = await client.post(
        f"{base}/{endpoint}",
        headers=_auth(token),
        data={"member_id": member},
        files={
            "file": (
                "readings.csv",
                b"metric,value,unit,date\nblood_glucose,90.091,mg/dL,2026-09-01T08:15:00Z\n",
                "text/csv",
            )
        },
    )
    assert response.status_code == 201, response.text
    if endpoint == "import/preview":
        assert response.json()["staged"] == 1
        response = await client.post(
            f"{base}/import/{response.json()['run_id']}/commit", headers=_auth(token)
        )
        assert response.status_code == 200, response.text
    assert response.json()["created"] == 1
    assert len((await _snapshot(family))[0]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["import", "import/preview"])
@pytest.mark.parametrize("key", ["canonical_value", "canonical_future_field", "CANONICAL_Weight"])
@pytest.mark.parametrize("valid_form", [False, True])
async def test_import_refuses_canonical_form_fields_before_reading_file(
    client, monkeypatch, endpoint, key, valid_form
):
    token, family, member = await _ctx(client, "canonical-form@example.com")

    async def must_not_read(*args, **kwargs):
        pytest.fail("canonical form fields must be refused before reading the file")

    monkeypatch.setattr("app.api.measurement.read_capped", must_not_read)
    response = await client.post(
        f"/families/{family}/measurements/{endpoint}",
        headers=_auth(token),
        data={"member_id": member if valid_form else "invalid-member-id", key: FORGED},
        files={"file": ("readings.csv", b"invalid file", "text/csv")},
    )
    _assert_refusal(response)
    assert await _snapshot(family) == [[], []]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["import", "import/preview"])
async def test_import_canonical_refusal_closes_uploaded_file(client, monkeypatch, endpoint):
    from starlette.datastructures import UploadFile

    from app.api import measurement

    token, family, member = await _ctx(client, "canonical-form-close@example.com")
    uploads = []
    original = measurement.reject_measurement_canonical_fields

    def inspect_fields(body):
        if isinstance(body, dict):
            uploads.extend(value for value in body.values() if isinstance(value, UploadFile))
        return original(body)

    monkeypatch.setattr(measurement, "reject_measurement_canonical_fields", inspect_fields)
    response = await client.post(
        f"/families/{family}/measurements/{endpoint}",
        headers=_auth(token),
        data={"member_id": member, "canonical_value": FORGED},
        files={"file": ("readings.csv", b"unread file", "text/csv")},
    )
    _assert_refusal(response)
    assert uploads
    assert all(upload.file.closed for upload in uploads)
    assert await _snapshot(family) == [[], []]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["import", "import/preview"])
@pytest.mark.parametrize(
    "format,filename,data,entered,canonical,unit",
    [
        (
            "csv",
            "readings.csv",
            b"metric,value,unit,date,canonical_value,canonical_unit,canonical_calories,CANONICAL_Weight\n"
            b"blood_glucose,90.091,mg/dL,2026-09-01T08:15:00Z,999,cups,999,999\n",
            90.091,
            5,
            "mmol/L",
        ),
        (
            "apple_health",
            "export.xml",
            b'<?xml version="1.0"?><HealthData>'
            b'<Record type="HKQuantityTypeIdentifierBloodGlucose" unit="mg/dL" '
            b'startDate="2026-09-01 08:15:00 +0000" value="90.091" canonical_value="999" '
            b'canonical_unit="cups" canonical_calories="999" CANONICAL_Weight="999"/>'
            b"</HealthData>",
            90.091,
            5,
            "mmol/L",
        ),
        (
            "google_fit",
            "daily.csv",
            b"Date,Average weight (kg),canonical_value,canonical_unit,canonical_calories,"
            b"CANONICAL_Weight,CANONICAL_Average weight (kg),canonical_step count\n"
            b"2026-09-01,81.2,999,cups,999,999,999,999\n",
            81.2,
            81.2,
            "kg",
        ),
        (
            "libreview",
            "glucose.csv",
            b"Device Timestamp,Historic Glucose mg/dL,canonical_value,canonical_unit,"
            b"canonical_calories,CANONICAL_Weight,CANONICAL_Historic Glucose mmol/L\n"
            b"09-01-2026 08:15,90.091,999,cups,999,999,999\n",
            90.091,
            5,
            "mmol/L",
        ),
        (
            "dexcom",
            "glucose.csv",
            b"Timestamp (YYYY-MM-DDThh:mm:ss),Glucose Value (mg/dL),canonical_value,"
            b"canonical_unit,canonical_calories,CANONICAL_Weight,CANONICAL_Glucose Value (mmol/L)\n"
            b"2026-09-01T08:15:00,90.091,999,cups,999,999,999\n",
            90.091,
            5,
            "mmol/L",
        ),
        (
            "fitbit",
            "weight.json",
            b'[{"date":"2026-09-01","time":"08:15:00",'
            b'"weight":81.2,"canonical_value":999,"canonical_unit":"cups",'
            b'"canonical_calories":999,"CANONICAL_Weight":999,'
            b'"extra":[{"canonical_value":999,"CANONICAL_Weight":999}]}]',
            81.2,
            81.2,
            "kg",
        ),
        (
            "garmin",
            "weight.csv",
            b"Time,Weight,canonical_value,canonical_unit,canonical_calories,CANONICAL_Weight\n"
            b"2026-09-01,81.2 kg,999,cups,999,999 kg\n",
            81.2,
            81.2,
            "kg",
        ),
    ],
)
async def test_importers_ignore_file_canonical_fields(
    client, endpoint, format, filename, data, entered, canonical, unit
):
    token, family, member = await _ctx(client, "canonical-file-data@example.com")
    response = await client.post(
        f"/families/{family}/measurements/{endpoint}",
        headers=_auth(token),
        data={"member_id": member, "fmt" if endpoint == "import" else "format": format},
        files={"file": (filename, data, "application/octet-stream")},
    )
    assert response.status_code == 201, response.text
    if endpoint == "import/preview":
        assert response.json()["staged"] == 1
        assert response.json()["skipped"] == 0
        assert await _snapshot(family) == [[], []]
        response = await client.post(
            f"/families/{family}/measurements/import/{response.json()['run_id']}/commit",
            headers=_auth(token),
        )
        assert response.status_code == 200, response.text
    assert response.json()["created"] == 1
    assert response.json()["skipped"] == 0
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(family))
            )
        )
        assert len(rows) == 1
        row = rows[0]
        assert row.metric_type.value == (
            "weight" if format in {"google_fit", "fitbit", "garmin"} else "blood_glucose"
        )
        assert row.canonical_status == "ready"
        assert row.canonical_unit == unit
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="canonical file test"
        ) as cipher:
            assert (
                json.loads(
                    cipher.decrypt_str(
                        row.value_ciphertext, context=row.aad_context("value_ciphertext")
                    )
                )["value"]
                == entered
            )
            assert json.loads(
                cipher.decrypt_str(
                    row.canonical_value_ciphertext,
                    context=row.canonical_aad_context("canonical_value_ciphertext"),
                )
            ) == {"value": pytest.approx(canonical), "value2": None}


@pytest.mark.parametrize(
    "header", ["canonical_calories", "CANONICAL_Average weight (kg)", "CANONICAL_Device Timestamp"]
)
def test_import_format_detection_ignores_canonical_headers(header):
    from app.services.health_import import detect_format

    data = (
        f"metric,value,unit,date,{header}\nblood_glucose,90.091,mg/dL,2026-09-01T08:15:00Z,999\n"
    ).encode()
    guess = detect_format(data, "readings.csv")
    assert (guess.format, guess.detection) == ("csv", "unknown")


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding", ["form", "multipart", "json", "no-content-type", "text/plain"])
async def test_import_commit_refuses_canonical_body_before_writing(client, encoding):
    token, family, member = await _ctx(client, "canonical-commit@example.com")
    base = f"/families/{family}/measurements/import"
    preview = await client.post(
        base + "/preview",
        headers=_auth(token),
        data={"member_id": member},
        files={
            "file": (
                "readings.csv",
                b"metric,value,unit,date\nblood_glucose,90.091,mg/dL,2026-09-01T08:15:00Z\n",
                "text/csv",
            )
        },
    )
    assert preview.status_code == 201, preview.text
    endpoint = f"{base}/{preview.json()['run_id']}/commit"
    if encoding == "json":
        kwargs = {"json": {"extra": [{"canonical_value": FORGED}]}}
    elif encoding in {"no-content-type", "text/plain"}:
        kwargs = {"content": json.dumps({"extra": [{"canonical_value": FORGED}]})}
        if encoding == "text/plain":
            kwargs["headers"] = {**_auth(token), "Content-Type": encoding}
    elif encoding == "multipart":
        kwargs = {"files": {"canonical_value": (None, FORGED)}}
    else:
        kwargs = {"data": {"canonical_value": FORGED}}
    kwargs.setdefault("headers", _auth(token))
    _assert_refusal(await client.post(endpoint, **kwargs))
    assert await _snapshot(family) == [[], []]
    # Refusal leaves the staged run usable, rather than consuming or failing it.
    committed = await client.post(endpoint, headers=_auth(token))
    assert committed.status_code == 200, committed.text
    assert committed.json()["created"] == 1
    _assert_refusal(await client.post(endpoint, **kwargs))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content_type,expected_status",
    [
        (None, 200),
        ("text/plain", 200),
        ("application/x-www-form-urlencoded", 200),
        ("multipart/form-data; boundary=not-the-body-boundary", 400),
    ],
)
async def test_import_commit_preserves_non_json_body_behavior(
    client, content_type, expected_status
):
    token, family, member = await _ctx(client, "canonical-opaque-body@example.com")
    base = f"/families/{family}/measurements/import"
    preview = await client.post(
        base + "/preview",
        headers=_auth(token),
        data={"member_id": member},
        files={
            "file": (
                "readings.csv",
                b"metric,value,unit,date\nblood_glucose,90.091,mg/dL,2026-09-01T08:15:00Z\n",
                "text/csv",
            )
        },
    )
    assert preview.status_code == 201, preview.text
    headers = _auth(token)
    if content_type:
        headers["Content-Type"] = content_type
    endpoint = f"{base}/{preview.json()['run_id']}/commit"
    response = await client.post(endpoint, headers=headers, content=b"not JSON or a multipart form")
    assert response.status_code == expected_status, response.text
    if expected_status == 400:
        assert await _snapshot(family) == [[], []]
        response = await client.post(endpoint, headers=_auth(token))
        assert response.status_code == 200, response.text
    assert response.json()["created"] == 1
    assert len((await _snapshot(family))[0]) == 1


@pytest.mark.asyncio
async def test_previous_summary_request_without_bands_remains_200(client):
    from tests.hub_helpers import accept_range
    from tests.test_clinical_correctness import CLINICAL_BOUNDS, seed_clinical_readings
    from tests.test_measurement_summary import _ctx as summary_ctx

    token, fid, member = await summary_ctx(client, "old-summary@example.com")
    await seed_clinical_readings(client, token, fid, member)
    # Ranges are the person's own: without one the summary has no bands (see test_no_range_no_verdict).
    r = await client.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={"member_id": member, **CLINICAL_BOUNDS},
    )
    assert r.status_code == 200, r.text
    assert r.json()[0]["bands"] == []
    await accept_range(client, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=7.8)
    r = await client.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={"member_id": member, **CLINICAL_BOUNDS},
    )
    assert r.status_code == 200, r.text
    summary = r.json()[0]
    assert (summary["n"], summary["mean"]) == (5, 7.58)
    # The summary supplies the resolved target even without a legacy threshold request.
    assert [(b["lo"], b["hi"]) for b in summary["bands"]] == [(None, 3.9), (3.9, 7.8), (7.8, None)]


@pytest.mark.asyncio
async def test_previous_band_request_gets_typed_non_auth_refusal(client):
    from tests.test_clinical_correctness import CLINICAL_BOUNDS
    from tests.test_measurement_summary import _ctx as summary_ctx

    token, fid, member = await summary_ctx(client, "old-bands@example.com")
    r = await client.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={
            "member_id": member,
            "metric_type": "blood_glucose",
            "bands": "70,180",
            **CLINICAL_BOUNDS,
        },
    )
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "measurement_threshold_unit_invalid"
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_previous_numeric_shape_rejects_explicit_unavailable_aggregates(client):
    from pydantic import BaseModel

    from tests.test_measurement_canonical_consumers import seed_archival
    from tests.test_measurement_summary import _ctx as summary_ctx

    class OldSummary(BaseModel):
        n: int
        mean: float
        min: float
        max: float

    token, fid, member = await summary_ctx(client, "old-numeric@example.com")
    await seed_archival(fid, member)
    r = await client.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={
            "member_id": member,
            "start": "2026-10-02T00:00:00Z",
            "end": "2026-10-04T00:00:00Z",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()[0]
    assert body["unavailable_reason"] == "no_convertible_values" and body["mean"] is None
    with pytest.raises(ValidationError):
        OldSummary.model_validate(body)


@pytest.mark.asyncio
async def test_previous_measurement_shape_preserves_originals(client, fake_redis, monkeypatch):
    import datetime
    from types import SimpleNamespace

    from tests.test_measurement_summary import _ctx as summary_ctx

    token, fid, member = await summary_ctx(client, "old-shape@example.com")
    body = {**_body(member), "notes": "meter"}
    created = await client.post(f"/families/{fid}/measurements", headers=_auth(token), json=body)
    assert created.status_code == 201, created.text

    class Fixed(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 16, 9, 1, tzinfo=datetime.UTC)

    proxy = SimpleNamespace(
        **{name: getattr(datetime, name) for name in dir(datetime) if not name.startswith("__")}
    )
    proxy.datetime = Fixed
    monkeypatch.setattr("app.services.measurement.datetime", proxy)
    before = await _snapshot(fid)
    listed = await client.get(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        params={
            "member_id": member,
            "start": "2026-09-01T00:00:00Z",
            "end": "2026-09-02T00:00:00Z",
        },
    )
    pat = await _mint(client, token, ["measurements:read"])
    latest = await client.get(
        "/api/v1/measurements/latest",
        headers=_auth(pat),
        params={"member_id": member, "active_days": 365},
    )
    for response in (listed, latest):
        assert response.status_code == 200, response.text
        out = response.json()[0]
        assert (out["value"], out["unit"], out["notes"], out["value2"]) == (
            90.091,
            "mg/dL",
            "meter",
            None,
        )
        assert (
            out["canonical_value"],
            out["canonical_unit"],
            out["canonical_status"],
            out["canonical_version"],
        ) == (5, "mmol/L", "ready", 1)
        assert out["id"] == created.json()["id"]
    assert await _snapshot(fid) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("custom", [False, True])
async def test_previous_numeric_bucket_decoder_refuses_unavailable_daily(client, custom):
    from pydantic import BaseModel

    from app.models.measurement import MeasurementDailyRollup, MeasurementRollupState, MetricType
    from app.security.principal import Principal
    from app.services.measurement import backfill_rollups
    from tests.test_measurement_canonical_consumers import seed_archival
    from tests.test_measurement_summary import _ctx as summary_ctx

    class OldBucket(BaseModel):
        count: int
        mean: float
        min: float
        max: float
        total: float

    token, fid, member = await summary_ctx(client, "old-bucket@example.com")
    async with db.SessionLocal() as session:
        conn = await session.connection()
        await conn.run_sync(lambda c: MeasurementDailyRollup.__table__.create(c, checkfirst=True))
        await conn.run_sync(lambda c: MeasurementRollupState.__table__.create(c, checkfirst=True))
        await session.commit()
    if custom:
        for unit, value in [("cups", 2), ("scoops", 3)]:
            await seed_archival(
                fid, member, metric=MetricType.other, custom="Scoops", unit=unit, value=value
            )
    else:
        await seed_archival(fid, member)
    async with db.SessionLocal() as session:
        await backfill_rollups(session, uuid.UUID(fid), Principal.worker("test"))
    response = await client.get(
        f"/families/{fid}/measurements/daily",
        headers=_auth(token),
        params={"member_id": member, "start": "2026-10-03", "end": "2026-10-03"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["coverage"]["complete"]
    if custom:
        # A mixed custom day is one numeric row per scale, which a
        # numeric decoder reads safely: neither scale is a mean of the other.
        days = response.json()["days"]
        assert [(d["unit"], d["mean"], d["n_total"]) for d in days] == [
            ("cups", 2, 1),
            ("scoops", 3, 1),
        ]
        for d in days:
            OldBucket.model_validate(d)
        return
    body = response.json()["days"][0]
    assert body["unavailable_reason"] == "no_convertible_values"
    assert body["n_total"] == 1
    assert body["excluded_unconvertible"] == 1
    assert body["mean"] is None and body["total"] is None
    with pytest.raises(ValidationError):
        OldBucket.model_validate(body)
