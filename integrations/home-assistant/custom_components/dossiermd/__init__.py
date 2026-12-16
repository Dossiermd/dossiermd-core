# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""The DossierMD Home Assistant integration.

Reads a family's health data over the public developer API (`/api/v1`) and — with a
write-scoped key — lets Home Assistant push readings back, which is the point: HA already
speaks to scales, blood-pressure cuffs, thermometers and wearables, and DossierMD is where
that history should live.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import DossierMDClient
from .const import CONF_API_KEY, CONF_BASE_URL, DOMAIN
from .coordinator import DossierMDCoordinator
from .services import async_setup_services, async_unload_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CALENDAR,
    Platform.SENSOR,
    Platform.TODO,
]

type DossierMDConfigEntry = ConfigEntry[DossierMDCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: DossierMDConfigEntry) -> bool:
    client = DossierMDClient(
        async_get_clientsession(hass), entry.data[CONF_BASE_URL], entry.data[CONF_API_KEY]
    )
    coordinator = DossierMDCoordinator(hass, entry, client)

    # Raises ConfigEntryNotReady (retry) or ConfigEntryAuthFailed (reauth prompt) by
    # itself — the coordinator already maps the API's errors onto those.
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_options_update))
    async_setup_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DossierMDConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and not hass.config_entries.async_loaded_entries(DOMAIN):
        async_unload_services(hass)
    return unloaded


async def _async_reload_on_options_update(hass: HomeAssistant, entry: DossierMDConfigEntry) -> None:
    """Options change the poll interval and windows, both read at coordinator
    construction — reload so they take effect immediately."""
    await hass.config_entries.async_reload(entry.entry_id)
