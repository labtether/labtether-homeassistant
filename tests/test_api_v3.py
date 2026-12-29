"""Tests for v3 Rust Hub API compatibility in LabTetherApiClient and coordinator."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientSession

sys.path.insert(0, str(Path(__file__).parent.parent / "custom_components"))

from labtether.api import LabTetherApiClient, LabTetherApiError, MAX_ALERT_INSTANCES
from labtether.const import MAX_ASSETS_PER_RESPONSE
from labtether.coordinator import LabTetherCoordinator


def _mock_response(json_data=None, status=200, *, content_type="application/json"):
    encoded = b"" if json_data is None else json.dumps(json_data).encode()
    resp = AsyncMock()
    resp.status = status
    resp.content_type = content_type
    resp.content_length = len(encoded)
    resp.content = MagicMock()
    resp.content.read = AsyncMock(side_effect=[encoded, b""])
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


def _client(*, api_version: str | None = None) -> LabTetherApiClient:
    return LabTetherApiClient(
        host="https://hub.example.test:8443",
        api_key="test-token-123",
        session=AsyncMock(spec=ClientSession),
        api_version=api_version,
    )


def test_invalid_api_version_is_rejected():
    with pytest.raises(LabTetherApiError, match="Invalid API version"):
        LabTetherApiClient(
            host="https://hub.example.test:8443",
            api_key="test-token-123",
            session=AsyncMock(spec=ClientSession),
            api_version="v9",
        )


@pytest.mark.asyncio
async def test_identity_probe_sets_api_version_for_v3_and_legacy_v2():
    """Root probe must switch between v3 and legacy v2 endpoints explicitly."""
    client = _client()
    assert client.api_version is None
    client._session.request = MagicMock(
        side_effect=[
            _mock_response({"service": "labtether-hub", "api_version": "v3"}),
            _mock_response({"service": "labtether-hub"}),
        ]
    )

    await client.async_verify_hub_identity()
    assert client.api_version == "v3"
    assert await client.async_get_console_url() is None
    assert client.api_version == "v2"

    # A v3 Hub embeds the browser console on its own address and sends no console_url field.
    v3_embedded_client = _client()
    v3_embedded_client._session.request = MagicMock(
        return_value=_mock_response(
            {"service": "labtether-hub", "name": "LabTether Hub", "version": "3.0.0"}
        )
    )
    assert (
        await v3_embedded_client.async_get_console_url()
        == "https://hub.example.test:8443"
    )
    assert v3_embedded_client.api_version == "v3"

    v3_console_client = _client()
    v3_console_client._session.request = MagicMock(
        return_value=_mock_response(
            {
                "service": "labtether-hub",
                "api_version": "v3",
                "console_url": "https://console.example.test:8443",
            }
        )
    )
    assert (
        await v3_console_client.async_get_console_url()
        == "https://console.example.test:8443"
    )
    assert v3_console_client.api_version == "v3"


@pytest.mark.asyncio
async def test_v3_get_assets_normalizes_nodes_and_filters_home_assistant():
    """v3 /api/v2/nodes returns a JSON array of NodeSummary records."""
    client = _client(api_version="v3")
    nodes = [
        {
            "asset_id": "nas01",
            "name": "NAS 01",
            "status": "online",
            "platform": "linux",
            "capabilities": ["metrics", "power"],
            "last_seen_unix": 1700000000,
        },
        {
            "asset_id": "ha-bridge",
            "name": "HA Bridge",
            "status": "online",
            "source": "home-assistant",
        },
    ]
    client._session.request = MagicMock(return_value=_mock_response(nodes))

    assets = await client.async_get_assets()

    assert client._session.request.call_args.args == (
        "GET",
        "https://hub.example.test:8443/api/v2/nodes",
    )
    assert assets == [
        {
            "id": "nas01",
            "name": "NAS 01",
            "type": "host",
            "source": "agent",
            "status": "online",
            "metadata": {
                "platform": "linux",
                "capabilities": ["metrics", "power"],
                "last_seen_unix": 1700000000,
            },
            "measured_usage": {},
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"nodes": []},
        [{"asset_id": "hub", "status": "online"}],
        [{"asset_id": "dup-1"}, {"asset_id": "dup-1"}],
        [{"asset_id": "bad-caps", "capabilities": ["ok", 42]}],
        [{"asset_id": "bad-caps-ctl", "capabilities": ["bad\nval"]}],
        [{"asset_id": "bad-ts", "last_seen_unix": True}],
        [{"asset_id": "bad-meta", "metadata": []}],
        [{"asset_id": f"n-{i}"} for i in range(MAX_ASSETS_PER_RESPONSE + 1)],
    ],
)
async def test_v3_get_assets_rejects_malformed_or_non_list_payloads(payload):
    """Malformed or object-wrapped v3 node payloads must fail cleanly."""
    client = _client(api_version="v3")
    client._session.request = MagicMock(return_value=_mock_response(payload))

    with pytest.raises(LabTetherApiError):
        await client.async_get_assets()


@pytest.mark.asyncio
async def test_v3_metrics_overview_returns_empty_without_request():
    """v3 Rust Hub has no /metrics/overview route."""
    client = _client(api_version="v3")
    client._session.request = MagicMock()

    assert await client.async_get_metrics_overview() == {}
    client._session.request.assert_not_called()


@pytest.mark.asyncio
async def test_v3_firing_alerts_count_and_validation():
    """v3 /api/v2/alerts returns a list and counts only active=True items."""
    client = _client(api_version="v3")
    client._session.request = MagicMock(
        return_value=_mock_response(
            [
                {"asset_id": "nas01", "active": True},
                {"asset_id": "nas02", "active": False},
                {"asset_id": "nas03", "active": True},
            ]
        )
    )

    assert await client.async_get_firing_alerts_count() == 2
    assert client._session.request.call_args.args == (
        "GET",
        "https://hub.example.test:8443/api/v2/alerts",
    )

    for bad_payload in (
        {"instances": []},
        [{"asset_id": "nas01", "active": "yes"}],
        [{"active": True}],
        ["not-a-dict"],
        [{"asset_id": f"n-{i}", "active": True} for i in range(MAX_ALERT_INSTANCES + 1)],
    ):
        client._session.request = MagicMock(return_value=_mock_response(bad_payload))
        with pytest.raises(LabTetherApiError):
            await client.async_get_firing_alerts_count()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action_id", "expected_slug"),
    [
        ("vm.start", "start"),
        ("ct.start", "start"),
        ("vm.shutdown", "shutdown"),
        ("ct.shutdown", "shutdown"),
        ("vm.stop", "stop"),
        ("ct.stop", "stop"),
        ("vm.reboot", "restart"),
        ("ct.reboot", "restart"),
    ],
)
async def test_v3_proxmox_guest_actions_use_guests_route_and_accept_204(
    action_id, expected_slug
):
    """Hub v3 controls Proxmox guests via POST /api/v2/guests/{asset_id}/{action} -> 204."""
    client = _client(api_version="v3")
    client._session.request = MagicMock(
        return_value=_mock_response(None, status=204, content_type="")
    )

    result = await client.async_run_action(
        asset_id="proxmox:c1:qemu:201",
        action_type="connector_action",
        connector_id="proxmox",
        action_id=action_id,
    )

    assert result == {}
    call = client._session.request.call_args
    assert call.args == (
        "POST",
        f"https://hub.example.test:8443/api/v2/guests/proxmox%3Ac1%3Aqemu%3A201/{expected_slug}",
    )
    assert "json" not in call.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action_id", "params", "expected_body", "hub_status"),
    [
        ("shutdown", None, {"action": "shutdown", "force": False}, "succeeded"),
        ("stop", None, {"action": "shutdown", "force": True}, "succeeded"),
        ("container.stop", None, {"action": "shutdown", "force": True}, "succeeded"),
        ("reboot", {"reason": "patching"}, {"action": "reboot", "force": False, "reason": "patching"}, "succeeded"),
        (
            "wake",
            {"mac_address": "00:11:22:33:44:55"},
            {"action": "wake_on_lan", "force": False, "mac_address": "00:11:22:33:44:55"},
            "dispatched",
        ),
        (
            "wake_on_lan",
            {"mac_address": "00:11:22:33:44:55"},
            {"action": "wake_on_lan", "force": False, "mac_address": "00:11:22:33:44:55"},
            "dispatched",
        ),
    ],
)
async def test_v3_run_action_maps_power_verbs_and_accepts_wol_dispatched(
    action_id, params, expected_body, hub_status
):
    """Host power calls hit /api/v2/assets/{id}/power; WoL returns status=dispatched."""
    client = _client(api_version="v3")
    client._session.request = MagicMock(
        return_value=_mock_response({"status": hub_status})
    )

    result = await client.async_run_action(
        asset_id="node/with space",
        action_type="connector_action",
        connector_id="agent",
        action_id=action_id,
        params=params,
    )

    assert result == {"status": hub_status}
    call = client._session.request.call_args
    assert call.args == (
        "POST",
        "https://hub.example.test:8443/api/v2/assets/node%2Fwith%20space/power",
    )
    assert call.kwargs["json"] == expected_body


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_status", ["allowed", "blocked", "failed", None])
async def test_v3_power_request_that_was_not_carried_out_is_an_error(bad_status):
    """The first 3.0 Hubs answer 200 "allowed" and send nothing to the device."""
    client = _client(api_version="v3")
    payload = {} if bad_status is None else {"status": bad_status}
    client._session.request = MagicMock(return_value=_mock_response(payload))
    with pytest.raises(LabTetherApiError, match="did not carry it out"):
        await client.async_run_action(asset_id="nas01", action_id="reboot")


@pytest.mark.asyncio
async def test_v3_run_action_rejects_unsupported_action():
    client = _client(api_version="v3")
    client._session.request = MagicMock()

    with pytest.raises(LabTetherApiError, match="Unsupported power action"):
        await client.async_run_action(asset_id="nas01", action_id="snapshot.delete")
    with pytest.raises(LabTetherApiError, match="Unsupported power action"):
        await client.async_run_action(
            asset_id="proxmox:c1:qemu:201", connector_id="proxmox", action_id="snapshot.delete"
        )
    # Non-Proxmox start has no v3 route: Wake-on-LAN would leave a VM or container off.
    for connector_id, start in (
        ("truenas", "vm.start"),
        ("docker", "container.start"),
        (None, "start"),
    ):
        with pytest.raises(LabTetherApiError, match="can't start this device yet"):
            await client.async_run_action(
                asset_id="vm-100", connector_id=connector_id, action_id=start
            )
    client._session.request.assert_not_called()


@pytest.mark.asyncio
async def test_v3_setup_preview_counts_only_proxmox_as_switchable():
    """On Hub v3 only Proxmox VMs and LXC containers get working power switches."""
    client = _client()
    client._session.request = MagicMock(
        side_effect=[
            _mock_response({"service": "labtether-hub", "name": "LabTether Hub", "version": "3.0.0"}),
            _mock_response([
                {"asset_id": "proxmox:c1:qemu:201", "type": "vm", "source": "proxmox", "status": "online"},
                {"asset_id": "proxmox:c1:lxc:202", "type": "container", "source": "proxmox", "status": "stopped"},
                {"asset_id": "docker-ct-1", "type": "docker-container", "source": "docker", "status": "online"},
                {"asset_id": "truenas-vm-1", "type": "vm", "source": "truenas", "status": "online"},
            ]),
            _mock_response([]),
        ]
    )

    preview = await client.async_get_setup_preview()
    assert preview["switchable_asset_count"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["3.0.0", "v3.0.0", "0.1.0"])
async def test_v3_hub_without_a_root_route_is_found_by_discovery(version):
    """Setup against a v3 Hub always failed: it answered / with 404."""
    client = _client()
    client._session.request = MagicMock(
        side_effect=[
            _mock_response({"error": "not found"}, status=404),
            _mock_response(
                {"name": "LabTether Hub", "version": version, "protocol_version": 3}
            ),
        ]
    )
    await client.async_verify_hub_identity()
    assert client.api_version == "v3"
    assert client.hub_version == version
    assert [call.kwargs["headers"] for call in client._session.request.call_args_list] == [{}, {}]

    # Later v3 Hubs name themselves on /. Their builds may still report 0.1.0.
    client = _client()
    client._session.request = MagicMock(
        return_value=_mock_response(
            {"service": "labtether-hub", "name": "LabTether Hub", "version": version}
        )
    )
    await client.async_verify_hub_identity()
    assert client.api_version == "v3"


@pytest.mark.asyncio
async def test_coordinator_discovers_v3_lazily_when_api_version_is_unknown():
    """If the Hub was offline at startup, the first poll must detect v3."""
    client = _client(api_version=None)
    client._session.request = MagicMock(
        side_effect=[
            _mock_response({"service": "labtether-hub", "api_version": "v3"}),
            _mock_response(
                [
                    {
                        "asset_id": "nas01",
                        "name": "NAS 01",
                        "status": "online",
                        "metrics": {
                            "cpu_percent": 12.0,
                            "memory_percent": 41.5,
                            "disk_percent": None,
                            "updated_unix": 1797900000,
                        },
                    },
                    {"asset_id": "nas02", "status": "unknown", "metrics": None},
                ]
            ),
            _mock_response([{"asset_id": "nas01", "active": True}]),
        ]
    )
    coordinator = LabTetherCoordinator(MagicMock(), client, "entry-1")

    data = await coordinator._async_update_data()

    assert client.api_version == "v3"
    assert [call.args[1] for call in client._session.request.call_args_list] == [
        "https://hub.example.test:8443/",
        "https://hub.example.test:8443/api/v2/nodes",
        "https://hub.example.test:8443/api/v2/alerts",
    ]
    assert data.get_asset("nas01")["name"] == "NAS 01"
    assert data.metrics == {
        "nas01": {"cpu_used_percent": 12.0, "memory_used_percent": 41.5}
    }
    assert data.firing_alerts_count == 1
    assert data.alerting_device_names == ("NAS 01",)
