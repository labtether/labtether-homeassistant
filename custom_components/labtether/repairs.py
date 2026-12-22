"""Repair a hub connection whose CA certificate file can't be read."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.components.repairs import RepairsFlow

from .const import CONF_CA_CERTIFICATE
from .errors import HubCACertificateError
from .tls import async_load_hub_ca_context


class CACertificateRepairFlow(RepairsFlow):
    """Ask for the CA file again. Setup retries never fix a missing file."""

    def __init__(self, entry_id: str) -> None:
        super().__init__()
        self._entry_id = entry_id

    async def async_step_init(self, user_input=None):
        """Start with the form."""
        return await self.async_step_certificate()

    async def async_step_certificate(self, user_input=None):
        """Save a CA path that can be read, then load the hub again."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="hub_removed")
        path = str(entry.data.get(CONF_CA_CERTIFICATE, ""))
        errors = {}
        if user_input is not None:
            path = str(user_input.get(CONF_CA_CERTIFICATE, "")).strip()
            try:
                await async_load_hub_ca_context(self.hass, path)
            except HubCACertificateError:
                errors[CONF_CA_CERTIFICATE] = "invalid_ca_certificate"
            else:
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_CA_CERTIFICATE: path}
                )
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="certificate",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_CA_CERTIFICATE, description={"suggested_value": path}
                    ): str
                }
            ),
            errors=errors,
            description_placeholders={"name": entry.title},
        )


async def async_create_fix_flow(hass, issue_id, data) -> RepairsFlow:
    """Return the flow behind the repair's button."""
    return CACertificateRepairFlow(str((data or {}).get("entry_id", "")))
