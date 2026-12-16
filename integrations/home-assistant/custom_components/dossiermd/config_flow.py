# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""Config + options + reauth flows.

Setup is deliberately two fields — server URL and a personal access token. The token
already carries the family binding, the scopes, and the role ceiling (resolved
server-side at mint time), so there is nothing else for the user to choose here: what
this integration can see is exactly what they granted the key in the app.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .api import (
    DossierMDAuthError,
    DossierMDClient,
    DossierMDError,
    normalize_base_url,
)
from .const import (
    CONF_ACTIVE_DAYS,
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_CALENDAR_DAYS,
    CONF_SCAN_INTERVAL,
    DEFAULT_ACTIVE_DAYS,
    DEFAULT_CALENDAR_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
    REQUIRED_SCOPE,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_BASE_URL): str,
        vol.Required(CONF_API_KEY): str,
    }
)


async def _validate(hass, base_url: str, api_key: str) -> dict[str, Any]:
    """Confirm the token works and return its identity (`/whoami`)."""
    client = DossierMDClient(async_get_clientsession(hass), base_url, api_key)
    return await client.whoami()


class DossierMDConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a DossierMD family to Home Assistant."""

    VERSION = 1

    def __init__(self) -> None:
        self._reauth_entry: ConfigEntry | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                base_url = normalize_base_url(user_input[CONF_BASE_URL])
            except ValueError:
                errors["base"] = "invalid_url"
            else:
                try:
                    identity = await _validate(self.hass, base_url, user_input[CONF_API_KEY])
                except DossierMDAuthError:
                    errors["base"] = "invalid_auth"
                except DossierMDError:
                    errors["base"] = "cannot_connect"
                else:
                    if REQUIRED_SCOPE not in (identity.get("scopes") or []):
                        # Every entity hangs off a person, and the roster needs this
                        # scope. Without it the integration would set up and then sit
                        # there empty — better to say so now than look broken later.
                        errors["base"] = "missing_profile_scope"
                    else:
                        # One entry per (server, family): the same family added twice
                        # would duplicate every entity. A key for ANOTHER family is fine.
                        await self.async_set_unique_id(f"{base_url}::{identity['family_id']}")
                        self._abort_if_unique_id_configured()
                        return self.async_create_entry(
                            title=identity.get("email") or "DossierMD",
                            data={
                                CONF_BASE_URL: base_url,
                                CONF_API_KEY: user_input[CONF_API_KEY],
                            },
                        )

        return self.async_show_form(step_id="user", data_schema=STEP_USER_SCHEMA, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Entered when a refresh 401s — the key was revoked, expired, or the owner
        lost access to the family. Only the token is re-asked; the server stays."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._reauth_entry
        if entry is None:
            # Only reachable if the entry was deleted while the prompt was open.
            return self.async_abort(reason="reauth_failed")
        errors: dict[str, str] = {}
        base_url = entry.data[CONF_BASE_URL]
        if user_input is not None:
            try:
                identity = await _validate(self.hass, base_url, user_input[CONF_API_KEY])
            except DossierMDAuthError:
                errors["base"] = "invalid_auth"
            except DossierMDError:
                errors["base"] = "cannot_connect"
            else:
                # A replacement key must point at the SAME family, or every entity in
                # this entry would silently start reporting a different person's data.
                if f"{base_url}::{identity['family_id']}" != entry.unique_id:
                    errors["base"] = "wrong_family"
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        data={**entry.data, CONF_API_KEY: user_input[CONF_API_KEY]},
                    )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_API_KEY): str}),
            description_placeholders={"base_url": base_url},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return DossierMDOptionsFlow()


class DossierMDOptionsFlow(OptionsFlow):
    """Polling cadence and how much history/lookahead to surface."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={key: int(value) for key, value in user_input.items()}
            )

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL, max=1440, mode=NumberSelectorMode.BOX
                    )
                ),
                vol.Required(
                    CONF_CALENDAR_DAYS,
                    default=options.get(CONF_CALENDAR_DAYS, DEFAULT_CALENDAR_DAYS),
                ): NumberSelector(
                    NumberSelectorConfig(min=1, max=730, mode=NumberSelectorMode.BOX)
                ),
                vol.Required(
                    CONF_ACTIVE_DAYS,
                    default=options.get(CONF_ACTIVE_DAYS, DEFAULT_ACTIVE_DAYS),
                ): NumberSelector(
                    NumberSelectorConfig(min=1, max=3650, mode=NumberSelectorMode.BOX)
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
