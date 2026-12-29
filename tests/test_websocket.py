"""Tests for live Hub 3.0 WebSocket push and HA bus events."""

from __future__ import annotations

import asyncio
import json
from ssl import create_default_context
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientSession, WSCloseCode, WSMsgType, WSServerHandshakeError

from labtether.api import LabTetherApiClient
from labtether.const import (
    API_V2_EVENTS_WS,
    EVENT_ALERT,
    EVENT_COMMAND_COMPLETED,
    EVENT_DEVICE_STATUS,
)
from labtether.coordinator import LabTetherCoordinator, LabTetherData
from labtether.websocket import LabTetherEventStream


class _FakeWs:
    """Async iterator yielding scripted WebSocket frames."""

    def __init__(self, messages, *, close_code=None):
        self._messages = list(messages)
        self.close_code = close_code

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)


def _msg(msg_type: WSMsgType, data=None):
    msg = MagicMock()
    msg.type = msg_type
    msg.data = data
    return msg


def _make_stream(api_version: str = "v3"):
    hass = MagicMock()
    hass.bus = MagicMock()
    entry = MagicMock(entry_id="entry-1")
    entry.async_start_reauth = MagicMock()
    session = MagicMock(spec=ClientSession)
    client = LabTetherApiClient(
        host="https://hub.example.test:8443",
        api_key="tok-secret",
        session=session,
        api_version=api_version,
    )
    coordinator = LabTetherCoordinator(hass, client, "entry-1")
    coordinator.hub_name = "Main Hub"
    coordinator.data = LabTetherData(
        assets=[
            {"id": "nas01", "name": "NAS 01", "type": "host", "source": "agent", "status": "online"},
        ],
        metrics={},
        firing_alerts_count=0,
    )
    coordinator.async_set_updated_data = MagicMock(
        side_effect=lambda data: setattr(coordinator, "data", data)
    )
    coordinator.async_request_refresh = AsyncMock()
    stream = LabTetherEventStream(
        hass,
        entry,
        client,
        coordinator,
        initial_backoff=0.01,
        max_backoff=0.02,
        refresh_debounce=0.01,
    )
    return hass, entry, client, coordinator, stream


def test_ws_connect_kwargs_build_wss_url_and_keep_tls_settings():
    """Risk: WebSocket drops auth headers, TLS verification, or heartbeat keepalive."""
    ctx = create_default_context()
    client = LabTetherApiClient(
        host="https://hub.example.test:8443",
        api_key="tok-123",
        session=MagicMock(spec=ClientSession),
        ssl_context=ctx,
        api_version="v3",
    )
    url, kwargs = client.ws_connect_kwargs(API_V2_EVENTS_WS)
    assert url == "wss://hub.example.test:8443/api/v2/events/ws"
    assert kwargs["headers"] == {"Authorization": "Bearer tok-123"}
    assert kwargs["ssl"] is ctx
    assert kwargs["heartbeat"] == 30.0

    local_client = LabTetherApiClient(
        host="http://127.0.0.1:8080",
        api_key="tok-123",
        session=MagicMock(spec=ClientSession),
        api_version="v3",
    )
    local_url, local_kwargs = local_client.ws_connect_kwargs(API_V2_EVENTS_WS)
    assert local_url == "ws://127.0.0.1:8080/api/v2/events/ws"
    assert "ssl" not in local_kwargs


@pytest.mark.asyncio
async def test_live_events_update_state_immediately_and_fire_ha_bus_events():
    """Risk: device disconnect or alert fires wait 30s for polling instead of pushing."""
    hass, _, _, coordinator, stream = _make_stream()

    stream.handle_raw_message(
        json.dumps({"event": "agent_disconnected", "asset_id": "nas01"})
    )
    assert coordinator.data.get_asset("nas01")["status"] == "offline"
    hass.bus.async_fire.assert_called_with(
        EVENT_DEVICE_STATUS,
        {
            "entry_id": "entry-1",
            "hub_name": "Main Hub",
            "asset_id": "nas01",
            "device_name": "NAS 01",
            "online": False,
        },
    )

    stream.handle_raw_message(
        json.dumps(
            {
                "event": "alert_changed",
                "asset_id": "nas01",
                "active": True,
                "acknowledged": False,
                "summary": "Disk 95% full",
            }
        )
    )
    assert coordinator.data.firing_alerts_count == 1
    assert list(coordinator.data.alerting_device_names) == ["NAS 01"]
    hass.bus.async_fire.assert_called_with(
        EVENT_ALERT,
        {
            "entry_id": "entry-1",
            "hub_name": "Main Hub",
            "asset_id": "nas01",
            "device_name": "NAS 01",
            "active": True,
            "acknowledged": False,
            "summary": "Disk 95% full",
        },
    )

    stream.handle_raw_message(
        json.dumps(
            {
                "event": "command_completed",
                "asset_id": "nas01",
                "request_id": "req-7",
                "reply": {"status": "succeeded", "exit_code": 0},
            }
        )
    )
    hass.bus.async_fire.assert_called_with(
        EVENT_COMMAND_COMPLETED,
        {
            "entry_id": "entry-1",
            "hub_name": "Main Hub",
            "asset_id": "nas01",
            "device_name": "NAS 01",
            "request_id": "req-7",
            "status": "succeeded",
            "exit_code": 0,
        },
    )

    # Steady-state heartbeat with unchanged status must not schedule extra refreshes.
    await asyncio.sleep(0.03)
    coordinator.async_request_refresh.reset_mock()
    stream.handle_raw_message(
        json.dumps(
            {
                "event": "heartbeat_received",
                "asset_id": "nas01",
                "heartbeat": {"asset_id": "nas01", "status": "offline"},
            }
        )
    )
    await asyncio.sleep(0.03)
    coordinator.async_request_refresh.assert_not_awaited()
    await stream.async_stop()


@pytest.mark.asyncio
async def test_ws_revoked_close_1008_triggers_reauth_and_stops():
    """Risk: revoked API key spins forever instead of prompting HA reauthentication."""
    _, entry, client, _, stream = _make_stream()
    ws = _FakeWs([_msg(WSMsgType.CLOSE, WSCloseCode.POLICY_VIOLATION)], close_code=1008)
    client.session.ws_connect = MagicMock(return_value=ws)

    stream.start()
    await asyncio.wait_for(stream._task, timeout=1)

    assert stream.status == "auth_failed"
    entry.async_start_reauth.assert_called_once()
    assert client.session.ws_connect.call_count == 1


@pytest.mark.asyncio
async def test_ws_403_falls_back_to_polling_without_reauth_or_retry_storm():
    """Risk: older HA API key without events:read triggers reauth loop or tight retries."""
    _, entry, client, _, stream = _make_stream()
    err = WSServerHandshakeError(MagicMock(), (), status=403, message="Forbidden")
    client.session.ws_connect = MagicMock(side_effect=err)

    stream.start()
    await asyncio.wait_for(stream._task, timeout=1)

    assert stream.status == "forbidden"
    entry.async_start_reauth.assert_not_called()
    assert client.session.ws_connect.call_count == 1


@pytest.mark.asyncio
async def test_ws_401_triggers_reauth_and_v2_hub_skips_stream():
    """Risk: invalid key isn't reauthenticated, or v2 Hub attempts non-existent v3 WS."""
    _, entry, client, _, stream = _make_stream()
    err = WSServerHandshakeError(MagicMock(), (), status=401, message="Unauthorized")
    client.session.ws_connect = MagicMock(side_effect=err)

    stream.start()
    await asyncio.wait_for(stream._task, timeout=1)

    assert stream.status == "auth_failed"
    entry.async_start_reauth.assert_called_once()

    _, _, v2_client, _, v2_stream = _make_stream(api_version="v2")
    v2_client.session.ws_connect = MagicMock()
    v2_stream.start()
    assert v2_stream.status == "unsupported"
    v2_client.session.ws_connect.assert_not_called()


@pytest.mark.asyncio
async def test_ws_reconnects_after_transient_drop_and_processes_messages():
    """Risk: Hub restart permanently kills live push until HA restarts."""
    _, _, client, coordinator, stream = _make_stream()
    first = _FakeWs([_msg(WSMsgType.ERROR)])
    second = _FakeWs(
        [
            _msg(
                WSMsgType.TEXT,
                json.dumps({"event": "agent_disconnected", "asset_id": "nas01"}),
            ),
            _msg(WSMsgType.CLOSE, WSCloseCode.POLICY_VIOLATION),
        ],
        close_code=1008,
    )
    client.session.ws_connect = MagicMock(side_effect=[first, second])

    stream.start()
    await asyncio.wait_for(stream._task, timeout=1)

    assert client.session.ws_connect.call_count == 2
    assert stream.events_received == 1
    assert coordinator.data.get_asset("nas01")["status"] == "offline"
    await stream.async_stop()
