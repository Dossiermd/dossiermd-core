# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""Services — the write half of the integration.

Home Assistant already talks to scales, blood-pressure cuffs, thermometers, pulse
oximeters and wearables. These services let an automation forward those readings into
DossierMD, so the house's health data ends up in the record rather than only in HA's
recorder database.
"""

from __future__ import annotations

import datetime
import logging
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

from .api import DossierMDError
from .const import (
    ATTR_CUSTOM_METRIC,
    ATTR_DATE,
    ATTR_DOSE,
    ATTR_EVENT_TYPE,
    ATTR_LOCATION,
    ATTR_MEASURED_AT,
    ATTR_MEMBER,
    ATTR_METRIC,
    ATTR_NOTES,
    ATTR_REMINDER_DAYS_BEFORE,
    ATTR_SUPPLEMENT,
    ATTR_TIME,
    ATTR_TITLE,
    ATTR_UNIT,
    ATTR_VALUE,
    ATTR_VALUE2,
    DOMAIN,
    METRIC_SPECS,
    SERVICE_CREATE_EVENT,
    SERVICE_LOG_DOSE,
    SERVICE_LOG_MEASUREMENT,
    SOURCE_DEVICE,
)
from .coordinator import DossierMDCoordinator

_LOGGER = logging.getLogger(__name__)

# `other` is a real MetricType — it is how a custom, user-named series is written.
_METRIC_CHOICES = sorted([*METRIC_SPECS, "other"])

_TARGET_SCHEMA = {
    vol.Optional("device_id"): vol.All(cv.ensure_list, [cv.string]),
    vol.Optional(ATTR_MEMBER): cv.string,
}

LOG_MEASUREMENT_SCHEMA = vol.Schema(
    {
        **_TARGET_SCHEMA,
        vol.Required(ATTR_METRIC): vol.In(_METRIC_CHOICES),
        vol.Required(ATTR_VALUE): vol.Coerce(float),
        vol.Optional(ATTR_VALUE2): vol.Coerce(float),
        vol.Optional(ATTR_UNIT): cv.string,
        vol.Optional(ATTR_CUSTOM_METRIC): cv.string,
        vol.Optional(ATTR_MEASURED_AT): cv.datetime,
        vol.Optional(ATTR_NOTES): cv.string,
    }
)

LOG_DOSE_SCHEMA = vol.Schema(
    {
        **_TARGET_SCHEMA,
        vol.Required(ATTR_SUPPLEMENT): cv.string,
        vol.Optional(ATTR_DOSE): cv.string,
    }
)

CREATE_EVENT_SCHEMA = vol.Schema(
    {
        **_TARGET_SCHEMA,
        vol.Required(ATTR_TITLE): cv.string,
        vol.Required(ATTR_DATE): cv.date,
        vol.Optional(ATTR_TIME): cv.string,
        vol.Optional(ATTR_EVENT_TYPE, default="appointment"): cv.string,
        vol.Optional(ATTR_NOTES): cv.string,
        vol.Optional(ATTR_LOCATION): cv.string,
        vol.Optional(ATTR_REMINDER_DAYS_BEFORE): vol.All(int, vol.Range(min=0, max=365)),
    }
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services once, however many families are configured."""
    if hass.services.has_service(DOMAIN, SERVICE_LOG_MEASUREMENT):
        return
    hass.services.async_register(
        DOMAIN, SERVICE_LOG_MEASUREMENT, _log_measurement, schema=LOG_MEASUREMENT_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_LOG_DOSE, _log_dose, schema=LOG_DOSE_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_CREATE_EVENT, _create_event, schema=CREATE_EVENT_SCHEMA
    )


@callback
def async_unload_services(hass: HomeAssistant) -> None:
    for service in (SERVICE_LOG_MEASUREMENT, SERVICE_LOG_DOSE, SERVICE_CREATE_EVENT):
        hass.services.async_remove(DOMAIN, service)


async def _log_measurement(call: ServiceCall) -> None:
    coordinator, member_id = _resolve_member(call)
    _require_scope(coordinator, "measurements:write")

    measured_at: datetime.datetime = call.data.get(ATTR_MEASURED_AT) or dt_util.now()
    payload: dict[str, Any] = {
        "member_id": member_id,
        "metric_type": call.data[ATTR_METRIC],
        "value": call.data[ATTR_VALUE],
        "measured_at": dt_util.as_utc(measured_at).isoformat(),
        # A reading arriving from Home Assistant came off a connected device, which is
        # what `device` means to DossierMD's provenance model.
        "source": SOURCE_DEVICE,
        "source_app": "Home Assistant",
    }
    for key, field in (
        (ATTR_VALUE2, "value2"),
        (ATTR_UNIT, "unit"),
        (ATTR_CUSTOM_METRIC, "custom_metric"),
        (ATTR_NOTES, "notes"),
    ):
        if (supplied := _optional(call.data.get(key))) is not None:
            payload[field] = supplied

    if payload["metric_type"] == "other" and not payload.get("custom_metric"):
        raise ServiceValidationError(
            "metric 'other' needs a custom_metric name — that name is what groups the "
            "readings into one series"
        )

    # An automation that fires twice (a flapping sensor, a restart mid-call) must not
    # double-log. The key is derived from the reading itself, so a genuine re-send of the
    # same reading collapses while a real second reading still lands.
    idempotency_key = (
        f"ha:{member_id}:{payload['metric_type']}:{payload.get('custom_metric') or ''}"
        f":{payload['measured_at']}:{payload['value']}"
    )
    await _call(coordinator, coordinator.client.log_measurement(payload, idempotency_key))


async def _log_dose(call: ServiceCall) -> None:
    coordinator, member_id = _resolve_member(call)
    _require_scope(coordinator, "supplements:write")

    wanted = call.data[ATTR_SUPPLEMENT].strip().lower()
    candidates = coordinator.data.supplements_for_member(member_id)
    match = next(
        (item for item in candidates if str(item["id"]) == call.data[ATTR_SUPPLEMENT]), None
    ) or next(
        (item for item in candidates if (item.get("name") or "").strip().lower() == wanted),
        None,
    )
    if match is None:
        known = ", ".join(sorted(item.get("name") or "?" for item in candidates)) or "none"
        raise ServiceValidationError(
            f"no active supplement or medication called {call.data[ATTR_SUPPLEMENT]!r} "
            f"for that person (active: {known})"
        )

    payload: dict[str, Any] = {"source": "home_assistant"}
    if call.data.get(ATTR_DOSE):
        payload["dose"] = call.data[ATTR_DOSE]
    await _call(coordinator, coordinator.client.log_dose(str(match["id"]), payload))


async def _create_event(call: ServiceCall) -> None:
    coordinator, member_id = _resolve_member(call)
    _require_scope(coordinator, "events:write")

    payload: dict[str, Any] = {
        "member_id": member_id,
        "title": call.data[ATTR_TITLE],
        "scheduled_for": call.data[ATTR_DATE].isoformat(),
        "event_type": call.data[ATTR_EVENT_TYPE],
    }
    if call.data.get(ATTR_TIME):
        payload["scheduled_time"] = _normalise_time(call.data[ATTR_TIME])
    for key, field in (
        (ATTR_NOTES, "notes"),
        (ATTR_LOCATION, "location"),
        (ATTR_REMINDER_DAYS_BEFORE, "reminder_days_before"),
    ):
        if (supplied := _optional(call.data.get(key))) is not None:
            payload[field] = supplied
    await _call(coordinator, coordinator.client.create_event(payload))


# --- helpers -----------------------------------------------------------------


def _coordinators(hass: HomeAssistant) -> list[DossierMDCoordinator]:
    return [
        entry.runtime_data
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if getattr(entry, "runtime_data", None) is not None
    ]


def _resolve_member(call: ServiceCall) -> tuple[DossierMDCoordinator, str]:
    """Find which family and which person a service call is about.

    Two ways in, because both are natural: a `target:` device (the person's HA device —
    what the UI picker offers), or a plain `member` name for hand-written YAML.
    """
    coordinators = _coordinators(call.hass)
    if not coordinators:
        raise ServiceValidationError("no DossierMD family is set up")

    device_ids = call.data.get("device_id") or []
    if device_ids:
        registry = dr.async_get(call.hass)
        for device_id in device_ids:
            device = registry.async_get(device_id)
            if device is None:
                continue
            for domain, identifier in device.identifiers:
                if domain != DOMAIN or ":" not in identifier:
                    continue
                entry_id, member_id = identifier.split(":", 1)
                for coordinator in coordinators:
                    if coordinator.entry.entry_id == entry_id:
                        return coordinator, member_id
        raise ServiceValidationError("that device is not a DossierMD person")

    name = (call.data.get(ATTR_MEMBER) or "").strip()
    if not name:
        raise ServiceValidationError("pick a person: pass a target device, or a `member` name/id")

    matches = [
        (coordinator, member_id)
        for coordinator in coordinators
        for member_id, member in coordinator.data.members.items()
        if member_id == name or (member.get("display_name") or "").strip().lower() == name.lower()
    ]
    if not matches:
        known = ", ".join(
            sorted(
                member.get("display_name") or "?"
                for coordinator in coordinators
                for member in coordinator.data.members.values()
            )
        )
        raise ServiceValidationError(f"no person called {name!r} (known: {known})")
    if len(matches) > 1:
        # Two configured families can each hold a "Mum". Guessing would write to the
        # wrong record, so make the caller disambiguate with a device target or an id.
        raise ServiceValidationError(
            f"{name!r} matches people in more than one configured family — "
            "target the device, or pass the member id"
        )
    return matches[0]


def _require_scope(coordinator: DossierMDCoordinator, scope: str) -> None:
    if not coordinator.has_scope(scope):
        raise ServiceValidationError(
            f"this DossierMD API key was not granted `{scope}` — mint a key with write "
            "access under Settings -> Advanced -> Developer on the web or "
            "Settings -> Advanced -> API keys on Android or iOS"
        )


def _optional(value: Any) -> Any:
    """Treat an empty/whitespace string as "not supplied".

    A Home Assistant template that renders nothing yields `""`, not `None` — so a
    blueprint can pass an optional field unconditionally instead of branching, and an
    empty unit never gets stored as a real (blank) unit.
    """
    if isinstance(value, str) and not value.strip():
        return None
    return value.strip() if isinstance(value, str) else value


def _normalise_time(raw: str) -> str:
    """DossierMD wants HH:MM; accept the HH:MM:SS a HA time selector produces."""
    parts = str(raw).strip().split(":")
    if len(parts) < 2:
        raise ServiceValidationError(f"{raw!r} is not a time (expected HH:MM)")
    try:
        return f"{int(parts[0]):02d}:{int(parts[1]):02d}"
    except ValueError as err:
        raise ServiceValidationError(f"{raw!r} is not a time (expected HH:MM)") from err


async def _call(coordinator: DossierMDCoordinator, awaitable: Any) -> None:
    try:
        await awaitable
    except DossierMDError as err:
        raise HomeAssistantError(f"DossierMD rejected the request: {err}") from err
    await coordinator.async_request_refresh()
