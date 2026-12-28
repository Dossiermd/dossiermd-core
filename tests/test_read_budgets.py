"""Read and write budgets: catalogue typeahead, new clinical text,
measurement read caps, history pages and reminder batches."""

from __future__ import annotations

import pytest

from tests.edition import extension_tests, hosted
from tests.read_budget_cases import CATALOGUE_KINDS, CatalogueCase

# --- Catalogue typeahead ----------------------------------------------------------


@pytest.fixture(params=CATALOGUE_KINDS)
async def catalogue_case(request, db_session):
    case = CatalogueCase(db_session, request.param)
    await case.seed()
    return case


@pytest.mark.parametrize("query", ["", "a", "mi", "%", "__", "\\", "é水", "İİ"])
async def test_short_catalogue_search_never_ranks_imports(catalogue_case, query):
    answer = await catalogue_case.search(query)
    assert answer.scope_header == "suggestions"
    assert not answer.imported_ids
    assert answer.rank_input_has_sql_limits
    assert answer.other_family_ids == []


@pytest.mark.parametrize("query", ["a%b", "a_b", "a\\b", "milk", "100%"])
async def test_full_catalogue_search_is_literal(catalogue_case, query):
    answer = await catalogue_case.search(query)
    assert answer.scope_header == "full"
    assert answer.result_names
    assert all(query in name.lower() for name in answer.result_names)
    assert answer.every_like_has_escape
    assert answer.other_family_ids == []


async def test_short_wildcards_are_literal_not_match_all(catalogue_case):
    # "%" alone used to be LIKE '%%%' — every row. Now it finds only names holding "%".
    answer = await catalogue_case.search("%")
    assert answer.result_names
    assert all("%" in name for name in answer.result_names)
    answer = await catalogue_case.search("__")
    assert answer.result_names == []


async def test_full_search_still_reaches_imports(catalogue_case):
    answer = await catalogue_case.search("imported milk 0999")
    assert answer.imported_ids


def test_short_rule_counts_characters_before_folding():
    from app.services.catalogue_budget import catalogue_is_short, literal_catalogue_query

    # "İ" lower-cases to two code points; the rule is decided on the raw stripped query.
    assert catalogue_is_short("İİ")
    assert catalogue_is_short("  ab  ")
    assert not catalogue_is_short("abc")
    assert not catalogue_is_short("%%%")
    assert literal_catalogue_query(" A\\%_ ") == ("a\\%_", "a\\\\\\%\\_")


async def _token(client):
    from tests.test_nutrition import _ctx

    return await _ctx(client, "catalogue@example.com")


@pytest.mark.parametrize(
    ("path", "short_scope"),
    [
        ("food-catalog", "suggestions"),
        ("supplement-catalog", "suggestions"),
        ("exercise-catalog", "suggestions"),
    ],
)
async def test_catalogue_scope_header(client, path, short_scope):
    token, unit, _ = await _token(client)
    headers = {"Authorization": f"Bearer {token}"}
    short = await client.get(f"/families/{unit}/{path}", params={"q": "mi"}, headers=headers)
    assert short.status_code == 200
    assert short.headers["x-catalogue-scope"] == short_scope
    full = await client.get(f"/families/{unit}/{path}", params={"q": "milk"}, headers=headers)
    assert full.status_code == 200
    assert full.headers["x-catalogue-scope"] == "full"


async def test_catalogue_busy_is_a_typed_503(client, monkeypatch):
    from app.services import catalogue_budget, nutrition

    async def busy(*args, **kwargs):
        raise catalogue_budget.CatalogueBusy()

    monkeypatch.setattr(nutrition, "search_catalog", busy)
    import app.api.nutrition as api

    monkeypatch.setattr(api, "search_catalog", busy)
    token, unit, _ = await _token(client)
    answer = await client.get(
        f"/families/{unit}/food-catalog",
        params={"q": "milk"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert answer.status_code == 503
    assert answer.headers["retry-after"] == "1"
    assert answer.json() == {
        "detail": {
            "code": "catalogue_busy",
            "message": "The catalogue is busy. Try again in 1 second.",
        }
    }


# --- New clinical text is at most 16 KiB of UTF-8 ---------------------------------

_INVENTORY_REASONS = {
    # Credentials, tokens and auth ceremony fields: bounded by the auth budgets.
    "auth": (
        "password",
        "current_password",
        "token",
        "refresh_token",
        "totp_code",
        "challenge",
        "handle",
        "phrase",
        "confirm",
        "email",
        "name",
        "connection_code",
    ),
}


def _unbounded_request_strings() -> set[str]:
    """Every JSON request-body string (field, list item, map key or value) with no finite
    length, enum, pattern or format — the inventory a new clinical field must not join."""
    from app.main import app

    spec = app.openapi()
    comps = spec["components"]["schemas"]
    seen: set[tuple[str, str]] = set()
    out: set[str] = set()

    def walk(schema: dict, path: str) -> None:
        if "$ref" in schema:
            name = schema["$ref"].split("/")[-1]
            if (name, path) not in seen:
                seen.add((name, path))
                walk(comps[name], name)
            return
        for key in ("anyOf", "oneOf", "allOf"):
            for sub in schema.get(key, []):
                walk(sub, path)
        kind = schema.get("type")
        if kind == "object":
            for prop, sub in schema.get("properties", {}).items():
                walk(sub, f"{path}.{prop}")
            extra = schema.get("additionalProperties")
            if extra:
                names = schema.get("propertyNames")
                if isinstance(names, dict):
                    walk(names, f"{path}.<key>")
                else:
                    out.add(f"{path}.<key>")
                if isinstance(extra, dict):
                    walk(extra, f"{path}.<value>")
        elif kind == "array":
            walk(schema.get("items", {}), f"{path}[]")
        elif kind == "string":
            if any(k in schema for k in ("enum", "const", "pattern", "format", "contentMediaType")):
                return  # validated tokens and uploaded files (binary), not free text
            if schema.get("x-max-utf8-bytes") == 16_384:
                return
            limit = schema.get("maxLength")
            if limit is None or limit > 4_096:  # 4,096 characters ≤ 16 KiB of UTF-8
                out.add(path)

    for ops in spec["paths"].values():
        for op in ops.values():
            for ctype, content in op.get("requestBody", {}).get("content", {}).items():
                # JSON bodies AND multipart/urlencoded Form fields (e.g. a document name).
                if "json" in ctype or "form" in ctype:
                    walk(content.get("schema", {}), "")
    return out


#: Reviewed request strings with no byte budget, each with its disposition. A NEW clinical
#: input that is not ClinicalText (or bounded at ≤ 4,096 characters) fails this inventory.
from tests.read_budget_inventory import REVIEWED_UNBOUNDED as _CORE_UNBOUNDED  # noqa: E402

try:  # the extension reviews its own schemas beside its tests
    REVIEWED_UNBOUNDED = {
        **_CORE_UNBOUNDED,
        **extension_tests("read_budget_inventory").REVIEWED_UNBOUNDED,
    }
except ImportError:
    REVIEWED_UNBOUNDED = dict(_CORE_UNBOUNDED)


def test_request_text_inventory_has_no_unclassified_field():
    found = _unbounded_request_strings()
    unclassified = sorted(found - set(REVIEWED_UNBOUNDED))
    assert unclassified == [], unclassified
    # Stale entries are removed when a field gains a bound. The list also reviews the hosted
    # extension's schemas, so it is only complete in the full edition.
    if hosted():
        assert sorted(set(REVIEWED_UNBOUNDED) - found) == []


@pytest.mark.parametrize("text", ["a" * 16_384, "💊" * 4_096])
def test_clinical_text_accepts_exact_utf8_budget(text):
    from app.services.clinical_text import validate_clinical_text

    assert validate_clinical_text(text) == text


@pytest.mark.parametrize("text", ["a" * 16_385, "💊" * 4_096 + "a"])
def test_clinical_text_rejects_one_byte_over(text):
    from app.services.clinical_text import validate_clinical_text

    with pytest.raises(ValueError, match="16 KiB"):
        validate_clinical_text(text)


def test_clinical_text_counts_a_lone_surrogate_without_crashing():
    from app.services.clinical_text import validate_clinical_text

    assert validate_clinical_text("\ud83d") == "\ud83d"


async def _person(client, email):
    from tests.test_nutrition import _ctx

    token, unit, me = await _ctx(client, email)
    return {"Authorization": f"Bearer {token}"}, unit, me


def _codes(answer) -> set[str]:
    detail = answer.json()["detail"]
    if isinstance(detail, dict):
        return {detail.get("code")}
    return {item.get("type") for item in detail}


async def test_record_new_text_refuses_before_encrypt(client):
    headers, unit, me = await _person(client, "text-record@example.com")
    body = {"member_id": me, "record_type": "note", "title": "t", "body": "💊" * 4_097}
    answer = await client.post(f"/families/{unit}/records", json=body, headers=headers)
    assert answer.status_code == 422
    assert "clinical_text_too_large" in _codes(answer)
    assert "💊" not in answer.text
    rows = await client.get(f"/families/{unit}/records", headers=headers)
    assert rows.json() == []
    body["body"] = "💊" * 4_096
    assert (
        await client.post(f"/families/{unit}/records", json=body, headers=headers)
    ).status_code == 201


async def test_record_details_keys_and_values_are_guarded(client):
    headers, unit, me = await _person(client, "text-details@example.com")
    for details in ({"k" * 16_385: "v"}, {"k": "v" * 16_385}):
        body = {"member_id": me, "record_type": "note", "title": "t", "details": details}
        answer = await client.post(f"/families/{unit}/records", json=body, headers=headers)
        assert answer.status_code == 422
        assert "clinical_text_too_large" in _codes(answer)


@pytest.mark.parametrize("field", ["lot", "provider", "site", "notes"])
@pytest.mark.parametrize("entrance", ["http", "writer"])
async def test_immunization_text_refuses_before_flush(client, field, entrance):
    from sqlalchemy import func, select

    from app.db import get_session
    from app.main import app
    from app.models.immunization import Immunization
    from app.security.principal import Principal
    from app.services.clinical_text import ClinicalTextTooLarge
    from app.services.immunization import create_immunization

    headers, unit, me = await _person(client, f"imm-{field}-{entrance}@example.com")
    for value, ok in (
        ("a" * 16_384, True),
        ("💊" * 4_096, True),
        ("a" * 16_385, False),
        ("💊" * 4_096 + "a", False),
    ):
        if entrance == "http":
            answer = await client.post(
                f"/families/{unit}/immunizations",
                json={"member_id": me, "vaccine_code": "mmr", field: value},
                headers=headers,
            )
            assert answer.status_code == (201 if ok else 422), answer.text[:200]
            if not ok:
                assert "clinical_text_too_large" in _codes(answer)
                assert value not in answer.text
        else:
            override = app.dependency_overrides[get_session]
            async for session in override():
                count = await session.scalar(select(func.count()).select_from(Immunization))
                call = create_immunization(
                    session,
                    family_id=__import__("uuid").UUID(unit),
                    member_id=__import__("uuid").UUID(me),
                    vaccine_code="mmr",
                    dose_number=None,
                    given_on=None,
                    payload={field: value},
                    principal=Principal.worker("test"),
                )
                if ok:
                    await call
                    await session.rollback()
                else:
                    with pytest.raises(ClinicalTextTooLarge):
                        await call
                    assert not session.new
                    after = await session.scalar(select(func.count()).select_from(Immunization))
                    assert after == count
                break


async def test_legacy_oversized_immunization_text_still_reads(client):
    """Output types stay permissive: an old oversized value is returned whole."""
    import json
    import uuid

    from app.db import get_session
    from app.main import app
    from app.models.immunization import Immunization
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    headers, unit, me = await _person(client, "imm-legacy@example.com")
    legacy = {
        "lot": "L" * 20_000,
        "provider": "P" * 20_000,
        "site": "S" * 20_000,
        "notes": "💊" * 9_000,
    }
    override = app.dependency_overrides[get_session]
    async for session in override():
        imm = Immunization(family_id=uuid.UUID(unit), member_id=uuid.UUID(me), vaccine_code="mmr")
        session.add(imm)
        await session.flush()
        async with open_family_cipher(
            session, uuid.UUID(unit), Principal.worker("legacy"), reason="legacy seed"
        ) as cipher:
            imm.payload_ciphertext = cipher.encrypt_str(
                json.dumps(legacy), context=imm.aad_context("payload_ciphertext")
            )
        await session.commit()
        break
    rows = (await client.get(f"/families/{unit}/immunizations", headers=headers)).json()
    assert {k: rows[0][k] for k in legacy} == legacy


@pytest.mark.parametrize(("count", "ok"), [(2_000, True), (2_001, False)])
def test_sleep_stages_input_bound(count, ok):
    import datetime

    from pydantic import ValidationError

    from app.schemas import SleepEntryCreate

    start = datetime.datetime(2026, 10, 16, tzinfo=datetime.UTC)
    stages = [
        {
            "stage": "light",
            "start": start + datetime.timedelta(seconds=i),
            "end": start + datetime.timedelta(seconds=i + 1),
        }
        for i in range(count)
    ]
    payload = {
        "member_id": str(__import__("uuid").uuid4()),
        "night_of": "2026-10-16",
        "stages": stages,
    }
    if ok:
        SleepEntryCreate.model_validate(payload)
    else:
        with pytest.raises(ValidationError):
            SleepEntryCreate.model_validate(payload)


def test_sleep_stage_input_is_a_known_stage_but_output_stays_permissive():
    import datetime

    from pydantic import ValidationError

    from app.schemas import SleepStage, SleepStageIn

    at = datetime.datetime(2026, 10, 16, tzinfo=datetime.UTC)
    with pytest.raises(ValidationError):
        SleepStageIn(stage="nap", start=at, end=at)
    assert SleepStage(stage="nap", start=at, end=at).stage == "nap"


@pytest.mark.parametrize(("length", "ok"), [(60, True), (61, False)])
def test_cycle_symptom_items_are_bounded(length, ok):
    from pydantic import ValidationError

    from app.schemas import CycleLogCreate

    payload = {
        "member_id": str(__import__("uuid").uuid4()),
        "logged_on": "2026-10-16",
        "symptoms": ["s" * length],
    }
    if ok:
        CycleLogCreate.model_validate(payload)
    else:
        with pytest.raises(ValidationError):
            CycleLogCreate.model_validate(payload)


# --- Measurement reads are capped before any decrypt ------------------------------

_RAW_REFUSAL = {
    "code": "raw_window_too_large",
    "message": "Choose a shorter date range or use hourly or daily views to show this data.",
    "max_readings": 100000,
}


async def _measure_ctx(client, email):
    import uuid

    headers, unit, me = await _person(client, email)
    return headers, uuid.UUID(unit), uuid.UUID(me)


async def _raw(client, headers, unit, **params):
    params.setdefault("start", "2025-01-01")
    return await client.get(f"/families/{unit}/measurements", params=params, headers=headers)


@pytest.mark.parametrize("storage", ["rows", "chunks", "mixed", "overlap"])
async def test_over_cap_raw_refuses_before_payload_decrypt(client, storage):
    import datetime

    from tests.read_budget_cases import D2_NOW, seed_chunk, seed_junk_rows

    headers, unit, me = await _measure_ctx(client, f"raw-{storage}@example.com")
    start = D2_NOW - datetime.timedelta(days=100)
    if storage == "rows":
        await seed_junk_rows(unit, me, 100_001)
    elif storage == "chunks":
        await seed_chunk(unit, me, 10, start=start, real=False, count=100_001)
    elif storage == "mixed":
        await seed_junk_rows(unit, me, 50_001)
        await seed_chunk(unit, me, 10, start=start, real=False, count=50_000)
    else:  # rows inside a chunk's window still count once each
        await seed_junk_rows(unit, me, 1, start=start)
        await seed_chunk(unit, me, 10, start=start, real=False, count=100_000)
    for params in ({"max_points": 10}, {}, {"offset": 100_000, "limit": 1}):
        answer = await _raw(client, headers, unit, **params)
        assert answer.status_code == 422, answer.text
        assert answer.json() == {"detail": _RAW_REFUSAL}


async def test_exact_cap_succeeds(client):
    import datetime

    from tests.read_budget_cases import D2_NOW, seed_chunk

    headers, unit, me = await _measure_ctx(client, "raw-exact@example.com")
    await seed_chunk(unit, me, 100_000, start=D2_NOW - datetime.timedelta(days=10))
    answer = await _raw(client, headers, unit, max_points=10)
    assert answer.status_code == 200, answer.text[:300]
    assert 0 < len(answer.json()) <= 20


async def test_forged_low_chunk_count_refuses(client):
    import datetime

    from tests.read_budget_cases import D2_NOW, seed_chunk

    headers, unit, me = await _measure_ctx(client, "raw-forged@example.com")
    await seed_chunk(unit, me, 50, start=D2_NOW - datetime.timedelta(days=3), count=5)
    answer = await _raw(client, headers, unit)
    # The codec's own count check (409 unreadable) or the budget (422) — never an expansion.
    assert (answer.status_code, answer.json()["detail"]["code"]) in {
        (409, "measurement_data_unreadable"),
        (422, "raw_window_too_large"),
    }


async def test_latest_n_is_not_refused_by_older_history(client):
    """A newest-50 probe charges only the chunks it actually needs: 300 older junk chunks
    (150,000 samples) are never charged, fetched or decrypted."""
    import datetime

    from tests.read_budget_cases import D2_NOW, seed_chunk

    headers, unit, me = await _measure_ctx(client, "raw-latest@example.com")
    for day in range(300, 0, -1):
        await seed_chunk(
            unit, me, 2, start=D2_NOW - datetime.timedelta(days=day + 1), real=False, count=500
        )
    await seed_chunk(unit, me, 60, start=D2_NOW - datetime.timedelta(hours=2))
    answer = await client.get(
        f"/families/{unit}/measurements",
        params={"member_id": str(me), "metric_type": "heart_rate", "limit": 50},
        headers=headers,
    )
    assert answer.status_code == 200, answer.text[:300]
    assert len(answer.json()) == 50


async def test_summary_over_cap_keeps_its_own_refusal(client):
    from tests.read_budget_cases import seed_junk_rows

    headers, unit, me = await _measure_ctx(client, "summary-cap@example.com")
    await seed_junk_rows(unit, me, 100_001)
    answer = await client.get(
        f"/families/{unit}/measurements/summary",
        params={"member_id": str(me), "metric_type": "heart_rate", "start": "2025-01-01"},
        headers=headers,
    )
    assert answer.status_code == 422
    assert answer.json()["detail"]["code"] == "measurement_summary_too_large"


async def _key_use_reasons(client, headers, unit) -> dict[str, str]:
    rows = await client.get(
        f"/families/{unit}/audit", params={"action": "key_unwrap", "limit": 500}, headers=headers
    )
    return {row["id"]: row["reason"] for row in rows.json()}


_DEDUP_REFUSAL = {
    "code": "import_dedup_window_too_large",
    "message": (
        "This file spans too much existing history to check for duplicates. "
        "Split it into shorter date ranges and try again."
    ),
    "max_readings": 100000,
}


def _two_row_csv(first, last) -> bytes:
    return (
        "metric,value,unit,date\n"
        f"heart rate,61,bpm,{first.isoformat()}\nheart rate,62,bpm,{last.isoformat()}\n"
    ).encode()


@pytest.mark.parametrize(
    ("path", "form"), [("/measurements/import/preview", "format"), ("/measurements/import", "fmt")]
)
async def test_wide_span_small_import_refuses_complete_dedup(client, monkeypatch, path, form):
    import datetime

    from sqlalchemy import func, select

    import app.db as db
    from app.models.import_run import ImportRun
    from app.models.measurement import Measurement
    from tests.read_budget_cases import D2_NOW, seed_junk_rows
    from tests.test_import_issue_flow import _scripted, _upload

    headers, unit, me = await _measure_ctx(client, f"dedup-{form}@example.com")
    first = D2_NOW - datetime.timedelta(days=730)
    await seed_junk_rows(unit, me, 100_001, start=first, step_seconds=600)
    data = _two_row_csv(first, D2_NOW - datetime.timedelta(days=1))
    _scripted(monkeypatch, str(unit), data)
    token = headers["Authorization"].split(" ", 1)[1]
    before = await _key_use_reasons(client, headers, unit)
    answer = await _upload(client, token, str(unit), str(me), data, path=path, form=form)
    assert answer.status_code == 422, answer.text[:300]
    assert answer.json() == {"detail": _DEDUP_REFUSAL}
    # The refusal drops the import, never the log of the keys it used to look for duplicates.
    after = await _key_use_reasons(client, headers, unit)
    assert len([row for row in after if row not in before]) == 2
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(ImportRun)) == 0
        assert await session.scalar(select(func.count()).select_from(Measurement)) == 100_001


async def test_commit_recheck_refuses_and_keeps_the_run_pending(client, monkeypatch):
    import datetime

    import app.db as db
    from app.models.import_run import ImportRun
    from tests.read_budget_cases import D2_NOW, seed_junk_rows
    from tests.test_import_issue_flow import _commit, _scripted, _upload

    headers, unit, me = await _measure_ctx(client, "dedup-commit@example.com")
    first = D2_NOW - datetime.timedelta(days=730)
    data = _two_row_csv(first, D2_NOW - datetime.timedelta(days=1))
    _scripted(monkeypatch, str(unit), data)
    token = headers["Authorization"].split(" ", 1)[1]
    preview = await _upload(client, token, str(unit), str(me), data)
    assert preview.status_code == 201, preview.text[:300]
    run_id = preview.json()["run_id"]
    from sqlalchemy import select

    run_key = __import__("uuid").UUID(run_id)
    async with db.SessionLocal() as session:
        staged = await session.scalar(
            select(ImportRun.staged_ciphertext).where(ImportRun.id == run_key)
        )
    await seed_junk_rows(unit, me, 100_001, start=first, step_seconds=600)
    before = await _key_use_reasons(client, headers, unit)
    answer = await _commit(client, token, str(unit), run_id)
    assert answer.status_code == 422, answer.text[:300]
    assert answer.json() == {"detail": _DEDUP_REFUSAL}
    after = await _key_use_reasons(client, headers, unit)
    assert len([row for row in after if row not in before]) == 1
    async with db.SessionLocal() as session:
        status, after = (
            await session.execute(
                select(ImportRun.status, ImportRun.staged_ciphertext).where(ImportRun.id == run_key)
            )
        ).one()
        assert status == "pending"
        assert after == staged


# --- Metadata-first keyset history pages ------------------------------------------


async def test_default_history_pages_before_decrypt(client):
    """1,001 logs at ONE instant: the default page is 100, the walk returns every id exactly
    once, and the sentinel row (undecryptable here) is never decrypted."""
    from tests.read_budget_cases import D2_NOW, seed_newborn_logs, walk_history

    headers, unit, me = await _measure_ctx(client, "history-default@example.com")
    ids = await seed_newborn_logs(unit, me, 1_001, at=D2_NOW)
    ordered = sorted(ids, reverse=True)  # (date, id) DESC with every date tied
    sentinel = ids.index(ordered[100])
    # Rewrite the 101st row with junk: decrypting it would fail the request.
    import app.db as db
    from app.models.newborn import NewbornLog

    async with db.SessionLocal() as session:
        row = await session.get(NewbornLog, ordered[100])
        row.payload_ciphertext = b"junk-ciphertext-xx"
        await session.commit()
    path = f"/families/{unit}/newborn-logs"
    first = await client.get(path, headers=headers)
    assert first.status_code == 200, first.text[:300]
    assert [r["id"] for r in first.json()] == [str(i) for i in ordered[:100]]
    assert first.headers.get("x-next-cursor")
    assert sentinel >= 0
    # Restore it so the full walk can read every row.
    async with db.SessionLocal() as session:
        row = await session.get(NewbornLog, ordered[100])
        from app.security.boundary import open_family_cipher
        from app.security.principal import Principal

        async with open_family_cipher(session, unit, Principal.worker("t"), reason="t") as c:
            row.payload_ciphertext = c.encrypt_str(
                "{}", context=row.aad_context("payload_ciphertext")
            )
        await session.commit()
    walked = await walk_history(client, path, headers, limit=500)
    assert len(walked) == len(set(walked)) == 1_001
    assert set(walked) == {str(i) for i in ids}


@pytest.mark.parametrize("count", [100, 500])
async def test_exact_page_is_terminal(client, count):
    from tests.read_budget_cases import seed_newborn_logs

    headers, unit, me = await _measure_ctx(client, f"history-exact-{count}@example.com")
    await seed_newborn_logs(unit, me, count)
    answer = await client.get(
        f"/families/{unit}/newborn-logs", params={"limit": count}, headers=headers
    )
    assert answer.status_code == 200
    assert len(answer.json()) == count
    assert "x-next-cursor" not in answer.headers


async def test_empty_history_has_no_cursor(client):
    headers, unit, _ = await _measure_ctx(client, "history-empty@example.com")
    answer = await client.get(f"/families/{unit}/newborn-logs", headers=headers)
    assert answer.status_code == 200 and answer.json() == []
    assert "x-next-cursor" not in answer.headers


@pytest.mark.parametrize("limit", [0, 501])
async def test_history_limit_bounds(client, limit):
    headers, unit, _ = await _measure_ctx(client, f"history-limit-{limit}@example.com")
    answer = await client.get(
        f"/families/{unit}/newborn-logs", params={"limit": limit}, headers=headers
    )
    assert answer.status_code == 422


async def test_history_cursor_is_bound_to_its_list(client):
    from tests.read_budget_cases import seed_newborn_logs

    headers, unit, me = await _measure_ctx(client, "history-scope@example.com")
    other_headers, other_unit, other_me = await _measure_ctx(client, "history-scope-b@example.com")
    await seed_newborn_logs(unit, me, 3)
    await seed_newborn_logs(other_unit, other_me, 3)
    first = await client.get(f"/families/{unit}/newborn-logs", params={"limit": 1}, headers=headers)
    token = first.headers["x-next-cursor"]
    refusals = [
        # another family's list
        client.get(
            f"/families/{other_unit}/newborn-logs",
            params={"limit": 1, "cursor": token},
            headers=other_headers,
        ),
        # same family, another filter set
        client.get(
            f"/families/{unit}/newborn-logs",
            params={"limit": 1, "cursor": token, "member_id": str(me)},
            headers=headers,
        ),
        # another route
        client.get(f"/families/{unit}/episodes", params={"cursor": token}, headers=headers),
        # malformed
        client.get(
            f"/families/{unit}/newborn-logs", params={"cursor": "%%%not-base64"}, headers=headers
        ),
        client.get(f"/families/{unit}/newborn-logs", params={"cursor": "e30"}, headers=headers),
    ]
    for pending in refusals:
        answer = await pending
        assert answer.status_code == 422, answer.text[:200]
        assert answer.json()["detail"]["code"] == "invalid_history_cursor"


async def test_history_page_byte_budget_ends_the_page_early(client):
    """The newest rows that fit within 8 MiB make a SHORT page with a cursor; only the one
    over-budget row, alone on its page, refuses — and without decrypting it (it is junk)."""
    from tests.read_budget_cases import seed_newborn_logs

    headers, unit, me = await _measure_ctx(client, "history-bytes@example.com")
    # Index 0 is the OLDEST log (started_at grows with the index).
    await seed_newborn_logs(unit, me, 3, junk_ids=frozenset({0}), size=8 * 1024 * 1024 + 1)
    path = f"/families/{unit}/newborn-logs"
    first = await client.get(path, params={"limit": 500}, headers=headers)
    assert first.status_code == 200, first.text[:300]
    assert len(first.json()) == 2
    cursor = first.headers["x-next-cursor"]
    alone = await client.get(path, params={"limit": 500, "cursor": cursor}, headers=headers)
    assert alone.status_code == 422
    assert alone.json()["detail"] == {
        "code": "history_page_too_large",
        "message": "Choose fewer items per page. You can download the full record from Your data.",
    }


def _workout(member, day, sets):
    return {
        "member_id": member,
        "performed_on": day,
        "activity_type": "strength_training",
        "exercises": [{"name": "Squat", "sets": [{"reps": 5, "weight": 100} for _ in range(sets)]}],
    }


async def test_workout_children_end_the_page_and_the_walk_finishes(client, monkeypatch):
    """Review blocker: 500 workouts × 21 children overran the 10,000-child budget and the
    WHOLE page refused, so Exercise never loaded. Now the page ends at the last session whose
    exercises + sets fit and the cursor continues (cap lowered to keep the test small)."""
    import app.services.history_pages as pages
    from tests.read_budget_cases import walk_history

    monkeypatch.setattr(pages, "HISTORY_CHILD_CAP", 50)
    headers, unit, me = await _measure_ctx(client, "history-workouts@example.com")
    for day in ("2026-10-01", "2026-10-02", "2026-10-03"):
        made = await client.post(
            f"/families/{unit}/workout-sessions", json=_workout(str(me), day, 20), headers=headers
        )
        assert made.status_code == 201, made.text[:300]
    path = f"/families/{unit}/workout-sessions"
    first = await client.get(path, params={"limit": 500}, headers=headers)
    assert first.status_code == 200, first.text[:300]
    assert [w["performed_on"] for w in first.json()] == ["2026-10-03", "2026-10-02"]
    assert first.headers.get("x-next-cursor")
    walked = await walk_history(client, path, headers, limit=500)
    assert len(walked) == len(set(walked)) == 3


async def test_one_session_over_the_child_budget_refuses_alone(client, monkeypatch):
    import app.services.history_pages as pages

    monkeypatch.setattr(pages, "HISTORY_CHILD_CAP", 10)
    headers, unit, me = await _measure_ctx(client, "history-workout-big@example.com")
    made = await client.post(
        f"/families/{unit}/workout-sessions",
        json=_workout(str(me), "2026-10-01", 20),
        headers=headers,
    )
    assert made.status_code == 201
    answer = await client.get(
        f"/families/{unit}/workout-sessions", params={"limit": 1}, headers=headers
    )
    assert answer.status_code == 422
    assert answer.json()["detail"]["code"] == "history_page_too_large"


async def test_lab_results_end_the_panel_page(client, monkeypatch):
    import app.services.history_pages as pages
    from tests.read_budget_cases import walk_history

    monkeypatch.setattr(pages, "HISTORY_CHILD_CAP", 5)
    headers, unit, me = await _measure_ctx(client, "history-panels@example.com")
    for day in ("2026-10-01", "2026-10-02", "2026-10-03"):
        made = await client.post(
            f"/families/{unit}/lab-panels",
            json={
                "member_id": str(me),
                "panel_type": "lipid",
                "panel_name": "Lipid panel",
                "collected_on": day,
                "results": [
                    {"analyte": "ldl", "value": 3.0, "unit": "mmol/L"},
                    {"analyte": "hdl", "value": 1.2, "unit": "mmol/L"},
                    {"analyte": "total_cholesterol", "value": 5.0, "unit": "mmol/L"},
                ],
            },
            headers=headers,
        )
        assert made.status_code == 201, made.text[:300]
    path = f"/families/{unit}/lab-panels"
    first = await client.get(path, params={"limit": 500}, headers=headers)
    assert first.status_code == 200 and len(first.json()) == 1
    assert first.headers.get("x-next-cursor")
    assert len(await walk_history(client, path, headers, limit=500)) == 3


async def test_claims_without_dates_sort_last_and_page_by_id(client):
    from tests.test_insurance import _ctx as insurance_ctx

    token, unit, me = await insurance_ctx(client, "history-claims@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    pol = await client.post(
        f"/families/{unit}/insurance-policies",
        json={"member_id": str(me), "insurer": "Acme"},
        headers=headers,
    )
    assert pol.status_code == 201, pol.text[:300]
    created = []
    for service_date in (None, "2026-06-01", None, "0001-01-01", "2026-07-01"):
        body = {"member_id": str(me), "policy_id": pol.json()["id"], "status": "submitted"}
        if service_date:
            body["service_date"] = service_date
        answer = await client.post(f"/families/{unit}/insurance-claims", json=body, headers=headers)
        assert answer.status_code == 201, answer.text[:300]
        created.append(answer.json()["id"])
    from tests.read_budget_cases import walk_history

    walked = await walk_history(client, f"/families/{unit}/insurance-claims", headers, limit=2)
    assert sorted(walked) == sorted(created) and len(walked) == 5
    assert walked[:2] == [created[4], created[1]]


async def test_lab_trend_result_ids_survive_page_boundaries(client):
    """Two analytes of one panel share panel_id; each point carries its own result id."""
    headers, unit, me = await _measure_ctx(client, "history-labs@example.com")
    for day in ("2026-10-01", "2026-10-02", "2026-10-03"):
        answer = await client.post(
            f"/families/{unit}/lab-panels",
            json={
                "member_id": str(me),
                "panel_type": "lipid",
                "panel_name": "Lipid panel",
                "collected_on": day,
                "results": [
                    {"analyte": "ldl", "value": 3.0, "unit": "mmol/L"},
                    {"analyte": "hdl", "value": 1.2, "unit": "mmol/L"},
                ],
            },
            headers=headers,
        )
        assert answer.status_code == 201, answer.text[:300]
    from tests.read_budget_cases import walk_history

    path = f"/families/{unit}/lab-results"
    ldl = await walk_history(client, path, headers, limit=1, member_id=str(me), analyte="ldl")
    hdl = await walk_history(client, path, headers, limit=1, member_id=str(me), analyte="hdl")
    assert len(set(ldl)) == len(ldl) == 3 and len(set(hdl)) == 3
    assert not set(ldl) & set(hdl)
    panels = await walk_history(client, f"/families/{unit}/lab-panels", headers, limit=2)
    assert len(panels) == 3


# --- Bounded, metadata-only reminder batches with resumable cursors ---------------


async def test_reminder_batch_is_metadata_only_and_makes_progress(db_session):
    import datetime

    from sqlalchemy import func, select

    from app.models.schedule import CalendarEvent, Notification, ReminderWorkCursor
    from tests.read_budget_cases import (
        D2_TODAY,
        capture_sql,
        drain_reminders,
        reminder_event,
        reminder_family,
    )

    family_id, living, dead = await reminder_family(db_session)
    eligible = [reminder_event(family_id, living) for _ in range(1_201)]
    deceased = [reminder_event(family_id, dead) for _ in range(1_201)]
    far = [
        reminder_event(family_id, living, scheduled_for=D2_TODAY + datetime.timedelta(days=365))
        for _ in range(1_201)
    ]
    db_session.add_all(eligible + deceased + far)
    await db_session.commit()
    with capture_sql(db_session) as statements:
        batches = await drain_reminders(db_session, family_id, phase="generate")
    assert all(b.processed <= 500 for b in batches)
    selects = [s for s in statements if "FROM calendar_events" in s and "SELECT" in s]
    assert selects and not any("title_ciphertext" in s or "notes_ciphertext" in s for s in selects)
    notes = list((await db_session.execute(select(Notification.event_id))).scalars())
    assert len(notes) == len(set(notes)) == 1_201
    assert set(notes) == {e.id for e in eligible}
    flags = await db_session.scalar(
        select(func.count()).where(
            CalendarEvent.member_id == dead, CalendarEvent.reminder_generated.is_(True)
        )
    )
    assert flags == 0
    cursor = await db_session.get(ReminderWorkCursor, (family_id, "generate"))
    assert cursor is not None and cursor.last_event_id is None  # wrapped


async def test_mixed_recurrence_generation_rolls_each_selected_event(db_session):
    """500 monthly reminders sort first by id; roll moves them only. Each daily reminder is
    rolled to its own local day INSIDE generation before its notification is dated."""
    import datetime

    from sqlalchemy import select

    from app.models.schedule import Notification, RecurrenceUnit
    from tests.read_budget_cases import drain_reminders, reminder_event, reminder_family

    family_id, living, _ = await reminder_family(db_session)
    monthly = [
        reminder_event(
            family_id,
            living,
            event_id=uuid_int(i),
            scheduled_for=datetime.date(2026, 9, 17),
            recurrence_unit=RecurrenceUnit.month,
            recurrence_count=12,
        )
        for i in range(1, 501)
    ]
    daily = [
        reminder_event(
            family_id,
            living,
            event_id=uuid_int(1_000 + i),
            scheduled_for=datetime.date(2026, 10, 15),
            scheduled_time="08:00",
            timezone="Europe/London",
            recurrence_count=30,
        )
        for i in range(700)
    ]
    db_session.add_all(monthly + daily)
    await db_session.commit()
    # One roll batch only: the monthly rows move to 2026-10-17, the dailies do not.
    from app.security.principal import Principal
    from app.services.schedule import process_reminder_batch
    from tests.read_budget_cases import D2_NOW, D2_TODAY

    first = await process_reminder_batch(
        db_session, family_id, D2_TODAY, Principal.worker("r"), now=D2_NOW, phase="roll"
    )
    await db_session.commit()
    assert first.processed == 500 and first.may_have_more
    await drain_reminders(db_session, family_id, phase="generate")
    rows = (
        await db_session.execute(
            select(Notification.event_id, Notification.due_on, Notification.due_at)
        )
    ).all()
    by_event = {event_id: (due_on, due_at) for event_id, due_on, due_at in rows}
    assert len(rows) == len(by_event) == 700  # monthly (lead 0, tomorrow) generate nothing yet
    expected_at = datetime.datetime(2026, 10, 16, 7, 0)
    for event in daily:
        due_on, due_at = by_event[event.id]
        assert due_on == datetime.date(2026, 10, 16)
        assert due_at.replace(tzinfo=None) == expected_at  # London is still UTC+1
    await db_session.refresh(daily[0])
    assert daily[0].recurrence_count == 29


async def test_reminder_cursor_revisits_rows_behind_it(db_session):
    """An eligible event inserted BELOW a committed cursor is delivered on the next pass."""
    from sqlalchemy import select

    from app.models.schedule import Notification
    from tests.read_budget_cases import drain_reminders, reminder_event, reminder_family

    family_id, living, _ = await reminder_family(db_session)
    db_session.add_all(
        [reminder_event(family_id, living, event_id=uuid_int(10 + i)) for i in range(600)]
    )
    await db_session.commit()
    from app.security.principal import Principal
    from app.services.schedule import process_reminder_batch
    from tests.read_budget_cases import D2_NOW, D2_TODAY

    await process_reminder_batch(
        db_session, family_id, D2_TODAY, Principal.worker("r"), now=D2_NOW, phase="generate"
    )
    await db_session.commit()
    late = reminder_event(family_id, living, event_id=uuid_int(1))
    db_session.add(late)
    await db_session.commit()
    await drain_reminders(db_session, family_id, phase="generate")
    ids = set((await db_session.execute(select(Notification.event_id))).scalars())
    assert late.id in ids and len(ids) == 601


def uuid_int(i: int):
    import uuid

    return uuid.UUID(int=i)


# --- Direct readers refuse from metadata, before any ciphertext --------------------


def _hub_win():
    import datetime

    from app.services.hubs.windows import Win
    from tests.read_budget_cases import D2_NOW

    return Win(D2_NOW - datetime.timedelta(days=30), D2_NOW + datetime.timedelta(hours=1))


@pytest.mark.parametrize("limit", ["rows", "bytes", "remaining_budget"])
async def test_direct_hub_lab_history_budget_precedes_ciphertext(client, monkeypatch, limit):
    """Junk ciphertext: a pass means the refusal came before any decrypt."""
    import app.services.hubs.labs as hub_labs
    from app.services.hubs.context import TileError
    from tests.hub_helpers import resolve_ctx
    from tests.read_budget_cases import seed_lab_results

    _, unit, me = await _measure_ctx(client, f"hub-labs-{limit}@example.com")
    budget = 200_000
    if limit == "rows":
        monkeypatch.setattr(hub_labs, "DERIVED_HISTORY_ROW_CAP", 5)
        await seed_lab_results(unit, me, "ldl", 6)
    elif limit == "bytes":
        monkeypatch.setattr(hub_labs, "DERIVED_HISTORY_BYTE_CAP", 100)
        await seed_lab_results(unit, me, "ldl", 2, size=60)
    else:
        budget = 10
        await seed_lab_results(unit, me, "ldl", 4)
    from tests.read_budget_cases import capture_sql

    async with resolve_ctx(unit, me, budget=budget) as ctx:
        if limit == "remaining_budget":
            ctx.budget.charge(7)  # an earlier tile spent most of it: 3 rows remain
        with capture_sql(ctx.session) as statements:
            with pytest.raises(TileError) as refused:
                await hub_labs.lab_rows(ctx, "ldl", _hub_win())
        assert (refused.value.status, refused.value.reason) == ("unavailable", "too_much_data")
        assert ctx.budget.used == (7 if limit == "remaining_budget" else 0)
        # Refused from the metadata probe: no statement ever selected the ciphertext itself
        # (only its length), so nothing was materialised before the refusal.
        selected = [
            st.replace("length(lab_results.data_ciphertext)", "")
            for st in statements
            if "lab_results" in st
        ]
        assert selected and not any("lab_results.data_ciphertext" in st for st in selected)


async def test_direct_hub_lab_rows_filter_before_limit(client, monkeypatch):
    """Another person's 10 rows sit ahead of this person's: they are filtered in SQL before
    the LIMIT, so the cap is charged only for the person's own (zero) rows."""
    import app.services.hubs.labs as hub_labs
    from tests.hub_helpers import resolve_ctx
    from tests.read_budget_cases import seed_lab_results
    from tests.test_nutrition import _ctx

    _, unit, me = await _measure_ctx(client, "hub-labs-filter@example.com")
    token, other_unit, other_me = await _ctx(client, "hub-labs-other@example.com")
    import uuid

    await seed_lab_results(uuid.UUID(other_unit), uuid.UUID(other_me), "ldl", 10)
    monkeypatch.setattr(hub_labs, "DERIVED_HISTORY_ROW_CAP", 5)
    async with resolve_ctx(unit, me) as ctx:
        assert await hub_labs.lab_rows(ctx, "ldl", _hub_win()) == []


@pytest.mark.parametrize("limit", ["rows", "bytes"])
async def test_direct_hub_episode_history_budget_precedes_ciphertext(client, monkeypatch, limit):
    import app.services.hubs.adapters as adapters
    from app.services.hubs.context import TileError
    from tests.hub_helpers import resolve_ctx
    from tests.read_budget_cases import seed_junk_episodes

    _, unit, me = await _measure_ctx(client, f"hub-episodes-{limit}@example.com")
    if limit == "rows":
        monkeypatch.setattr(adapters, "DERIVED_HISTORY_ROW_CAP", 5)
        await seed_junk_episodes(unit, me, 6)
    else:
        monkeypatch.setattr(adapters, "DERIVED_HISTORY_BYTE_CAP", 100)
        await seed_junk_episodes(unit, me, 2, size=60)

    class _Tile:
        kinds: list[str] = []

    async with resolve_ctx(unit, me) as ctx:
        with pytest.raises(TileError) as refused:
            await adapters.episodes(ctx, _Tile(), _hub_win())
        assert (refused.value.status, refused.value.reason) == ("unavailable", "too_much_data")
        assert ctx.budget.used == 0


async def test_phenoage_history_budget_is_explicit_refusal(client, monkeypatch):
    import app.services.lab as lab_service
    from tests.read_budget_cases import seed_lab_results

    headers, unit, me = await _measure_ctx(client, "phenoage-cap@example.com")
    patched = await client.patch(
        f"/families/{unit}/members/{me}", json={"birth_year": 1980}, headers=headers
    )
    assert patched.status_code == 200, patched.text[:300]
    monkeypatch.setattr(lab_service, "DERIVED_HISTORY_ROW_CAP", 5)
    await seed_lab_results(unit, me, "albumin", 6)
    path = f"/families/{unit}/members/{me}/biological-age"
    answer = await client.get(path, headers=headers)
    assert answer.status_code == 422, answer.text[:300]
    assert answer.json()["detail"] == {
        "code": "clinical_history_too_large",
        "message": (
            "There is too much lab history to calculate this estimate. "
            "Download the full record from Your data."
        ),
    }
    # Under the cap with no usable markers it stays the ordinary 404, not a refusal.
    monkeypatch.setattr(lab_service, "DERIVED_HISTORY_ROW_CAP", 10_000)
    headers2, unit2, me2 = await _measure_ctx(client, "phenoage-none@example.com")
    await client.patch(
        f"/families/{unit2}/members/{me2}", json={"birth_year": 1980}, headers=headers2
    )
    missing = await client.get(f"/families/{unit2}/members/{me2}/biological-age", headers=headers2)
    assert missing.status_code == 404
    import uuid

    unknown = await client.get(
        f"/families/{unit}/members/{uuid.uuid4()}/biological-age", headers=headers
    )
    assert unknown.status_code == 404


async def test_trigger_tile_preflight_uses_the_raw_ceiling(client, monkeypatch):
    """Between the 100,000 raw ceiling and the 500,000 explode cap the tile must say
    too_much_data (the canonical reader would refuse), not fail as an internal error."""
    import datetime

    import app.services.hubs.adapters as adapters
    from app.models.measurement import MetricType
    from app.services.condition_pack_catalog import CATALOG, SRC_MEASUREMENT
    from app.services.hubs.context import TileError
    from tests.hub_helpers import resolve_ctx
    from tests.read_budget_cases import D2_NOW, seed_junk_rows

    pack = next(
        p
        for p in CATALOG.values()
        if any(f.source == SRC_MEASUREMENT and f.metric == "hrv" for f in p.features)
    )
    _, unit, me = await _measure_ctx(client, "trigger-cap@example.com")
    monkeypatch.setattr(adapters, "RAW_READING_CAP", 5)
    await seed_junk_rows(
        unit, me, 6, start=D2_NOW - datetime.timedelta(days=3), metric=MetricType.hrv
    )
    async with resolve_ctx(unit, me) as ctx:
        with pytest.raises(TileError) as refused:
            await adapters.charge_trigger_inputs(
                ctx, pack, D2_NOW.date() - datetime.timedelta(days=10), D2_NOW.date()
            )
    assert (refused.value.status, refused.value.reason) == ("unavailable", "too_much_data")


def test_published_text_limits_match_the_enforced_ones():
    """Review: journal text enforces 10,000 characters, so OpenAPI must say 10,000 (not the
    16,384 byte budget); every ClinicalText field advertises the byte rule separately."""
    from app.main import app

    schemas = app.openapi()["components"]["schemas"]
    text = schemas["JournalEntryUpsert"]["properties"]["text"]
    assert text["maxLength"] == 10_000
    assert text["x-max-utf8-bytes"] == 16_384
    body = next(
        s
        for s in schemas["RecordCreate"]["properties"]["body"]["anyOf"]
        if s.get("type") == "string"
    )
    assert body["x-max-utf8-bytes"] == 16_384 and "maxLength" not in body


async def test_register_display_name_is_bounded_to_its_column(client):
    """Review: RegisterRequest.display_name is profile text, not a credential — bounded to
    users.display_name (200) so an oversized name is a 422, not a database error."""
    from tests.account_acceptance import valid_acceptance

    body = {
        "acceptance": valid_acceptance(),
        "email": "long-name@example.com",
        "password": "correct horse battery staple",
        "display_name": "n" * 201,
        "family_name": "Unit",
        "country": "GB",
    }
    answer = await client.post("/auth/register", json=body)
    assert answer.status_code == 422
    assert {e["type"] for e in answer.json()["detail"]} == {"string_too_long"}


async def test_hub_raw_read_refuses_on_the_total_of_its_gaps_before_reading_any(
    client, monkeypatch
):
    """Re-review: with a cached middle segment the window has two gaps. Their TOTAL decides
    the refusal before the first gap is charged or read (junk ciphertext would fail a read)."""
    import datetime

    import app.services.hubs.grain as grain
    from app.models.measurement import MetricType
    from app.services.hubs.series import RawWindowRefused, read_raw
    from tests.hub_helpers import resolve_ctx
    from tests.read_budget_cases import D2_NOW, seed_junk_rows

    _, unit, me = await _measure_ctx(client, "hub-raw-gaps@example.com")
    start = D2_NOW - datetime.timedelta(days=10)
    end = D2_NOW
    mid_a, mid_b = start + datetime.timedelta(days=4), start + datetime.timedelta(days=6)
    await seed_junk_rows(unit, me, 2, start=start + datetime.timedelta(days=1))  # first gap
    await seed_junk_rows(unit, me, 4, start=start + datetime.timedelta(days=8))  # second gap
    monkeypatch.setattr(grain, "RAW_READING_CAP", 5)
    async with resolve_ctx(unit, me) as ctx:
        ctx.memo[("raw", MetricType.heart_rate, None)] = [(mid_a, mid_b, [])]
        with pytest.raises(RawWindowRefused):
            await read_raw(ctx, MetricType.heart_rate, None, start, end)
        assert ctx.budget.used == 0
