# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""A to-do list per person holding today's medications and supplements.

This is the integration's best two-way surface: the list shows what is still due today,
and ticking an item off in Home Assistant logs a real intake in DossierMD. So a wall
tablet in the kitchen, a voice assistant, or an NFC tag on the pill box all become ways
to record a dose — without opening the app.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DossierMDConfigEntry
from .api import DossierMDError
from .coordinator import DossierMDCoordinator
from .entity import DossierMDEntity
from .sensor import outstanding_doses

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DossierMDConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if not coordinator.has_scope("supplements:read"):
        return
    known: set[str] = set()

    @callback
    def _discover() -> None:
        new: list[DossierMDDoseList] = []
        for member_id in coordinator.data.members:
            if member_id not in known:
                known.add(member_id)
                new.append(DossierMDDoseList(coordinator, member_id))
        if new:
            async_add_entities(new)

    _discover()
    entry.async_on_unload(coordinator.async_add_listener(_discover))


class DossierMDDoseList(DossierMDEntity, TodoListEntity):
    """Today's doses for one person."""

    _attr_name = "Medications & supplements"
    _attr_icon = "mdi:pill-multiple"

    def __init__(self, coordinator: DossierMDCoordinator, member_id: str) -> None:
        super().__init__(coordinator, member_id)
        self._attr_unique_id = f"{self._entry_id}:{member_id}:doses"

    @property
    def supported_features(self) -> TodoListEntityFeature | int:
        # Ticking an item logs a dose, so the list is only interactive with a write key.
        # The item set itself is the regimen — it is never added to or deleted from here.
        if self.coordinator.has_scope("supplements:write"):
            return TodoListEntityFeature.UPDATE_TODO_ITEM
        return TodoListEntityFeature(0)

    @property
    def todo_items(self) -> list[TodoItem]:
        items: list[TodoItem] = []
        for regimen_item in self.coordinator.data.supplements_for_member(self._member_id):
            outstanding = outstanding_doses(regimen_item)
            items.append(
                TodoItem(
                    uid=str(regimen_item["id"]),
                    summary=_summary(regimen_item),
                    description=_description(regimen_item, outstanding),
                    status=(
                        TodoItemStatus.NEEDS_ACTION if outstanding > 0 else TodoItemStatus.COMPLETED
                    ),
                )
            )
        return items

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Tick an item -> log one dose against that regimen item."""
        if item.status != TodoItemStatus.COMPLETED:
            # There is no "un-log" on the public API, and silently reverting would look
            # like a bug. Say so, and point at where a mistaken dose is actually removed.
            raise ServiceValidationError(
                "A logged dose can only be removed in the DossierMD app "
                "(the supplement's dose chips for today)."
            )
        regimen_item = next(
            (
                candidate
                for candidate in self.coordinator.data.supplements_for_member(self._member_id)
                if str(candidate["id"]) == item.uid
            ),
            None,
        )
        if regimen_item is None:
            raise ServiceValidationError("that item is no longer in the regimen")
        if outstanding_doses(regimen_item) <= 0:
            # Already at target for today — do not quietly log an extra dose just
            # because the UI round-tripped an item that was already complete.
            return

        try:
            await self.coordinator.client.log_dose(item.uid, {"source": "home_assistant"})
        except DossierMDError as err:
            raise HomeAssistantError(f"could not log the dose: {err}") from err
        await self.coordinator.async_request_refresh()


def _summary(regimen_item: dict[str, Any]) -> str:
    """Name plus the dose, so the list reads like the label on the box."""
    name = regimen_item.get("name") or "Supplement"
    dose = regimen_item.get("dose")
    unit = regimen_item.get("dose_unit") or ""
    if dose is None:
        return name
    return f"{name} — {dose:g}{(' ' + unit) if unit else ''}".strip()


def _description(regimen_item: dict[str, Any], outstanding: int) -> str | None:
    parts: list[str] = []
    if regimen_item.get("timing"):
        parts.append(str(regimen_item["timing"]).replace("_", " ").capitalize())
    if regimen_item.get("intake_timing"):
        parts.append(str(regimen_item["intake_timing"]).replace("_", " "))
    target = regimen_item.get("target_per_day")
    if target:
        parts.append(f"{regimen_item.get('doses_today') or 0} of {target} taken today")
    if skipped := regimen_item.get("skipped_today"):
        parts.append(f"{skipped} skipped")
    if outstanding > 1:
        parts.append(f"{outstanding} still due")
    if regimen_item.get("days_remaining") is not None:
        parts.append(f"course: {regimen_item['days_remaining']} day(s) left")
    return " · ".join(parts) or None
