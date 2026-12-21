"""LabTether API client."""

from __future__ import annotations

import asyncio
from ipaddress import ip_address
import json
import logging
from ssl import SSLContext
from typing import Any
from urllib.parse import quote, urlparse

from aiohttp import ClientError, ClientSession, ClientSSLError, ClientTimeout

from .const import (
    API_ASSETS,
    API_METRICS_OVERVIEW,
    API_ALERTS_INSTANCES,
    API_ACTIONS_EXECUTE,
    API_V2_NODES,
    API_V2_ALERTS,
    API_V2_ASSET_POWER,
    EXCLUDED_SOURCES,
    MAX_ASSETS_PER_RESPONSE,
    MAX_ASSET_FIELD_LENGTH,
    MAX_ASSET_ID_LENGTH,
    TELEMETRY_KINDS,
    CONTROLLABLE_KINDS,
    POWER_ACTION_SOURCES,
)

_LOGGER = logging.getLogger(__name__)

MAX_API_RESPONSE_BYTES = 8 * 1024 * 1024
API_RESPONSE_CHUNK_BYTES = 64 * 1024
API_REQUEST_TIMEOUT_SECONDS = 30
HUB_ERROR_BODY_BYTES = 4096
HUB_ERROR_TEXT_CHARS = 200
ALERT_PAGE_SIZE = 500
MAX_ALERT_INSTANCES = 10000
_VALID_API_VERSIONS = frozenset({"v2", "v3"})
_V3_POWER_ACTION_MAP = {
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
    "start": ("wake_on_lan", False),
    "vm.start": ("wake_on_lan", False),
    "ct.start": ("wake_on_lan", False),
    "container.start": ("wake_on_lan", False),
}


def _validated_asset_id(value: Any, *, field: str = "id") -> str:
    """Return a safe asset identifier or reject the complete API snapshot."""
    if not isinstance(value, str):
        raise LabTetherApiError(f"API returned a non-string asset {field}")
    if not value or value != value.strip() or len(value) > MAX_ASSET_ID_LENGTH:
        raise LabTetherApiError(f"API returned an invalid asset {field}")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise LabTetherApiError(f"API returned an invalid asset {field}")
    return value


def _validate_optional_asset_string(asset: dict[str, Any], field: str) -> None:
    """Validate an optional asset string without rejecting future values."""
    if field not in asset:
        return
    value = asset[field]
    if not isinstance(value, str) or len(value) > MAX_ASSET_FIELD_LENGTH:
        raise LabTetherApiError(f"API returned an invalid asset {field}")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise LabTetherApiError(f"API returned an invalid asset {field}")


def hub_origin_is_valid(host: str, *, allow_insecure_http: bool = False) -> bool:
    """Return whether a credential-bearing API origin is safe and unambiguous."""
    if not host or any(ord(character) < 0x20 or ord(character) == 0x7F for character in host):
        return False
    parsed = urlparse(host)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.params
        or parsed.path not in {"", "/"}
    ):
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and port == 0:
        return False
    if parsed.scheme == "http" and not allow_insecure_http:
        hostname = parsed.hostname.rstrip(".").lower()
        if hostname != "localhost":
            try:
                if not ip_address(hostname).is_loopback:
                    return False
            except ValueError:
                return False
    return True


def console_url_or_none(value: Any) -> str | None:
    """Return the Hub's console address when it is a plain http(s) URL."""
    if not isinstance(value, str) or len(value) > MAX_ASSET_FIELD_LENGTH:
        return None
    value = value.strip()
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        return None
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    try:
        parsed.port
    except ValueError:
        return None
    return value


class LabTetherApiError(Exception):
    """Exception for LabTether API errors."""


class HubCACertificateError(LabTetherApiError):
    """The configured Hub CA certificate could not be used."""


class LabTetherPermissionError(LabTetherApiError):
    """The Hub accepted the API key but refused the request (missing scope)."""


class LabTetherHubError(LabTetherApiError):
    """The Hub answered with an error; the message is the Hub's own text."""


class LabTetherApiClient:
    """Client to interact with the LabTether REST API."""

    def __init__(
        self,
        host: str,
        api_key: str,
        session: ClientSession,
        ignore_cert_errors: bool = False,
        allow_insecure_http: bool = False,
        ssl_context: SSLContext | None = None,
        api_version: str | None = None,
    ) -> None:
        self._host = host.rstrip("/")
        if not hub_origin_is_valid(
            self._host,
            allow_insecure_http=allow_insecure_http,
        ):
            raise LabTetherApiError("Invalid or insecure hub URL")
        if api_version is not None and api_version not in _VALID_API_VERSIONS:
            raise LabTetherApiError("Invalid API version")
        self._api_key = api_key
        self._session = session
        self._ignore_cert_errors = ignore_cert_errors
        if ignore_cert_errors and ssl_context is not None:
            raise LabTetherApiError("CA certificate and TLS bypass cannot be combined")
        self._ssl_context = ssl_context
        self._api_version = api_version

    @property
    def host(self) -> str:
        """Return the hub host URL."""
        return self._host

    @property
    def api_version(self) -> str | None:
        """Return the detected hub API version, or None before discovery."""
        return self._api_version

    def _record_hub_identity(self, data: dict[str, Any]) -> None:
        self._api_version = "v3" if data.get("api_version") == "v3" else "v2"

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"}

    @property
    def _request_kwargs(self) -> dict[str, Any]:
        request_kwargs: dict[str, Any] = {
            "allow_redirects": False,
            "timeout": ClientTimeout(total=API_REQUEST_TIMEOUT_SECONDS),
        }
        if self._ignore_cert_errors:
            request_kwargs["ssl"] = False
        elif self._ssl_context is not None:
            request_kwargs["ssl"] = self._ssl_context
        return request_kwargs

    @staticmethod
    async def _read_bounded_json(resp, *, expected_type: type = dict) -> Any:
        """Read one bounded JSON value matching expected_type from a response."""
        content_length = resp.content_length
        if content_length is not None and content_length > MAX_API_RESPONSE_BYTES:
            raise LabTetherApiError("API response is too large")
        if resp.content_type != "application/json":
            raise LabTetherApiError("API returned a non-JSON response")

        body = bytearray()
        while len(body) <= MAX_API_RESPONSE_BYTES:
            chunk = await resp.content.read(
                min(API_RESPONSE_CHUNK_BYTES, MAX_API_RESPONSE_BYTES + 1 - len(body))
            )
            if not chunk:
                break
            body.extend(chunk)
        if len(body) > MAX_API_RESPONSE_BYTES:
            raise LabTetherApiError("API response is too large")

        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as err:
            raise LabTetherApiError("API returned invalid JSON") from err
        if not isinstance(payload, expected_type):
            kind = "list" if expected_type is list else "object"
            raise LabTetherApiError(f"API returned an invalid response {kind}")
        return payload

    @staticmethod
    async def _hub_error_text(resp) -> str:
        """Return the Hub's error message, or a plain line without a status code."""
        try:
            if resp.content_type == "application/json":
                payload = json.loads(await resp.content.read(HUB_ERROR_BODY_BYTES))
                message = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(message, str):
                    message = " ".join(message.split())[:HUB_ERROR_TEXT_CHARS]
                    if message and message.isprintable():
                        return message[:1].upper() + message[1:]
        except (ClientError, asyncio.TimeoutError, ValueError):
            pass
        if resp.status >= 500:
            return "The hub had an internal error"
        return "The hub refused the request"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        expected_type: type = dict,
        **kwargs: Any,
    ) -> Any:
        """Make a bounded request, authenticated except for identity discovery."""
        url = f"{self._host}{path}"
        request_kwargs = {
            **kwargs,
            **self._request_kwargs,
            "headers": self._headers if authenticated else {},
        }
        try:
            async with self._session.request(method, url, **request_kwargs) as resp:
                if resp.status == 401:
                    raise LabTetherApiError("Authentication failed")
                if resp.status == 403:
                    raise LabTetherPermissionError(
                        "The API key is missing a scope this request needs"
                    )
                if resp.status < 200 or resp.status >= 300:
                    _LOGGER.debug("LabTether %s %s answered HTTP %s", method, path, resp.status)
                    raise LabTetherHubError(await self._hub_error_text(resp))
                return await self._read_bounded_json(resp, expected_type=expected_type)
        except ClientSSLError as err:
            raise LabTetherApiError("TLS certificate verification failed") from err
        except asyncio.TimeoutError as err:
            raise LabTetherApiError("Connection timed out") from err
        except ClientError as err:
            raise LabTetherApiError("Connection failed") from err

    async def _get(
        self, path: str, params: dict | None = None, *, expected_type: type = dict
    ) -> Any:
        """Make an authenticated GET request."""
        return await self._request(
            "GET", path, params=params, expected_type=expected_type
        )

    async def _post(self, path: str, data: dict) -> Any:
        """Make an authenticated POST request."""
        return await self._request("POST", path, json=data)

    async def async_verify_hub_identity(self) -> None:
        """Require the canonical LabTether identity at the configured origin."""
        # Verify the public root before disclosing the API key to this origin.
        data = await self._request("GET", "/", authenticated=False)
        if data.get("service") != "labtether-hub":
            raise LabTetherApiError("The endpoint is not a LabTether hub")
        self._record_hub_identity(data)

    async def async_get_console_url(self) -> str | None:
        """Return the web console address the Hub names on its public root.

        The API origin answers with JSON only, so the hub device links here.
        Returns None when the Hub is unreachable or names no usable address.
        """
        try:
            data = await self._request("GET", "/", authenticated=False)
        except LabTetherApiError:
            return None
        if data.get("service") != "labtether-hub":
            return None
        self._record_hub_identity(data)
        return console_url_or_none(data.get("console_url"))

    async def async_get_setup_preview(self) -> dict[str, Any]:
        """Return a setup preview summary."""
        parsed = urlparse(self._host)
        await self.async_verify_hub_identity()
        assets = await self.async_get_assets()
        metrics = await self.async_get_metrics_overview()
        alerts_count = await self.async_get_firing_alerts_count()
        telemetry_assets = [asset for asset in assets if asset.get("type") in TELEMETRY_KINDS]
        switchable_assets = [
            asset
            for asset in assets
            if asset.get("type") in CONTROLLABLE_KINDS
            and asset.get("source", "") in POWER_ACTION_SOURCES
        ]
        sources = sorted({str(asset.get("source", "unknown")) for asset in assets})[:5]
        return {
            "host_label": parsed.netloc or self._host,
            "asset_count": len(assets),
            "telemetry_asset_count": len(telemetry_assets),
            "metric_asset_count": len(metrics),
            "switchable_asset_count": len(switchable_assets),
            "alerts_count": alerts_count,
            "sources_label": ", ".join(sources) if sources else "none",
        }

    async def _async_get_v3_assets(self) -> list[dict]:
        """Fetch and normalize v3 Rust Hub node summaries."""
        nodes = await self._get(API_V2_NODES, expected_type=list)
        if len(nodes) > MAX_ASSETS_PER_RESPONSE:
            raise LabTetherApiError(
                f"API returned more than {MAX_ASSETS_PER_RESPONSE} assets"
            )
        validated_assets: list[dict[str, Any]] = []
        seen_asset_ids: set[str] = set()
        for node in nodes:
            if not isinstance(node, dict):
                raise LabTetherApiError("API returned an invalid asset record")
            asset_id = _validated_asset_id(node.get("asset_id"), field="asset_id")
            if asset_id == "hub":
                raise LabTetherApiError("API returned a reserved asset id")
            if asset_id in seen_asset_ids:
                raise LabTetherApiError("API returned duplicate asset IDs")
            seen_asset_ids.add(asset_id)
            for field in ("name", "status", "platform", "type", "source"):
                _validate_optional_asset_string(node, field)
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
                or not isinstance(node["last_seen_unix"], int)
            ):
                raise LabTetherApiError("API returned an invalid asset last_seen_unix")
            source = node.get("source") or "agent"
            if source.lower() in EXCLUDED_SOURCES:
                continue
            metadata = dict(node["metadata"]) if "metadata" in node else {}
            for key in ("platform", "capabilities", "last_seen_unix"):
                if key in node:
                    metadata[key] = node[key]
            validated_assets.append(
                {
                    "id": asset_id,
                    "name": node.get("name") or asset_id,
                    "type": node.get("type") or "host",
                    "source": source,
                    "status": node.get("status") or "unknown",
                    "metadata": metadata,
                }
            )
        return validated_assets

    async def async_get_assets(self) -> list[dict]:
        """Get all assets, excluding HA-sourced ones to prevent circular mirroring."""
        if self._api_version == "v3":
            return await self._async_get_v3_assets()
        data = await self._get(API_ASSETS)
        if "assets" not in data:
            raise LabTetherApiError("API response is missing the assets collection")
        assets = data["assets"]
        if not isinstance(assets, list):
            raise LabTetherApiError("API returned an invalid assets collection")
        if len(assets) > MAX_ASSETS_PER_RESPONSE:
            raise LabTetherApiError(
                f"API returned more than {MAX_ASSETS_PER_RESPONSE} assets"
            )
        validated_assets: list[dict[str, Any]] = []
        seen_asset_ids: set[str] = set()
        for asset in assets:
            if not isinstance(asset, dict):
                raise LabTetherApiError("API returned an invalid asset record")

            asset_id = _validated_asset_id(asset.get("id"))
            if asset_id == "hub":
                raise LabTetherApiError("API returned a reserved asset id")
            if asset_id in seen_asset_ids:
                raise LabTetherApiError("API returned duplicate asset IDs")
            seen_asset_ids.add(asset_id)

            for field in ("name", "type", "source", "status"):
                _validate_optional_asset_string(asset, field)
            if "metadata" in asset and not isinstance(asset["metadata"], dict):
                raise LabTetherApiError("API returned invalid asset metadata")

            if asset.get("source", "").lower() in EXCLUDED_SOURCES:
                continue

            normalized_asset = dict(asset)
            normalized_asset.setdefault("metadata", {})
            validated_assets.append(normalized_asset)

        return validated_assets

    async def async_get_metrics_overview(self) -> dict[str, dict]:
        """Get latest metrics for all assets, keyed by asset_id."""
        if self._api_version == "v3":
            return {}
        data = await self._get(API_METRICS_OVERVIEW)
        entries = data.get("assets", [])
        if not isinstance(entries, list):
            raise LabTetherApiError("API returned an invalid metrics collection")
        if len(entries) > MAX_ASSETS_PER_RESPONSE:
            raise LabTetherApiError(
                f"API returned more than {MAX_ASSETS_PER_RESPONSE} metric records"
            )
        result: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise LabTetherApiError("API returned an invalid metric record")
            asset_id = _validated_asset_id(entry.get("asset_id"), field="metric asset_id")
            if asset_id in result:
                raise LabTetherApiError("API returned duplicate metric asset IDs")
            metrics = entry.get("metrics", {})
            if not isinstance(metrics, dict):
                raise LabTetherApiError("API returned invalid asset metrics")
            result[asset_id] = metrics
        return result

    async def _async_get_v3_firing_alerts_count(self) -> int:
        """Count active alerts returned by the v3 Rust Hub."""
        alerts = await self._get(API_V2_ALERTS, expected_type=list)
        if len(alerts) > MAX_ALERT_INSTANCES:
            raise LabTetherApiError("API alert list exceeded its safety limit")
        count = 0
        for alert in alerts:
            if not isinstance(alert, dict):
                raise LabTetherApiError("API returned an invalid alert record")
            _validated_asset_id(alert.get("asset_id"), field="alert asset_id")
            active = alert.get("active")
            if not isinstance(active, bool):
                raise LabTetherApiError("API returned an invalid alert active flag")
            if active:
                count += 1
        return count

    async def async_get_firing_alerts_count(self) -> int:
        """Count every page, or fail instead of publishing a partial count."""
        if self._api_version == "v3":
            return await self._async_get_v3_firing_alerts_count()
        seen_ids: set[str] = set()
        firing_ids: set[str] = set()
        for offset in range(0, MAX_ALERT_INSTANCES + 1, ALERT_PAGE_SIZE):
            data = await self._get(
                API_ALERTS_INSTANCES,
                params={"status": "firing", "limit": ALERT_PAGE_SIZE, "offset": offset},
            )
            instances = data.get("instances")
            if not isinstance(instances, list) or len(instances) > ALERT_PAGE_SIZE:
                raise LabTetherApiError("API returned an invalid alerts collection")
            previous_count = len(seen_ids)
            for instance in instances:
                if not isinstance(instance, dict):
                    raise LabTetherApiError("API returned an invalid alert record")
                alert_id = instance.get("id")
                if not isinstance(alert_id, str) or not alert_id:
                    raise LabTetherApiError("API returned an invalid alert ID")
                seen_ids.add(alert_id)
                if instance.get("status") == "firing":
                    firing_ids.add(alert_id)
            if len(seen_ids) > MAX_ALERT_INSTANCES:
                break
            if len(instances) < ALERT_PAGE_SIZE:
                return len(firing_ids)
            if len(seen_ids) == previous_count:
                raise LabTetherApiError("API alert pagination made no progress")
        raise LabTetherApiError("API alert pagination exceeded its safety limit")

    async def _async_run_v3_power_action(
        self, asset_id: str, action_id: str | None, params: dict | None
    ) -> dict:
        canonical_id = _validated_asset_id(asset_id)
        key = action_id.strip().lower() if isinstance(action_id, str) else ""
        mapped = _V3_POWER_ACTION_MAP.get(key)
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
        path = API_V2_ASSET_POWER.format(asset_id=quote(canonical_id, safe=""))
        return await self._post(path, body)

    async def async_run_action(
        self,
        asset_id: str,
        action_type: str = "connector_action",
        connector_id: str | None = None,
        action_id: str | None = None,
        params: dict | None = None,
    ) -> dict:
        """Run an action on a LabTether asset."""
        if self._api_version == "v3":
            return await self._async_run_v3_power_action(asset_id, action_id, params)
        body: dict[str, Any] = {"type": action_type, "target": asset_id}
        if connector_id:
            body["connector_id"] = connector_id
        if action_id:
            body["action_id"] = action_id
        if params:
            body["params"] = params
        return await self._post(API_ACTIONS_EXECUTE, body)
