# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""The polling coordinator: one refresh fans out to the handful of `/api/v1` reads
every platform in this integration is built from."""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    DossierMDAuthError,
    DossierMDClient,
    DossierMDError,
    DossierMDRateLimitError,
    gather_optional,
)
from .const import (
    CONF_ACTIVE_DAYS,
    CONF_CALENDAR_DAYS,
    CONF_SCAN_INTERVAL,
    DEFAULT_ACTIVE_DAYS,
    DEFAULT_CALENDAR_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    series_key,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class DossierMDData:
    """One snapshot of the bound family, as the entities consume it."""

    members: dict[str, dict[str, Any]] = field(default_factory=dict)
    # series_key() -> the newest reading of that series.
    measurements: dict[str, dict[str, Any]] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    supplements: list[dict[str, Any]] = field(default_factory=list)
    labs: list[dict[str, Any]] = field(default_factory=list)

    def member_name(self, member_id: str) -> str:
        member = self.members.get(member_id)
        return member["display_name"] if member else "Unknown"

    def series_for_member(self, member_id: str) -> list[dict[str, Any]]:
        return [m for m in self.measurements.values() if m["member_id"] == member_id]

    def events_for_member(self, member_id: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["member_id"] == member_id]

    def supplements_for_member(self, member_id: str) -> list[dict[str, Any]]:
        """Active, non-finished regimen items — what a person is actually taking now."""
        return [
            s
            for s in self.supplements
            if s["member_id"] == member_id and s.get("active") and not s.get("course_complete")
        ]

    def labs_for_member(self, member_id: str) -> list[dict[str, Any]]:
        return [panel for panel in self.labs if panel["member_id"] == member_id]


class DossierMDCoordinator(DataUpdateCoordinator[DossierMDData]):
    """Polls `/api/v1` and holds the snapshot every entity reads from."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: DossierMDClient) -> None:
        options = entry.options
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=datetime.timedelta(
                minutes=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
        )
        self.client = client
        self.entry = entry
        self.scopes: set[str] = set()
        self.family_id: str = ""

    @property
    def calendar_days(self) -> int:
        return self.entry.options.get(CONF_CALENDAR_DAYS, DEFAULT_CALENDAR_DAYS)

    @property
    def active_days(self) -> int:
        return self.entry.options.get(CONF_ACTIVE_DAYS, DEFAULT_ACTIVE_DAYS)

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    async def _async_update_data(self) -> DossierMDData:
        try:
            # whoami is cheap and re-confirms the token every poll: a revoked key or a
            # scope narrowed in the app takes effect on the next refresh, not on restart.
            identity = await self.client.whoami()
            self.scopes = set(identity.get("scopes") or [])
            self.family_id = str(identity.get("family_id") or "")

            # Home Assistant's configured timezone, not the host's — "today" has to mean
            # the same day here as it does everywhere else in HA.
            today = dt_util.now().date()
            results = await gather_optional(
                members=self.client.members(),
                measurements=(
                    self.client.latest_measurements(self.active_days)
                    if self.has_scope("measurements:read")
                    else _none()
                ),
                events=(
                    self.client.events(
                        start=(today - datetime.timedelta(days=1)).isoformat(),
                        end=(today + datetime.timedelta(days=self.calendar_days)).isoformat(),
                    )
                    if self.has_scope("events:read")
                    else _none()
                ),
                supplements=(
                    self.client.supplements() if self.has_scope("supplements:read") else _none()
                ),
                labs=self.client.labs() if self.has_scope("labs:read") else _none(),
            )
        except DossierMDAuthError as err:
            # Sends the entry to Home Assistant's reauth flow instead of just retrying.
            raise ConfigEntryAuthFailed(str(err)) from err
        except DossierMDRateLimitError as err:
            raise UpdateFailed(f"rate limited; retrying next interval: {err}") from err
        except DossierMDError as err:
            raise UpdateFailed(str(err)) from err

        return DossierMDData(
            members={str(m["id"]): m for m in (results["members"] or [])},
            measurements={series_key(m): m for m in (results["measurements"] or [])},
            events=list(results["events"] or []),
            supplements=list(results["supplements"] or []),
            labs=list(results["labs"] or []),
        )


async def _none() -> None:
    """Placeholder awaitable for a domain this token can't read."""
    return None
