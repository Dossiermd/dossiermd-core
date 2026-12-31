# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""Sensors: one per measurement series (the latest reading), plus a small set of
per-person summary sensors that answer the questions an automation actually asks —
"when is the next appointment", "how many doses are still outstanding today".
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Callable
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import DossierMDConfigEntry
from .const import MetricSpec, normalize_unit, series_label, spec_for
from .coordinator import DossierMDCoordinator
from .entity import DossierMDEntity

_LOGGER = logging.getLogger(__name__)


def _device_class(spec: MetricSpec, unit: str | None) -> SensorDeviceClass | None:
    """Apply a device class only when this reading's unit is one HA accepts for it.

    DossierMD units are free text, and HA rejects a state whose unit does not match the
    device class' allowed set. Degrading to a plain numeric sensor keeps a weird unit
    visible instead of turning the entity unavailable.
    """
    if spec.device_class is None or unit not in spec.allowed_units:
        return None
    try:
        return SensorDeviceClass(spec.device_class)
    except ValueError:
        # A device class this Home Assistant version does not know (the map is written
        # against a newer core). Still surface the value, just without the class.
        _LOGGER.debug("dossiermd: unknown sensor device class %s", spec.device_class)
        return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DossierMDConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _discover() -> None:
        """Add entities for series/people seen for the first time.

        Series appear over the life of the integration (a new metric gets logged, a
        person is added), so discovery runs on every refresh rather than only at setup.
        """
        new: list[SensorEntity] = []
        for member_id in coordinator.data.members:
            for unique, factory in _summary_sensors(coordinator, member_id):
                if unique not in known:
                    known.add(unique)
                    new.append(factory())
        for key, measurement in coordinator.data.measurements.items():
            member_id = str(measurement["member_id"])
            if member_id not in coordinator.data.members:
                continue
            spec = spec_for(measurement.get("metric_type") or "")
            if key not in known:
                known.add(key)
                new.append(DossierMDMeasurementSensor(coordinator, member_id, key, False))
            secondary = f"{key}:secondary"
            if (
                spec.secondary_label
                and measurement.get("value2") is not None
                and secondary not in known
            ):
                known.add(secondary)
                new.append(DossierMDMeasurementSensor(coordinator, member_id, key, True))
        if new:
            async_add_entities(new)

    _discover()
    entry.async_on_unload(coordinator.async_add_listener(_discover))


def _summary_sensors(
    coordinator: DossierMDCoordinator, member_id: str
) -> list[tuple[str, Callable[[], SensorEntity]]]:
    """The per-person summary sensors, gated on the scopes the token actually holds."""
    out: list[tuple[str, Callable[[], SensorEntity]]] = []
    if coordinator.has_scope("events:read"):
        out.append(
            (
                f"{member_id}:next_appointment",
                lambda: DossierMDNextAppointmentSensor(coordinator, member_id),
            )
        )
    if coordinator.has_scope("supplements:read"):
        out.append(
            (
                f"{member_id}:doses_outstanding",
                lambda: DossierMDDosesOutstandingSensor(coordinator, member_id),
            )
        )
        out.append(
            (
                f"{member_id}:adherence",
                lambda: DossierMDAdherenceSensor(coordinator, member_id),
            )
        )
    return out


class DossierMDMeasurementSensor(DossierMDEntity, SensorEntity):
    """The latest reading of one series — e.g. blood glucose, weight, systolic BP."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: DossierMDCoordinator,
        member_id: str,
        key: str,
        secondary: bool,
    ) -> None:
        super().__init__(coordinator, member_id)
        self._key = key
        self._secondary = secondary
        self._attr_unique_id = f"{self._entry_id}:{key}{':2' if secondary else ''}"

    @property
    def _measurement(self) -> dict[str, Any] | None:
        return self.coordinator.data.measurements.get(self._key)

    @property
    def _spec(self) -> MetricSpec:
        measurement = self._measurement or {}
        return spec_for(measurement.get("metric_type") or "")

    @property
    def name(self) -> str:
        measurement = self._measurement
        if measurement is None:
            return "Reading"
        spec = self._spec
        if self._secondary and spec.secondary_label:
            return spec.secondary_label
        return series_label(measurement)

    @property
    def available(self) -> bool:
        return super().available and self._measurement is not None

    @property
    def native_value(self) -> float | None:
        measurement = self._measurement
        if measurement is None:
            return None
        return measurement.get("value2") if self._secondary else measurement.get("value")

    @property
    def native_unit_of_measurement(self) -> str | None:
        measurement = self._measurement
        return normalize_unit(measurement.get("unit")) if measurement else None

    @property
    def device_class(self) -> SensorDeviceClass | None:
        return _device_class(self._spec, self.native_unit_of_measurement)

    @property
    def suggested_display_precision(self) -> int:
        return self._spec.precision

    @property
    def icon(self) -> str | None:
        # An icon would override the device class' own, so only set one when there is
        # no device class to defer to.
        return None if self.device_class else self._spec.icon

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        measurement = self._measurement or {}
        attributes: dict[str, Any] = {
            "measured_at": measurement.get("measured_at"),
            "member": self.coordinator.data.member_name(self._member_id),
            "metric_type": measurement.get("metric_type"),
            "source": measurement.get("source"),
        }
        if measurement.get("source_label"):
            attributes["source_label"] = measurement["source_label"]
        if measurement.get("source_app"):
            attributes["source_app"] = measurement["source_app"]
        if measurement.get("notes"):
            attributes["notes"] = measurement["notes"]
        # Blood pressure reads as a pair; keep the familiar "120/80" available on the
        # systolic entity so a dashboard card or a notification can show it directly.
        if not self._secondary and measurement.get("value2") is not None:
            attributes["value2"] = measurement["value2"]
            attributes["combined"] = f"{measurement['value']:g}/{measurement['value2']:g}"
        return attributes


class DossierMDNextAppointmentSensor(DossierMDEntity, SensorEntity):
    """When this person is next expected somewhere — the natural automation trigger."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "next_appointment"
    _attr_name = "Next appointment"

    def __init__(self, coordinator: DossierMDCoordinator, member_id: str) -> None:
        super().__init__(coordinator, member_id)
        self._attr_unique_id = f"{self._entry_id}:{member_id}:next_appointment"

    @property
    def _next_event(self) -> dict[str, Any] | None:
        return _next_scheduled_event(self.coordinator, self._member_id)

    @property
    def native_value(self) -> datetime.datetime | None:
        event = self._next_event
        return _event_start(event) if event else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        event = self._next_event or {}
        return {
            "title": event.get("title"),
            "event_type": event.get("event_type"),
            "location": event.get("location"),
            "notes": event.get("notes"),
            "member": self.coordinator.data.member_name(self._member_id),
        }


class DossierMDDosesOutstandingSensor(DossierMDEntity, SensorEntity):
    """How many medication/supplement doses are still due today."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:pill"
    _attr_name = "Doses outstanding"

    def __init__(self, coordinator: DossierMDCoordinator, member_id: str) -> None:
        super().__init__(coordinator, member_id)
        self._attr_unique_id = f"{self._entry_id}:{member_id}:doses_outstanding"

    @property
    def native_value(self) -> int:
        return sum(
            outstanding_doses(item)
            for item in self.coordinator.data.supplements_for_member(self._member_id)
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        items = self.coordinator.data.supplements_for_member(self._member_id)
        return {
            "outstanding": [item["name"] for item in items if outstanding_doses(item) > 0],
            "member": self.coordinator.data.member_name(self._member_id),
        }


class DossierMDAdherenceSensor(DossierMDEntity, SensorEntity):
    """Mean 30-day adherence across this person's scheduled regimen."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:clipboard-check-outline"
    _attr_suggested_display_precision = 0
    _attr_name = "Medication adherence"

    def __init__(self, coordinator: DossierMDCoordinator, member_id: str) -> None:
        super().__init__(coordinator, member_id)
        self._attr_unique_id = f"{self._entry_id}:{member_id}:adherence"

    @property
    def native_value(self) -> float | None:
        # `adherence_30d` is null for as-needed items — they have no expected count, so
        # averaging them in would be meaningless.
        scores = [
            item["adherence_30d"]
            for item in self.coordinator.data.supplements_for_member(self._member_id)
            if item.get("adherence_30d") is not None
        ]
        if not scores:
            return None
        return round(100 * sum(scores) / len(scores), 1)


def outstanding_doses(item: dict[str, Any]) -> int:
    """Doses still due today for one regimen item.

    `target_per_day` is null for weekly / as-needed items: those have no daily target,
    so they are only outstanding while nothing has been logged today at all.
    A skipped dose is answered: it is not taken, and no longer due.
    """
    target = item.get("target_per_day")
    skipped = item.get("skipped_today") or 0
    answered = (item.get("doses_today") or 0) + skipped
    if target is None:
        return 0 if item.get("taken_today") or skipped else 1
    return max(0, int(target) - int(answered))


def _event_start(event: dict[str, Any]) -> datetime.datetime | None:
    """A DossierMD event's start as an aware datetime in HA's timezone.

    `scheduled_time` is optional — an all-day event starts at local midnight.
    """
    try:
        day = datetime.date.fromisoformat(event["scheduled_for"])
    except (KeyError, TypeError, ValueError):
        return None
    raw_time = event.get("scheduled_time")
    if raw_time:
        try:
            hour, minute = (int(part) for part in str(raw_time).split(":", 1))
            return dt_util.start_of_local_day(day) + datetime.timedelta(hours=hour, minutes=minute)
        except ValueError:
            pass
    return dt_util.start_of_local_day(day)


def _next_scheduled_event(
    coordinator: DossierMDCoordinator, member_id: str
) -> dict[str, Any] | None:
    now = dt_util.now()
    upcoming = [
        (start, event)
        for event in coordinator.data.events_for_member(member_id)
        if event.get("status") == "scheduled"
        and (start := _event_start(event)) is not None
        and start >= now
    ]
    if not upcoming:
        return None
    return min(upcoming, key=lambda pair: pair[0])[1]
