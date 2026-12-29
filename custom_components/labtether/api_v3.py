"""How a v3 Hub names itself, its devices, alerts and power requests."""

from __future__ import annotations

import math
from typing import Any

from .const import (
    CPU_METRIC,
    DISK_METRIC,
    EXCLUDED_SOURCES,
    MAX_ASSET_FIELD_LENGTH,
    MAX_ASSETS_PER_RESPONSE,
    MAX_SAVED_ACTIONS_PER_RESPONSE,
    MEASURED_USAGE,
    MEMORY_METRIC,
)
from .errors import LabTetherApiError
from .validation import validate_optional_asset_string, validated_asset_id

_HUB_NAME = "LabTether Hub"

# A v3 Hub controls Proxmox VMs and LXC containers via /api/v2/guests/{id}/{action}.
_GUEST_ACTIONS = {
    "start": "start",
    "vm.start": "start",
    "ct.start": "start",
    "shutdown": "shutdown",
    "vm.shutdown": "shutdown",
    "ct.shutdown": "shutdown",
    "stop": "stop",
    "vm.stop": "stop",
    "ct.stop": "stop",
    "reboot": "restart",
    "restart": "restart",
    "vm.reboot": "restart",
    "ct.reboot": "restart",
}

# Host power actions hit /api/v2/assets/{id}/power (agent reboot/shutdown or WoL).
# Wake-on-LAN wakes a physical machine and does not start a VM or container.
_POWER_ACTIONS = {
    "shutdown": ("shutdown", False),
    "vm.shutdown": ("shutdown", False),
    "ct.shutdown": ("shutdown", False),
    "stop": ("shutdown", True),
    "vm.stop": ("shutdown", True),
    "ct.stop": ("shutdown", True),
    "container.stop": ("shutdown", True),
    "reboot": ("reboot", False),
    "vm.reboot": ("reboot", False),
    "ct.reboot": ("reboot", False),
    "wake": ("wake_on_lan", False),
    "wake_on_lan": ("wake_on_lan", False),
}
_START_ACTIONS = frozenset({"start", "vm.start", "ct.start", "container.start"})
_DONE_POWER_STATUSES = frozenset({"succeeded", "dispatched"})

_USAGE_FIELDS = {
    "cpu_percent": CPU_METRIC,
    "memory_percent": MEMORY_METRIC,
    "disk_percent": DISK_METRIC,
}


def is_v3_identity(data: dict[str, Any]) -> bool:
    """Return whether a Hub's root answer is a v3 one.

    A v2 Hub sends no name. The version can't tell: a v3 build may still
    report 0.1.0.
    """
    return data.get("api_version") == "v3" or data.get("name") == _HUB_NAME


def identity_from_discover(data: dict[str, Any]) -> dict[str, Any]:
    """Return a Hub's public discovery answer in the shape of its root answer."""
    if data.get("name") != _HUB_NAME or data.get("protocol_version") != 3:
        return {}
    return {
        "service": "labtether-hub",
        "api_version": "v3",
        "version": data.get("version"),
    }


def _measured_usage(metrics: Any) -> dict[str, float]:
    """Return the values a Hub measured; it sends null for the others."""
    if not isinstance(metrics, dict):
        return {}
    return {
        name: float(value)
        for field, name in _USAGE_FIELDS.items()
        if isinstance(value := metrics.get(field), (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    }


def _validate_node(node: dict[str, Any]) -> None:
    for field in ("name", "status", "platform", "type", "source"):
        validate_optional_asset_string(node, field)
    if "metadata" in node and not isinstance(node["metadata"], dict):
        raise LabTetherApiError("API returned invalid asset metadata")
    if "capabilities" in node:
        caps = node["capabilities"]
        if not isinstance(caps, list) or not all(
            isinstance(item, str)
            and len(item) <= MAX_ASSET_FIELD_LENGTH
            and not any(ord(c) < 0x20 or ord(c) == 0x7F for c in item)
            for item in caps
        ):
            raise LabTetherApiError("API returned invalid asset capabilities")
    if "last_seen_unix" in node and (
        isinstance(node["last_seen_unix"], bool)
        or not isinstance(node["last_seen_unix"], (int, type(None)))
    ):
        raise LabTetherApiError("API returned an invalid asset last_seen_unix")


def assets_from_nodes(nodes: list) -> list[dict[str, Any]]:
    """Validate a v3 device list and return it in the v2 asset shape."""
    if len(nodes) > MAX_ASSETS_PER_RESPONSE:
        raise LabTetherApiError(
            f"API returned more than {MAX_ASSETS_PER_RESPONSE} assets"
        )
    assets: list[dict[str, Any]] = []
    seen_asset_ids: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict):
            raise LabTetherApiError("API returned an invalid asset record")
        asset_id = validated_asset_id(node.get("asset_id"), field="asset_id")
        if asset_id == "hub":
            raise LabTetherApiError("API returned a reserved asset id")
        if asset_id in seen_asset_ids:
            raise LabTetherApiError("API returned duplicate asset IDs")
        seen_asset_ids.add(asset_id)
        _validate_node(node)
        source = node.get("source") or "agent"
        if source.lower() in EXCLUDED_SOURCES:
            continue
        metadata = dict(node.get("metadata", {}))
        for key in ("platform", "capabilities", "last_seen_unix", "agent_version"):
            if node.get(key) is not None:
                metadata[key] = node[key]
        assets.append(
            {
                "id": asset_id,
                "name": node.get("name") or asset_id,
                "type": node.get("type") or "host",
                "source": source,
                "status": node.get("status") or "unknown",
                "metadata": metadata,
                MEASURED_USAGE: _measured_usage(node.get("metrics")),
            }
        )
    return assets


def firing_alerts(alerts: list, limit: int) -> list[list[str]]:
    """Return the device ID of each active v3 alert."""
    if len(alerts) > limit:
        raise LabTetherApiError("API alert list exceeded its safety limit")
    firing = []
    for alert in alerts:
        if not isinstance(alert, dict):
            raise LabTetherApiError("API returned an invalid alert record")
        asset_id = validated_asset_id(alert.get("asset_id"), field="alert asset_id")
        active = alert.get("active")
        if not isinstance(active, bool):
            raise LabTetherApiError("API returned an invalid alert active flag")
        if active:
            firing.append([asset_id])
    return firing


def guest_action(connector_id: str | None, action_id: str | None) -> str | None:
    """Return the v3 Proxmox guest action slug, or None for non-guest power calls."""
    if not isinstance(connector_id, str) or connector_id.strip().lower() != "proxmox":
        return None
    key = action_id.strip().lower() if isinstance(action_id, str) else ""
    action = _GUEST_ACTIONS.get(key)
    if action is None:
        raise LabTetherApiError("Unsupported power action for v3 hub")
    return action


def power_request(action_id: str | None, params: dict | None) -> dict[str, Any]:
    """Return the v3 power request for an action, or refuse it."""
    key = action_id.strip().lower() if isinstance(action_id, str) else ""
    if key in _START_ACTIONS:
        raise LabTetherApiError("This hub can't start this device yet")
    mapped = _POWER_ACTIONS.get(key)
    if mapped is None:
        raise LabTetherApiError("Unsupported power action for v3 hub")
    action, force = mapped
    body: dict[str, Any] = {"action": action, "force": force}
    if isinstance(params, dict):
        mac = params.get("mac_address")
        if isinstance(mac, str) and mac.strip():
            body["mac_address"] = mac.strip()
        reason = params.get("reason")
        if isinstance(reason, str):
            body["reason"] = reason
    return body


def require_power_done(answer: dict[str, Any]) -> dict[str, Any]:
    """Return the answer to a power request that was carried out, or fail.

    The first 3.0 Hubs answer "allowed" and send nothing to the device.
    Wake-on-LAN answers "dispatched" because nothing replies to a magic packet.
    """
    if answer.get("status") not in _DONE_POWER_STATUSES:
        raise LabTetherApiError("The hub did not carry it out")
    return answer


def saved_actions_from_response(items: list) -> list[dict[str, Any]]:
    """Validate and normalize a v3 /api/v2/actions response."""
    if len(items) > MAX_SAVED_ACTIONS_PER_RESPONSE:
        raise LabTetherApiError(
            f"API returned more than {MAX_SAVED_ACTIONS_PER_RESPONSE} saved actions"
        )
    actions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise LabTetherApiError("API returned an invalid saved action record")
        action_id = validated_asset_id(item.get("id"), field="action id")
        if action_id in seen_ids:
            raise LabTetherApiError("API returned duplicate saved action IDs")
        seen_ids.add(action_id)
        for field in ("name", "description"):
            validate_optional_asset_string(item, field)
        actions.append(
            {
                "id": action_id,
                "name": str(item.get("name") or action_id).strip() or action_id,
                "description": str(item.get("description") or "").strip(),
            }
        )
    return actions


def require_action_run_accepted(answer: dict[str, Any]) -> dict[str, Any]:
    """Verify a v3 saved action run succeeded or is still running asynchronously."""
    status = answer.get("status")
    if status in {"succeeded", "running"}:
        return answer
    detail = answer.get("error") or answer.get("summary")
    if isinstance(detail, str) and detail.strip():
        raise LabTetherApiError(detail.strip())
    raise LabTetherApiError("The saved action failed on the hub")
