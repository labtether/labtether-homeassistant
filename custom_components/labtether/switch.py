"""Switch platform for LabTether (VM/container power control)."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    ACTIVE_ASSET_STATUSES,
    INACTIVE_ASSET_STATUSES,
    DOMAIN,
    CONF_IMPORT_SWITCHES,
    DEFAULT_IMPORT_SWITCHES,
    asset_is_on,
    asset_is_switchable,
    entry_pref,
    power_action_sources,
    power_scope,
)
from .api import LabTetherApiError, LabTetherPermissionError
from .coordinator import LabTetherCoordinator
from .entity import LabTetherEntity

_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 1

# LabTether runs a power action in the background: a Docker container changes
# within seconds, a VM after its guest shuts down. Until the Hub reports the new
# state (or this long passes) the switch shows the state the user asked for,
# instead of flipping back to the old one until the next poll.
PENDING_POWER_SECONDS = 120

# Map asset source to connector ID and action naming. Proxmox "stop" is the
# Hub's force stop, so the switch asks the guest to shut down instead; force
# stop stays an explicit action in LabTether or labtether.run_action.
_ACTION_MAP = {
    "proxmox": {"start": "vm.start", "stop": "vm.shutdown", "connector_id": "proxmox"},
    "truenas": {"start": "vm.start", "stop": "vm.stop", "connector_id": "truenas"},
    "docker": {"start": "container.start", "stop": "container.stop", "connector_id": "docker"},
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up LabTether switches."""
    if not entry_pref(entry, CONF_IMPORT_SWITCHES, DEFAULT_IMPORT_SWITCHES):
        return

    coordinator: LabTetherCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    entities: list[SwitchEntity] = []
    known_asset_ids: set[str] = set()

    def _switchable_asset_ids() -> set[str]:
        api_version = getattr(coordinator.api, "api_version", None)
        return {
            asset["id"]
            for asset in coordinator.data.assets
            if asset_is_switchable(asset, api_version) and "id" in asset
        }

    api_version = getattr(coordinator.api, "api_version", None)
    for asset in coordinator.data.assets:
        if asset_is_switchable(asset, api_version) and "id" in asset:
            entities.append(LabTetherPowerSwitch(coordinator, asset["id"]))
            known_asset_ids.add(asset["id"])

    async_add_entities(entities)

    @callback
    def _async_add_new_entities() -> None:
        nonlocal known_asset_ids
        current_asset_ids = _switchable_asset_ids()
        new_asset_ids = sorted(current_asset_ids - known_asset_ids)
        known_asset_ids = current_asset_ids
        if not new_asset_ids:
            return
        async_add_entities([LabTetherPowerSwitch(coordinator, asset_id) for asset_id in new_asset_ids])

    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_entities))


class LabTetherPowerSwitch(LabTetherEntity, SwitchEntity):
    """Switch to start/stop a VM or container."""

    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_translation_key = "power"

    def __init__(self, coordinator: LabTetherCoordinator, asset_id: str) -> None:
        super().__init__(coordinator, asset_id)
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_{asset_id}_power"
        self._pending_on: bool | None = None
        self._pending_until = 0.0

    def _reported_on(self) -> bool | None:
        """Return whether the Hub reports the asset as running, if it can tell."""
        asset = self._asset
        return False if asset is None else asset_is_on(asset)

    @property
    def available(self) -> bool:
        """Unavailable while the Hub can't reach the device.

        When a Docker host's agent goes away, the Hub marks its containers
        offline but keeps the last state the agent reported. A container whose
        last state is running is then not known to be off.
        """
        if not super().available:
            return False
        return not self._hub_lost_contact()

    def _hub_lost_contact(self) -> bool:
        asset = self._asset
        if asset is None:
            return False
        status = str(asset.get("status", "")).strip().lower()
        if status not in INACTIVE_ASSET_STATUSES:
            return False
        metadata = asset.get("metadata")
        if not isinstance(metadata, Mapping):
            return False
        last_state = str(metadata.get("state", "")).strip().lower()
        return last_state in ACTIVE_ASSET_STATUSES

    @property
    def is_on(self) -> bool | None:
        """Return the requested state while an action runs, else the Hub's."""
        if self._pending_on is not None and time.monotonic() < self._pending_until:
            return self._pending_on
        return self._reported_on()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Stop showing the requested state once the Hub reports it or time is up."""
        if self._pending_on is not None and (
            self._reported_on() == self._pending_on
            or time.monotonic() >= self._pending_until
        ):
            self._pending_on = None
        super()._handle_coordinator_update()

    async def async_turn_on(self, **kwargs) -> None:
        """Start the VM/container."""
        await self._async_run_power_action("start")

    async def async_turn_off(self, **kwargs) -> None:
        """Shut down the VM/container."""
        await self._async_run_power_action("stop")

    async def _async_run_power_action(self, verb: str) -> None:
        await self._async_require_admin()
        actions = self._power_actions()
        name = str(self._asset.get("name") or self._asset_id)
        try:
            await self.coordinator.api.async_run_action(
                asset_id=self._asset_id,
                action_type="connector_action",
                connector_id=actions["connector_id"],
                action_id=actions[verb],
            )
        except LabTetherPermissionError as err:
            raise HomeAssistantError(
                "The LabTether API key can't control power. Use a key with the "
                f"{power_scope(self.coordinator.api.api_version)} scope."
            ) from err
        except LabTetherApiError as err:
            action = "start" if verb == "start" else "shut down"
            raise HomeAssistantError(f"Could not {action} {name}: {err}") from err
        self._pending_on = verb == "start"
        self._pending_until = time.monotonic() + PENDING_POWER_SECONDS
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def _async_require_admin(self) -> None:
        """Limit power control to administrators, like labtether.run_action.

        Calls without a user, such as automations, are allowed.
        """
        context = self._context
        user_id = context.user_id if context is not None else None
        if user_id is None:
            return
        user = await self.hass.auth.async_get_user(user_id)
        if user is None or not user.is_admin:
            raise Unauthorized(
                context=context, entity_id=self.entity_id, permission=POLICY_CONTROL
            )

    def _power_actions(self) -> dict[str, str]:
        """Return the current asset action contract or fail visibly."""
        asset = self._asset
        if asset is None:
            raise HomeAssistantError("This device is no longer in LabTether.")
        source = str(asset.get("source", "")).strip().lower()
        api_version = getattr(self.coordinator.api, "api_version", None)
        actions = (
            _ACTION_MAP.get(source)
            if source in power_action_sources(api_version)
            else None
        )
        if actions is None:
            raise HomeAssistantError("LabTether can no longer control power for this device.")
        if source == "proxmox" and asset.get("type") == "container":
            return {"start": "ct.start", "stop": "ct.shutdown", "connector_id": source}
        return actions
