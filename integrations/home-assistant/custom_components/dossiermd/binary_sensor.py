# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""Binary sensors — the yes/no states worth automating on: a dose still due, something
in the calendar today, an out-of-range lab result waiting to be looked at."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import DossierMDConfigEntry
from .const import ABNORMAL_LAB_FLAGS
from .coordinator import DossierMDCoordinator
from .entity import DossierMDEntity
from .sensor import outstanding_doses


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DossierMDConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _discover() -> None:
        new: list[BinarySensorEntity] = []
        for member_id in coordinator.data.members:
            if coordinator.has_scope("supplements:read"):
                unique = f"{member_id}:dose_due"
                if unique not in known:
                    known.add(unique)
                    new.append(DossierMDDoseDueBinarySensor(coordinator, member_id))
            if coordinator.has_scope("events:read"):
                unique = f"{member_id}:event_today"
                if unique not in known:
                    known.add(unique)
                    new.append(DossierMDEventTodayBinarySensor(coordinator, member_id))
            if coordinator.has_scope("labs:read"):
                unique = f"{member_id}:abnormal_lab"
                if unique not in known:
                    known.add(unique)
                    new.append(DossierMDAbnormalLabBinarySensor(coordinator, member_id))
        if new:
            async_add_entities(new)

    _discover()
    entry.async_on_unload(coordinator.async_add_listener(_discover))


class DossierMDDoseDueBinarySensor(DossierMDEntity, BinarySensorEntity):
    """On while any scheduled medication or supplement is still due today."""

    _attr_icon = "mdi:pill"
    _attr_name = "Dose due"

    def __init__(self, coordinator: DossierMDCoordinator, member_id: str) -> None:
        super().__init__(coordinator, member_id)
        self._attr_unique_id = f"{self._entry_id}:{member_id}:dose_due"

    @property
    def is_on(self) -> bool:
        return any(
            outstanding_doses(item) > 0
            for item in self.coordinator.data.supplements_for_member(self._member_id)
        )


class DossierMDEventTodayBinarySensor(DossierMDEntity, BinarySensorEntity):
    """On when something is on this person's calendar today and still scheduled."""

    _attr_icon = "mdi:calendar-today"
    _attr_name = "Event today"

    def __init__(self, coordinator: DossierMDCoordinator, member_id: str) -> None:
        super().__init__(coordinator, member_id)
        self._attr_unique_id = f"{self._entry_id}:{member_id}:event_today"

    @property
    def _today_events(self) -> list[dict[str, Any]]:
        today = dt_util.now().date().isoformat()
        return [
            event
            for event in self.coordinator.data.events_for_member(self._member_id)
            if event.get("scheduled_for") == today and event.get("status") == "scheduled"
        ]

    @property
    def is_on(self) -> bool:
        return bool(self._today_events)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"events": [event.get("title") for event in self._today_events]}


class DossierMDAbnormalLabBinarySensor(DossierMDEntity, BinarySensorEntity):
    """On when this person's most recent lab panel carries an out-of-range result.

    Scoped to the LATEST panel on purpose: a flag from a panel that has since been
    repeated and come back normal is history, not a live problem to alert on.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_name = "Abnormal lab result"

    def __init__(self, coordinator: DossierMDCoordinator, member_id: str) -> None:
        super().__init__(coordinator, member_id)
        self._attr_unique_id = f"{self._entry_id}:{member_id}:abnormal_lab"

    @property
    def _latest_panel(self) -> dict[str, Any] | None:
        panels = self.coordinator.data.labs_for_member(self._member_id)
        if not panels:
            return None
        return max(panels, key=lambda panel: panel.get("collected_on") or "")

    @property
    def _abnormal(self) -> list[dict[str, Any]]:
        panel = self._latest_panel
        if panel is None:
            return []
        return [
            result
            for result in panel.get("results") or []
            if (result.get("flag") or "").lower() in ABNORMAL_LAB_FLAGS
        ]

    @property
    def is_on(self) -> bool:
        return bool(self._abnormal)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        panel = self._latest_panel or {}
        return {
            "panel": panel.get("panel_name"),
            "collected_on": panel.get("collected_on"),
            "flagged": [
                f"{result.get('analyte')} ({result.get('flag')})" for result in self._abnormal
            ],
        }
