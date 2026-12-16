"""The secops wire contract: closed vocabularies, strict requests, no stray identifiers."""

import inspect
import typing
import uuid
from typing import get_args

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from app import schemas as patient_schemas
from app.models import audit as audit_models
from app.models import secops as models
from app.schemas import secops as dtos
from app.security.principal import Principal
from app.services.secops import actors, sensors

ALL_MODELS = [
    value
    for value in vars(dtos).values()
    if inspect.isclass(value) and issubclass(value, BaseModel) and value.__module__ == dtos.__name__
]
REQUESTS = [model for model in ALL_MODELS if model.__name__.endswith("Request")]


def test_requests_forbid_extra_fields():
    assert {model.__name__ for model in REQUESTS} == {
        "SecopsAlertTransitionRequest",
        "SecopsEntityLookupRequest",
        "SecopsMuteRequest",
        "SecopsBlockRequest",
        "SecopsSecureAccountRequest",
        "SecopsRevokeTokenRequest",
    }
    assert all(model.model_config.get("extra") == "forbid" for model in REQUESTS)
    with pytest.raises(ValidationError):
        dtos.SecopsAlertTransitionRequest(action="acknowledge", note="free text")


@pytest.mark.parametrize(
    ("alias", "values"),
    [
        (dtos.Severity, models.SEVERITIES),
        (dtos.RuleCategory, models.RULE_CATEGORIES),
        (dtos.EntityType, models.ENTITY_TYPES),
        (dtos.AlertState, models.ALERT_STATES),
        (dtos.NotifyState, models.NOTIFY_STATES),
        (dtos.Disposition, models.DISPOSITIONS),
        (dtos.ActionTaken, models.ACTIONS_TAKEN),
        (dtos.CheckPerformed, models.CHECKS_PERFORMED),
        (dtos.BreachAssessment, models.BREACH_ASSESSMENTS),
        (dtos.BlockLevel, models.BLOCK_LEVELS),
        (dtos.MuteReason, models.MUTE_REASONS),
    ],
)
def test_literals_match_model_tuples(alias, values):
    assert get_args(alias) == values


def test_inline_literals_match_model_tuples():
    hints = typing.get_type_hints(dtos.SecopsEventOut)
    assert get_args(hints["category"]) == models.EVENT_CATEGORIES
    hints = typing.get_type_hints(dtos.SecopsAlertOut)
    assert get_args(hints["mode"]) == models.RULE_MODES


def test_block_durations_match_the_constants():
    from app.services.secops.constants import BLOCK_DURATIONS

    assert get_args(dtos.BlockDuration) == tuple(BLOCK_DURATIONS)


@pytest.mark.parametrize("value", ["INC-123", "AB-1", "SEC2-0123456789"])
def test_external_ref_accepts_a_ticket_id(value):
    assert TypeAdapter(dtos.ExternalRef).validate_python(value) == value


@pytest.mark.parametrize(
    "value", ["call Dave", "inc-1", "I-1", "INC-", "INC-12345678901", "INC-1\n", "INC-1 x"]
)
def test_external_ref_is_strict(value):
    with pytest.raises(ValidationError):
        TypeAdapter(dtos.ExternalRef).validate_python(value)


def test_mute_days_bounded():
    def request(days: int) -> dtos.SecopsMuteRequest:
        return dtos.SecopsMuteRequest(
            target=uuid.uuid4(), rule_id="ato.brute_force", days=days, reason="noisy_rule"
        )

    assert request(1).days == 1
    assert request(30).days == 30
    for days in (0, 31):
        with pytest.raises(ValidationError):
            request(days)


def _entity_mute(entity_type: str | None, entity_key: str | None) -> dtos.SecopsMuteRequest:
    return dtos.SecopsMuteRequest(
        target=uuid.uuid4(),
        rule_id="ato.brute_force",
        entity_type=entity_type,
        entity_key=entity_key,
        days=1,
        reason="noisy_rule",
    )


@pytest.mark.parametrize(
    ("entity_type", "entity_key"),
    [
        ("account", "12345678-1234-5678-1234-567812345678"),
        ("operator", "12345678-1234-5678-1234-567812345678"),
        ("subject", "ab" * 32),
        ("network", "ab" * 32),
        ("coarse", "ab" * 32),
        ("token", "ab" * 32),
        ("family", "ab" * 32),
        ("instance", "instance"),
        (None, None),
    ],
)
def test_mute_key_takes_the_form_of_its_entity(entity_type, entity_key):
    assert _entity_mute(entity_type, entity_key).entity_key == entity_key


@pytest.mark.parametrize(
    ("entity_type", "entity_key"),
    [
        ("account", "alice@example.com"),
        ("account", "12345678-1234-5678-1234-56781234567A"),
        ("account", "12345678123456781234567812345678"),
        ("account", "ab" * 32),
        ("account", "12345678-1234-5678-1234-567812345678\n"),
        ("operator", "root"),
        ("subject", "alice@example.com"),
        ("network", "203.0.113.7"),
        ("network", "203.0.113.7|x\x00"),
        ("network", "AB" * 32),
        ("coarse", "ab" * 31),
        ("token", "ab" * 32 + "\n"),
        ("family", "12345678-1234-5678-1234-567812345678"),
        ("instance", "summary"),
        ("instance", "erased:" + "0" * 32),
        ("account", None),
        (None, "ab" * 32),
    ],
)
def test_mute_key_refuses_anything_else(entity_type, entity_key):
    with pytest.raises(ValidationError):
        _entity_mute(entity_type, entity_key)


def test_mute_key_refusal_does_not_repeat_the_key():
    with pytest.raises(ValidationError) as refused:
        _entity_mute("account", "alice@example.com")

    assert "alice" not in refused.value.errors()[0]["msg"]


def test_no_dto_field_named_email_except_the_reveal():
    named = {
        f"{model.__name__}.{field}"
        for model in ALL_MODELS
        for field in model.model_fields
        if "email" in field.lower()
    }
    assert named == {"SecopsAccountPanelOut.email"}


def test_no_dto_carries_a_webhook_or_heartbeat_url():
    named = {
        f"{model.__name__}.{field}"
        for model in ALL_MODELS
        for field in model.model_fields
        if "url" in field.lower() and field != "attack_url"
    }
    assert named == set()


def test_network_key_is_lowercase_hex_only():
    adapter = TypeAdapter(dtos.NetworkKey)
    assert adapter.validate_python("ab" * 32)
    for bad in ("AB" * 32, "ab" * 31, "zz" * 32, "ab" * 32 + "\n"):
        with pytest.raises(ValidationError):
            adapter.validate_python(bad)


def test_lists_default_empty_and_are_not_shared():
    first = dtos.SecopsSensorListOut(items=[])
    first.feeds.append(
        dtos.SecopsFeedOut(id="tor", enabled=True, count=0, licence="Public list, terms unverified")
    )
    assert dtos.SecopsSensorListOut(items=[]).feeds == []


def test_nested_models_resolve():
    schema = dtos.SecopsEntityOut.model_json_schema()
    assert {"SecopsAccountPanelOut", "SecopsNetworkPanelOut", "SecopsBlockOut"} <= set(
        schema["$defs"]
    )
    assert "SecopsSensorOut" in dtos.SecopsOverviewOut.model_json_schema()["$defs"]


def test_nothing_is_re_exported_from_the_schema_package():
    assert not [name for name in vars(patient_schemas) if name.startswith("Secops")]


def test_sensor_state_has_one_definition():
    assert sensors.SensorState is dtos.SensorState


def test_console_actor_is_the_operator_never_a_user():
    admin_id = uuid.uuid4()
    actor = actors.console_actor(admin_id)

    assert actor.actor_type is audit_models.ActorType.admin
    assert actor.actor_id == str(admin_id)
    assert actor.admin_id == admin_id
    assert actor.via == "console"


def test_cli_actor_matches_the_worker_principal():
    principal = Principal.worker("cli")

    assert actors.CLI_ACTOR.actor_type is principal.actor_type
    assert actors.CLI_ACTOR.actor_id == principal.actor_id
    assert actors.CLI_ACTOR.admin_id is None
    assert actors.CLI_ACTOR.via == "cli"


def test_actor_is_frozen():
    with pytest.raises(AttributeError):
        actors.CLI_ACTOR.actor_id = "someone"
