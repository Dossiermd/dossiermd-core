# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""Shared entity base: every entity belongs to a Home Assistant *device* representing
one tracked person, so the UI groups a person's vitals, calendar, and medication list
together the way the app does."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import DossierMDCoordinator


class DossierMDEntity(CoordinatorEntity[DossierMDCoordinator]):
    """Base for every DossierMD entity, scoped to one family member."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: DossierMDCoordinator, member_id: str) -> None:
        super().__init__(coordinator)
        self._member_id = member_id
        self._entry_id = coordinator.entry.entry_id

    @property
    def _member(self) -> dict:
        return self.coordinator.data.members.get(self._member_id, {})

    @property
    def device_info(self) -> DeviceInfo:
        member = self._member
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._entry_id}:{self._member_id}")},
            name=member.get("display_name") or "DossierMD person",
            manufacturer="DossierMD",
            model="Family member",
            configuration_url=f"{self.coordinator.client.base_url}/people/{self._member_id}",
        )

    @property
    def available(self) -> bool:
        # A person removed from the family (or a token narrowed to fewer people) should
        # go unavailable rather than freeze on a stale last value.
        return super().available and self._member_id in self.coordinator.data.members
