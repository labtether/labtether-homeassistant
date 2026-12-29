"""Admin service handlers for LabTether two-way Home Assistant triggers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.service import async_register_admin_service
import voluptuous as vol

from .api import LabTetherApiClient
from .const import (
    CONF_ENABLE_RUN_ACTION_SERVICE,
    DEFAULT_ENABLE_RUN_ACTION_SERVICE,
    DOMAIN,
    entry_pref,
    power_scope,
    run_action_allowlist,
)
from .errors import LabTetherApiError, LabTetherPermissionError

SERVICE_RUN_ACTION = "run_action"
SERVICE_RUN_SAVED_ACTION = "run_saved_action"
SERVICE_ACKNOWLEDGE_ALERT = "acknowledge_alert"

# The form shows Device and Action. YAML can name the device by its LabTether ID
# instead, and calls written for older versions can still send the other fields.
SERVICE_RUN_ACTION_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Exclusive("device_id", "device"): cv.string,
            vol.Exclusive("asset_id", "device"): cv.string,
            vol.Required("action"): cv.string,
            vol.Optional("entry_id"): cv.string,
            vol.Optional("connector_id"): cv.string,
            vol.Optional("params"): dict,
        }
    ),
    cv.has_at_least_one_key("device_id", "asset_id"),
)

SERVICE_RUN_SAVED_ACTION_SCHEMA = vol.Schema(
    {
        vol.Required("action_id"): cv.string,
        vol.Optional("entry_id"): cv.string,
    }
)

SERVICE_ACKNOWLEDGE_ALERT_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Exclusive("device_id", "device"): cv.string,
            vol.Exclusive("asset_id", "device"): cv.string,
            vol.Optional("entry_id"): cv.string,
        }
    ),
    cv.has_at_least_one_key("device_id", "asset_id"),
)


def run_action_enabled(entry: ConfigEntry) -> bool:
    """Return whether automation actions are enabled for this config entry."""
    return bool(
        entry_pref(entry, CONF_ENABLE_RUN_ACTION_SERVICE, DEFAULT_ENABLE_RUN_ACTION_SERVICE)
    )


def asset_of_device(
    hass: HomeAssistant,
    device_id: str,
    *,
    device_registry_getter: Callable[[HomeAssistant], Any] = dr.async_get,
) -> tuple[str, str]:
    """Return the entry ID and LabTether ID of a device picked in Home Assistant."""
    device = device_registry_getter(hass).async_get(device_id)
    for identifier in device.identifiers if device is not None else ():
        if identifier[0] != DOMAIN:
            continue
        entry_id, separator, asset_id = identifier[1].partition(":asset:")
        if separator:
            return entry_id, asset_id
    raise vol.Invalid(
        "Pick a VM or container that LabTether added. The hub itself can't run actions."
    )


def _device_label(entry_data: dict[str, Any], asset_id: str) -> str:
    asset = entry_data["coordinator"].data.get_asset(asset_id)
    return str(asset.get("name") or asset_id)


def select_service_target(
    hass: HomeAssistant,
    asset_id: str,
    entry_id: str | None = None,
    *,
    require_run_action_enabled: bool = False,
):
    """Find exactly one loaded entry that owns the requested asset."""
    entries = hass.data.get(DOMAIN, {})

    def eligible(entry_data) -> bool:
        if not require_run_action_enabled:
            return True
        entry = entry_data.get("entry")
        return entry is not None and run_action_enabled(entry)

    requested_entry_id = str(entry_id or "").strip()
    if requested_entry_id:
        entry_data = entries.get(requested_entry_id)
        if entry_data is None or not eligible(entry_data):
            return None
        coordinator = entry_data["coordinator"]
        if coordinator.data.get_asset(asset_id) is None:
            return None
        return entry_data

    matches = [
        entry_data
        for entry_data in entries.values()
        if eligible(entry_data)
        and entry_data["coordinator"].data.get_asset(asset_id) is not None
    ]
    if len(matches) > 1:
        raise vol.Invalid(
            f"More than one hub has the device {asset_id}. Choose it under Device "
            "instead, or set entry_id."
        )
    return matches[0] if matches else None


def select_saved_action_target(
    hass: HomeAssistant,
    action_id: str,
    entry_id: str | None = None,
):
    """Find exactly one loaded enabled entry that owns a saved action."""
    entries = hass.data.get(DOMAIN, {})
    requested_entry_id = str(entry_id or "").strip()
    if requested_entry_id:
        entry_data = entries.get(requested_entry_id)
        if entry_data is None or not run_action_enabled(entry_data["entry"]):
            return None
        return entry_data

    enabled = [
        entry_data
        for entry_data in entries.values()
        if entry_data.get("entry") is not None and run_action_enabled(entry_data["entry"])
    ]
    matching = [
        entry_data
        for entry_data in enabled
        if entry_data["coordinator"].data.get_saved_action(action_id) is not None
    ]
    if len(matching) > 1:
        raise vol.Invalid(
            f"More than one hub has the saved action {action_id}. Set entry_id."
        )
    if len(matching) == 1:
        return matching[0]
    if len(enabled) == 1:
        return enabled[0]
    if len(enabled) > 1:
        raise vol.Invalid(
            f"More than one hub has actions turned on. Set entry_id to run {action_id}."
        )
    return None


def register_run_action_service(
    hass: HomeAssistant,
    *,
    register_admin_service: Callable[..., Any] = async_register_admin_service,
    device_registry_getter: Callable[[HomeAssistant], Any] = dr.async_get,
) -> None:
    """Register labtether.run_action if not already registered."""
    if hass.services.has_service(DOMAIN, SERVICE_RUN_ACTION):
        return

    async def handle_run_action(call: ServiceCall) -> None:
        asset_id = call.data.get("asset_id")
        requested_entry_id = call.data.get("entry_id")
        if asset_id is None:
            requested_entry_id, asset_id = asset_of_device(
                hass, call.data["device_id"], device_registry_getter=device_registry_getter
            )
        action = call.data["action"].strip()
        requested_connector_id = call.data.get("connector_id")
        params = call.data.get("params")

        target = select_service_target(
            hass,
            asset_id,
            requested_entry_id,
            require_run_action_enabled=True,
        )
        if target is None:
            raise vol.Invalid(
                f"No hub with actions turned on has the device {asset_id}. Turn on "
                "Allow actions from automations under Configure, or check the device."
            )

        asset = target["coordinator"].data.get_asset(asset_id)
        source = str(asset.get("source", "")).strip().lower()
        device = _device_label(target, asset_id)
        client: LabTetherApiClient = target["client"]
        allowed_actions = run_action_allowlist(source, getattr(client, "api_version", None))
        if action not in allowed_actions:
            if not allowed_actions:
                raise vol.Invalid(f"Home Assistant can't run actions on {device}.")
            allowed = ", ".join(sorted(allowed_actions))
            raise vol.Invalid(
                f"Home Assistant can't run {action} on {device}. Allowed actions: {allowed}."
            )
        if requested_connector_id is not None and requested_connector_id.strip().lower() != source:
            raise vol.Invalid(f"connector_id must be {source} for {device}, or left out.")
        if params:
            raise vol.Invalid("run_action does not take params. Remove them from the call.")

        try:
            await client.async_run_action(
                asset_id=asset_id,
                action_type="connector_action",
                connector_id=source,
                action_id=action,
                params=params,
            )
        except LabTetherPermissionError as err:
            raise HomeAssistantError(
                "The LabTether API key can't run actions. Use a key with the "
                f"{power_scope(client.api_version)} scope."
            ) from err
        except LabTetherApiError as err:
            raise HomeAssistantError(f"Could not run {action} on {device}: {err}") from err

    register_admin_service(
        hass,
        DOMAIN,
        SERVICE_RUN_ACTION,
        handle_run_action,
        schema=SERVICE_RUN_ACTION_SCHEMA,
    )


def register_trigger_services(
    hass: HomeAssistant,
    *,
    register_admin_service: Callable[..., Any] = async_register_admin_service,
    device_registry_getter: Callable[[HomeAssistant], Any] = dr.async_get,
) -> None:
    """Register saved-action and alert-acknowledgement services."""
    if not hass.services.has_service(DOMAIN, SERVICE_RUN_SAVED_ACTION):
        async def handle_run_saved_action(call: ServiceCall) -> None:
            action_id = call.data["action_id"].strip()
            if not action_id:
                raise vol.Invalid("Enter a saved action ID.")
            target = select_saved_action_target(hass, action_id, call.data.get("entry_id"))
            if target is None:
                raise vol.Invalid(
                    f"No hub with actions turned on can run saved action {action_id}. "
                    "Turn on Allow actions from automations under Configure."
                )
            client: LabTetherApiClient = target["client"]
            try:
                await client.async_run_saved_action(action_id)
            except LabTetherPermissionError as err:
                raise HomeAssistantError(
                    "The LabTether API key can't run saved actions. Use a key with the "
                    "actions:run scope."
                ) from err
            except LabTetherApiError as err:
                raise HomeAssistantError(
                    f"Could not run saved action {action_id}: {err}"
                ) from err
            await target["coordinator"].async_request_refresh()

        register_admin_service(
            hass,
            DOMAIN,
            SERVICE_RUN_SAVED_ACTION,
            handle_run_saved_action,
            schema=SERVICE_RUN_SAVED_ACTION_SCHEMA,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_ACKNOWLEDGE_ALERT):
        async def handle_acknowledge_alert(call: ServiceCall) -> None:
            asset_id = call.data.get("asset_id")
            requested_entry_id = call.data.get("entry_id")
            if asset_id is None:
                requested_entry_id, asset_id = asset_of_device(
                    hass, call.data["device_id"], device_registry_getter=device_registry_getter
                )
            target = select_service_target(
                hass,
                asset_id,
                requested_entry_id,
                require_run_action_enabled=True,
            )
            if target is None:
                raise vol.Invalid(
                    f"No hub with actions turned on has the device {asset_id}. Turn on "
                    "Allow actions from automations under Configure, or check the device."
                )
            device = _device_label(target, asset_id)
            client: LabTetherApiClient = target["client"]
            try:
                await client.async_acknowledge_alert(asset_id)
            except LabTetherPermissionError as err:
                raise HomeAssistantError(
                    "The LabTether API key can't acknowledge alerts. Use a key with the "
                    "alerts:write scope."
                ) from err
            except LabTetherApiError as err:
                raise HomeAssistantError(
                    f"Could not acknowledge alert on {device}: {err}"
                ) from err
            await target["coordinator"].async_request_refresh()

        register_admin_service(
            hass,
            DOMAIN,
            SERVICE_ACKNOWLEDGE_ALERT,
            handle_acknowledge_alert,
            schema=SERVICE_ACKNOWLEDGE_ALERT_SCHEMA,
        )


def sync_services(
    hass: HomeAssistant,
    *,
    register_admin_service: Callable[..., Any] = async_register_admin_service,
    device_registry_getter: Callable[[HomeAssistant], Any] = dr.async_get,
) -> None:
    """Keep integration admin services registered only while an entry enables them."""
    entries = hass.data.get(DOMAIN, {})
    if any(run_action_enabled(entry_data["entry"]) for entry_data in entries.values()):
        register_run_action_service(
            hass,
            register_admin_service=register_admin_service,
            device_registry_getter=device_registry_getter,
        )
        register_trigger_services(
            hass,
            register_admin_service=register_admin_service,
            device_registry_getter=device_registry_getter,
        )
    else:
        for name in (SERVICE_RUN_ACTION, SERVICE_RUN_SAVED_ACTION, SERVICE_ACKNOWLEDGE_ALERT):
            if hass.services.has_service(DOMAIN, name):
                hass.services.async_remove(DOMAIN, name)
