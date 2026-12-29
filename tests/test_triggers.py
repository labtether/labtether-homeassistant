"""Tests for two-way Hub 3.0 triggers: saved action buttons, services, and alert ack."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientSession
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, Unauthorized

import labtether as integration
from labtether.api import LabTetherApiClient
from labtether.button import LabTetherSavedActionButton, async_setup_entry as setup_buttons
from labtether.const import (
    CONF_ENABLE_RUN_ACTION_SERVICE,
    DOMAIN,
    asset_registry_key,
)
from labtether.coordinator import LabTetherCoordinator, LabTetherData
from labtether.diagnostics import async_get_config_entry_diagnostics
from labtether.errors import LabTetherApiError, LabTetherPermissionError
from labtether.services import (
    SERVICE_ACKNOWLEDGE_ALERT,
    SERVICE_RUN_SAVED_ACTION,
)


def _mock_response(json_data=None, status=200):
    encoded = b"" if json_data is None else json.dumps(json_data).encode()
    resp = AsyncMock()
    resp.status = status
    resp.content_type = "application/json"
    resp.content_length = len(encoded)
    resp.content = MagicMock()
    resp.content.read = AsyncMock(side_effect=[encoded, b""])
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


def _v3_client() -> LabTetherApiClient:
    return LabTetherApiClient(
        host="https://hub.example.test:8443",
        api_key="tok-123",
        session=AsyncMock(spec=ClientSession),
        api_version="v3",
    )


@pytest.mark.asyncio
async def test_api_saved_actions_and_alert_ack_contract():
    """Risk: saved actions or alert ack fail on 403 keys, v2 hubs, or failed runs."""
    client = _v3_client()
    client._session.request = MagicMock(
        side_effect=[
            _mock_response(
                [
                    {
                        "id": "prune-images",
                        "name": "Prune Docker Images",
                        "description": "Free unused image layers",
                        "version": 1,
                    }
                ]
            ),
            _mock_response({"error": "missing scope"}, status=403),
            _mock_response({"id": "run-1", "status": "succeeded"}),
            _mock_response({"id": "run-2", "status": "failed", "error": "agent offline"}),
            _mock_response({"asset_id": "nas01", "acknowledged": True}),
        ]
    )

    actions = await client.async_get_saved_actions()
    assert actions == [
        {
            "id": "prune-images",
            "name": "Prune Docker Images",
            "description": "Free unused image layers",
        }
    ]
    # 403 must degrade gracefully instead of failing coordinator polls.
    assert await client.async_get_saved_actions() == []

    run = await client.async_run_saved_action("prune-images")
    assert run["status"] == "succeeded"

    with pytest.raises(LabTetherApiError, match="agent offline"):
        await client.async_run_saved_action("prune-images")

    ack = await client.async_acknowledge_alert("nas01")
    assert ack["acknowledged"] is True

    v2_client = LabTetherApiClient(
        host="https://hub.example.test:8443",
        api_key="tok-123",
        session=AsyncMock(spec=ClientSession),
        api_version="v2",
    )
    assert await v2_client.async_get_saved_actions() == []
    with pytest.raises(LabTetherApiError, match="Hub 3.0"):
        await v2_client.async_run_saved_action("prune-images")
    with pytest.raises(LabTetherApiError, match="Hub 3.0"):
        await v2_client.async_acknowledge_alert("nas01")


@pytest.mark.asyncio
async def test_saved_action_button_is_admin_only_and_updates_dynamically():
    """Risk: non-admin HA users trigger saved actions, or new actions require reload."""
    client = _v3_client()
    client.async_run_saved_action = AsyncMock(return_value={"status": "succeeded"})
    coordinator = LabTetherCoordinator(MagicMock(), client, "entry-1", include_saved_actions=True)
    coordinator.data = LabTetherData(
        saved_actions=[{"id": "backup-now", "name": "Backup Now", "description": "Run backup"}]
    )
    coordinator.last_update_success = True
    coordinator.async_request_refresh = AsyncMock()
    listeners = []
    coordinator.async_add_listener = lambda cb: listeners.append(cb) or (lambda: None)

    entry = MagicMock(entry_id="entry-1", options={CONF_ENABLE_RUN_ACTION_SERVICE: True}, data={})
    hass = MagicMock()
    hass.data = {DOMAIN: {"entry-1": {"coordinator": coordinator, "client": client, "entry": entry}}}
    added = []
    await setup_buttons(hass, entry, added.extend)
    assert len(added) == 1
    button: LabTetherSavedActionButton = added[0]
    assert button.name == "Backup Now"
    assert button.extra_state_attributes == {"action_id": "backup-now", "description": "Run backup"}

    # Non-admin user must be refused.
    button.hass = MagicMock()
    button.hass.auth.async_get_user = AsyncMock(return_value=MagicMock(is_admin=False))
    button.async_set_context(Context(user_id="viewer-1"))
    with pytest.raises(Unauthorized):
        await button.async_press()
    client.async_run_saved_action.assert_not_awaited()

    # Automation (no user_id) succeeds.
    button.async_set_context(Context(user_id=None))
    await button.async_press()
    client.async_run_saved_action.assert_awaited_once_with("backup-now")
    coordinator.async_request_refresh.assert_awaited_once()

    # New saved action on refresh creates a second button without reload.
    coordinator.data = LabTetherData(
        saved_actions=[
            {"id": "backup-now", "name": "Backup Now", "description": ""},
            {"id": "prune", "name": "Prune", "description": ""},
        ]
    )
    listeners[0]()
    assert len(added) == 2
    assert added[1]._attr_unique_id == f"{DOMAIN}_entry-1_action_prune"


@pytest.mark.asyncio
async def test_trigger_services_and_host_power_v3(monkeypatch):
    """Risk: automation services fail to route saved actions, alert acks, or host power."""
    client = _v3_client()
    client.async_run_action = AsyncMock(return_value={"status": "succeeded"})
    client.async_run_saved_action = AsyncMock(return_value={"status": "succeeded"})
    client.async_acknowledge_alert = AsyncMock(return_value={"acknowledged": True})

    coordinator = MagicMock()
    coordinator.data = LabTetherData(
        assets=[{"id": "host-1", "name": "Server 1", "type": "host", "source": "agent", "status": "online"}],
        saved_actions=[{"id": "act-1", "name": "Restart Proxy", "description": ""}],
        firing_alerts_count=1,
    )
    coordinator.async_request_refresh = AsyncMock()
    entry = MagicMock(entry_id="entry-1", options={CONF_ENABLE_RUN_ACTION_SERVICE: True}, data={})

    registered = {}
    hass = MagicMock()
    hass.services.has_service = lambda domain, name: (domain, name) in registered
    hass.services.async_remove = lambda domain, name: registered.pop((domain, name), None)
    hass.data = {DOMAIN: {"entry-1": {"coordinator": coordinator, "client": client, "entry": entry}}}

    def _capture_service(_hass, domain, name, handler, schema=None):
        registered[(domain, name)] = handler

    monkeypatch.setattr(integration, "async_register_admin_service", _capture_service)
    devices = {"dev-1": MagicMock(identifiers={(DOMAIN, asset_registry_key("entry-1", "host-1"))})}
    monkeypatch.setattr(integration.dr, "async_get", lambda _h: MagicMock(async_get=devices.get))

    integration._sync_run_action_service(hass)
    assert (DOMAIN, integration.SERVICE_RUN_ACTION) in registered
    assert (DOMAIN, SERVICE_RUN_SAVED_ACTION) in registered
    assert (DOMAIN, SERVICE_ACKNOWLEDGE_ALERT) in registered

    # Host power reboot on v3 agent device
    await registered[(DOMAIN, integration.SERVICE_RUN_ACTION)](
        MagicMock(data={"device_id": "dev-1", "action": "reboot"})
    )
    client.async_run_action.assert_awaited_once_with(
        asset_id="host-1",
        action_type="connector_action",
        connector_id="agent",
        action_id="reboot",
        params=None,
    )

    # Saved action trigger
    await registered[(DOMAIN, SERVICE_RUN_SAVED_ACTION)](
        MagicMock(data={"action_id": "act-1"})
    )
    client.async_run_saved_action.assert_awaited_once_with("act-1")

    # Alert acknowledgement
    await registered[(DOMAIN, SERVICE_ACKNOWLEDGE_ALERT)](
        MagicMock(data={"device_id": "dev-1"})
    )
    client.async_acknowledge_alert.assert_awaited_once_with("host-1")

    # Permission errors surface the missing scope cleanly
    client.async_acknowledge_alert = AsyncMock(side_effect=LabTetherPermissionError("denied"))
    with pytest.raises(HomeAssistantError, match="alerts:write"):
        await registered[(DOMAIN, SERVICE_ACKNOWLEDGE_ALERT)](
            MagicMock(data={"asset_id": "host-1"})
        )

    # Disabling actions unregisters all three services
    entry.options = {CONF_ENABLE_RUN_ACTION_SERVICE: False}
    integration._sync_run_action_service(hass)
    assert registered == {}


@pytest.mark.asyncio
async def test_diagnostics_reports_websocket_and_saved_action_count(monkeypatch):
    """Risk: diagnostics misses WebSocket status or leaks secret fields."""
    entry = MagicMock(entry_id="entry-1", options={}, data={})
    coordinator = MagicMock(
        last_update_success=True,
        data=LabTetherData(saved_actions=[{"id": "a1", "name": "Secret Name", "description": ""}]),
    )
    stream = MagicMock(status="connected")
    client = MagicMock(hub_version="3.0.0", api_version="v3")
    hass = MagicMock()
    hass.data = {
        DOMAIN: {
            "entry-1": {
                "coordinator": coordinator,
                "client": client,
                "entry": entry,
                "event_stream": stream,
            }
        }
    }
    monkeypatch.setattr(
        "labtether.diagnostics.async_get_integration",
        AsyncMock(return_value=MagicMock(version="2.0.1")),
    )
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert report["hub"]["websocket_status"] == "connected"
    assert report["saved_actions"] == 1
    assert "Secret Name" not in json.dumps(report)
