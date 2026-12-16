# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""A Home Assistant calendar per person, backed by DossierMD's appointments, tests,
vaccinations and reminders.

Puts health appointments on the same dashboard as everything else in the house, and —
because the calendar is a first-class HA entity — makes them usable as automation
triggers ("announce tomorrow's appointment at dinner time").
"""

from __future__ import annotations

import datetime
import logging
from typing import Any

from homeassistant.components.calendar import (
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import DossierMDConfigEntry
from .api import DossierMDError
from .coordinator import DossierMDCoordinator
from .entity import DossierMDEntity

_LOGGER = logging.getLogger(__name__)

# A DossierMD event carries a start time but no duration — it is a point in the day, not
# a booking with an end. Give timed events a nominal block so they render as normal
# calendar entries rather than zero-length slivers.
DEFAULT_EVENT_MINUTES = 60


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DossierMDConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if not coordinator.has_scope("events:read"):
        return
    known: set[str] = set()

    @callback
    def _discover() -> None:
        new: list[DossierMDCalendar] = []
        for member_id in coordinator.data.members:
            if member_id not in known:
                known.add(member_id)
                new.append(DossierMDCalendar(coordinator, member_id))
        if new:
            async_add_entities(new)

    _discover()
    entry.async_on_unload(coordinator.async_add_listener(_discover))


class DossierMDCalendar(DossierMDEntity, CalendarEntity):
    """One person's health calendar."""

    _attr_name = "Health calendar"

    def __init__(self, coordinator: DossierMDCoordinator, member_id: str) -> None:
        super().__init__(coordinator, member_id)
        self._attr_unique_id = f"{self._entry_id}:{member_id}:calendar"

    @property
    def supported_features(self) -> CalendarEntityFeature | int:
        # Only advertise creation when the key can actually write, so the UI does not
        # offer an action that would fail at the API.
        if self.coordinator.has_scope("events:write"):
            return CalendarEntityFeature.CREATE_EVENT
        return CalendarEntityFeature(0)

    @property
    def event(self) -> CalendarEvent | None:
        """The next upcoming event — what HA shows as the entity's state."""
        now = dt_util.now()
        upcoming = sorted(
            (
                calendar_event
                for raw in self.coordinator.data.events_for_member(self._member_id)
                if raw.get("status") == "scheduled"
                and (calendar_event := _to_calendar_event(raw)) is not None
                and _end_as_datetime(calendar_event) > now
            ),
            key=lambda item: _start_as_datetime(item),
        )
        return upcoming[0] if upcoming else None

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime.datetime,
        end_date: datetime.datetime,
    ) -> list[CalendarEvent]:
        """Events in an arbitrary range.

        Fetched straight from the API rather than the coordinator snapshot: HA asks for
        whatever window the user is looking at, which is regularly wider than the
        lookahead the coordinator polls.
        """
        try:
            raw_events = await self.coordinator.client.events(
                start=dt_util.as_local(start_date).date().isoformat(),
                end=dt_util.as_local(end_date).date().isoformat(),
            )
        except DossierMDError as err:
            raise HomeAssistantError(f"could not load DossierMD events: {err}") from err

        return [
            calendar_event
            for raw in raw_events
            if str(raw.get("member_id")) == self._member_id
            and (calendar_event := _to_calendar_event(raw)) is not None
        ]

    async def async_create_event(self, **kwargs: Any) -> None:
        """Create an event from Home Assistant's calendar UI."""
        start = kwargs.get("dtstart")
        summary = kwargs.get("summary")
        if start is None or not summary:
            raise HomeAssistantError("an event needs a start and a title")

        if isinstance(start, datetime.datetime):
            local_start = dt_util.as_local(start)
            scheduled_for = local_start.date().isoformat()
            scheduled_time = local_start.strftime("%H:%M")
        else:
            scheduled_for = start.isoformat()
            scheduled_time = None

        payload = {
            "member_id": self._member_id,
            "title": summary,
            "scheduled_for": scheduled_for,
            "scheduled_time": scheduled_time,
            "event_type": "appointment",
            "notes": kwargs.get("description"),
            "location": kwargs.get("location"),
        }
        try:
            await self.coordinator.client.create_event(
                {k: v for k, v in payload.items() if v is not None}
            )
        except DossierMDError as err:
            raise HomeAssistantError(f"could not create the event: {err}") from err
        await self.coordinator.async_request_refresh()


def _to_calendar_event(raw: dict[str, Any]) -> CalendarEvent | None:
    """Map a DossierMD event onto HA's calendar shape.

    An event without a time is an all-day entry (HA's convention: `date` objects, end
    exclusive); one with a time gets a nominal block.
    """
    try:
        day = datetime.date.fromisoformat(raw["scheduled_for"])
    except (KeyError, TypeError, ValueError):
        _LOGGER.debug("dossiermd: skipping event with an unusable date: %s", raw.get("id"))
        return None

    title = raw.get("title") or "Health event"
    description_parts = [
        part for part in (raw.get("notes"), _type_line(raw), _status_line(raw)) if part
    ]
    common = {
        "summary": title,
        "description": "\n".join(description_parts) or None,
        "location": raw.get("location"),
        "uid": str(raw.get("id")) if raw.get("id") else None,
    }

    raw_time = raw.get("scheduled_time")
    if raw_time:
        try:
            hour, minute = (int(part) for part in str(raw_time).split(":", 1))
        except ValueError:
            hour = minute = 0
        start = dt_util.start_of_local_day(day) + datetime.timedelta(hours=hour, minutes=minute)
        return CalendarEvent(
            start=start,
            end=start + datetime.timedelta(minutes=DEFAULT_EVENT_MINUTES),
            **common,
        )
    return CalendarEvent(start=day, end=day + datetime.timedelta(days=1), **common)


def _type_line(raw: dict[str, Any]) -> str | None:
    event_type = raw.get("event_type")
    return f"Type: {str(event_type).replace('_', ' ')}" if event_type else None


def _status_line(raw: dict[str, Any]) -> str | None:
    status = raw.get("status")
    return f"Status: {status}" if status and status != "scheduled" else None


def _start_as_datetime(event: CalendarEvent) -> datetime.datetime:
    if isinstance(event.start, datetime.datetime):
        return dt_util.as_local(event.start)
    return dt_util.start_of_local_day(event.start)


def _end_as_datetime(event: CalendarEvent) -> datetime.datetime:
    if isinstance(event.end, datetime.datetime):
        return dt_util.as_local(event.end)
    return dt_util.start_of_local_day(event.end)
