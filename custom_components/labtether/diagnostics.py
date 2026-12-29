"""Diagnostics download without addresses, keys or device names."""

from __future__ import annotations

from collections import Counter

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import (
    CONF_ALLOW_INSECURE_HTTP,
    CONF_CA_CERTIFICATE,
    CONF_ENABLE_RUN_ACTION_SERVICE,
    CONF_IGNORE_CERT_ERRORS,
    CONF_IMPORT_BINARY_SENSORS,
    CONF_IMPORT_SENSORS,
    CONF_IMPORT_SWITCHES,
    CONF_SCAN_INTERVAL,
    DOMAIN,
    entry_pref,
)

_SETTINGS = (
    CONF_IMPORT_BINARY_SENSORS,
    CONF_IMPORT_SENSORS,
    CONF_IMPORT_SWITCHES,
    CONF_ENABLE_RUN_ACTION_SERVICE,
    CONF_SCAN_INTERVAL,
    CONF_IGNORE_CERT_ERRORS,
    CONF_ALLOW_INSECURE_HTTP,
)


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    """Return versions, settings and counts for a bug report."""
    integration = await async_get_integration(hass, DOMAIN)
    report = {
        "integration_version": str(integration.version),
        "settings": {
            **{key: entry_pref(entry, key, None) for key in _SETTINGS},
            "ca_certificate_set": bool(entry.data.get(CONF_CA_CERTIFICATE)),
        },
    }
    loaded = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if loaded is None:
        return report
    coordinator = loaded["coordinator"]
    data = coordinator.data
    event_stream = loaded.get("event_stream")
    return {
        **report,
        "hub": {
            "version": loaded["client"].hub_version,
            "api_version": loaded["client"].api_version,
            "last_update_succeeded": coordinator.last_update_success,
            "websocket_status": event_stream.status if event_stream is not None else "inactive",
        },
        "devices": dict(
            Counter(
                f"{asset.get('source') or 'unknown'} {asset.get('type') or 'unknown'}: "
                f"{asset.get('status') or 'unknown'}"
                for asset in data.assets
            )
        ),
        "devices_with_usage": len(data.metrics),
        "firing_alerts": data.firing_alerts_count,
        "saved_actions": len(getattr(data, "saved_actions", ())),
    }
