# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""Config-entry diagnostics.

Health data is the whole point of this integration, so the download is aggressively
redacted: it reports the SHAPE of what was fetched (counts, which series exist, which
scopes the key holds) and never a value, a name, a note or the token.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import DossierMDConfigEntry
from .const import CONF_BASE_URL


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DossierMDConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    data = coordinator.data
    return {
        "base_url": entry.data.get(CONF_BASE_URL),
        "scopes": sorted(coordinator.scopes),
        "update_interval_seconds": (
            coordinator.update_interval.total_seconds() if coordinator.update_interval else None
        ),
        "last_update_success": coordinator.last_update_success,
        "counts": {
            "members": len(data.members),
            "measurement_series": len(data.measurements),
            "events": len(data.events),
            "supplements": len(data.supplements),
            "lab_panels": len(data.labs),
        },
        # Metric types only — never a member name, a reading, or a custom metric name
        # (a user's own label for a series can itself be revealing).
        "metric_types": sorted({str(m.get("metric_type")) for m in data.measurements.values()}),
        "event_types": sorted({str(e.get("event_type")) for e in data.events}),
    }
