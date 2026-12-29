"""Button platform for LabTether saved actions (Hub 3.0)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_ENABLE_RUN_ACTION_SERVICE,
    DEFAULT_ENABLE_RUN_ACTION_SERVICE,
    DOMAIN,
    entry_pref,
)
from .coordinator import LabTetherCoordinator
from .entity import LabTetherHubEntity
from .errors import LabTetherApiError, LabTetherPermissionError

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up LabTether saved-action buttons when automation actions are enabled."""
    if not entry_pref(entry, CONF_ENABLE_RUN_ACTION_SERVICE, DEFAULT_ENABLE_RUN_ACTION_SERVICE):
        return

    coordinator: LabTetherCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    known_action_ids: set[str] = set()

    def _action_ids() -> set[str]:
        return {
            action["id"]
            for action in getattr(coordinator.data, "saved_actions", ())
            if isinstance(action.get("id"), str) and action["id"]
        }

    initial = sorted(_action_ids())
    known_action_ids.update(initial)
    if initial:
        async_add_entities(
            [LabTetherSavedActionButton(coordinator, action_id) for action_id in initial]
        )

    @callback
    def _async_add_new_buttons() -> None:
        nonlocal known_action_ids
        current = _action_ids()
        added = sorted(current - known_action_ids)
        known_action_ids = current
        if added:
            async_add_entities(
                [LabTetherSavedActionButton(coordinator, action_id) for action_id in added]
            )

    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_buttons))


class LabTetherSavedActionButton(LabTetherHubEntity, ButtonEntity):
    """Button that triggers one saved action on a LabTether 3.0 Hub."""

    _attr_icon = "mdi:play-circle-outline"

    def __init__(self, coordinator: LabTetherCoordinator, action_id: str) -> None:
        super().__init__(coordinator)
        self._action_id = action_id
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_action_{action_id}"

    @property
    def _action(self) -> Mapping[str, Any] | None:
        return self.coordinator.data.get_saved_action(self._action_id)

    @property
    def name(self) -> str:
        """Return the saved action's name."""
        action = self._action
        if action is not None and action.get("name"):
            return str(action["name"])
        return self._action_id

    @property
    def available(self) -> bool:
        """Return True while the saved action exists on the Hub."""
        return self.coordinator.last_update_success and self._action is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the action ID and description for automations."""
        action = self._action
        attrs: dict[str, Any] = {"action_id": self._action_id}
        if action is not None and action.get("description"):
            attrs["description"] = str(action["description"])
        return attrs

    async def async_press(self) -> None:
        """Run the saved action on the Hub (administrators and automations only)."""
        await self._async_require_admin()
        label = self.name
        try:
            await self.coordinator.api.async_run_saved_action(self._action_id)
        except LabTetherPermissionError as err:
            raise HomeAssistantError(
                "The LabTether API key can't run saved actions. Use a key with the "
                "actions:run scope."
            ) from err
        except LabTetherApiError as err:
            raise HomeAssistantError(f"Could not run saved action {label}: {err}") from err
        await self.coordinator.async_request_refresh()

    async def _async_require_admin(self) -> None:
        context = self._context
        user_id = context.user_id if context is not None else None
        if user_id is None:
            return
        user = await self.hass.auth.async_get_user(user_id)
        if user is None or not user.is_admin:
            raise Unauthorized(
                context=context, entity_id=self.entity_id, permission=POLICY_CONTROL
            )
