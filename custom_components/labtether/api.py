"""LabTether API client."""

from __future__ import annotations

import asyncio
import logging
from ssl import SSLContext
from typing import Any
from urllib.parse import quote, urlparse

from aiohttp import (
    ClientError,
    ClientSession,
    ClientSSLError,
    ClientTimeout,
    ServerTimeoutError,
)

from . import api_v3
from .const import (
    API_ASSETS,
    API_METRICS_OVERVIEW,
    API_ALERTS_INSTANCES,
    API_ACTIONS_EXECUTE,
    API_DISCOVER,
    API_V2_ACTIONS,
    API_V2_ACTION_RUN,
    API_V2_ALERT_ACK,
    API_V2_NODES,
    API_V2_ALERTS,
    API_V2_ASSET_POWER,
    API_V2_GUEST_ACTION,
    EXCLUDED_SOURCES,
    MAX_ASSETS_PER_RESPONSE,
    asset_is_switchable,
    asset_usage_metrics,
)
from .http_helpers import (
    API_RESPONSE_CHUNK_BYTES as API_RESPONSE_CHUNK_BYTES,
    HUB_ERROR_BODY_BYTES as HUB_ERROR_BODY_BYTES,
    HUB_ERROR_TEXT_CHARS as HUB_ERROR_TEXT_CHARS,
    MAX_API_RESPONSE_BYTES as MAX_API_RESPONSE_BYTES,
    hub_error_text,
    read_bounded_json,
)
from .errors import (
    HubCACertificateError as HubCACertificateError,
    LabTetherApiError,
    LabTetherAuthError,
    LabTetherHubError,
    LabTetherNoAnswerError,
    LabTetherNotHubError,
    LabTetherPermissionError,
    LabTetherResponseError,
    LabTetherTimeoutError,
    LabTetherTLSError,
)
from .validation import (
    console_url_or_none,
    hub_origin_is_valid as hub_origin_is_valid,
    validate_optional_asset_string,
    validated_asset_id,
)

_LOGGER = logging.getLogger(__name__)

API_REQUEST_TIMEOUT_SECONDS = 30
API_CONNECT_TIMEOUT_SECONDS = 10
WS_HEARTBEAT_SECONDS = 30.0
WS_MAX_MESSAGE_BYTES = 256 * 1024
HUB_VERSION_CHARS = 64
ALERT_PAGE_SIZE = 500
MAX_ALERT_INSTANCES = 10000
_VALID_API_VERSIONS = frozenset({"v2", "v3"})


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
        self._hub_version: str | None = None

    @property
    def host(self) -> str:
        """Return the hub host URL."""
        return self._host

    @property
    def session(self) -> ClientSession:
        """Return the shared aiohttp ClientSession."""
        return self._session

    @property
    def api_version(self) -> str | None:
        """Return the detected hub API version, or None before discovery."""
        return self._api_version

    @property
    def hub_version(self) -> str | None:
        """Return the version the hub names on its public root, if any."""
        return self._hub_version

    @property
    def host_label(self) -> str:
        """Return the hub's host and port, as a person reads it."""
        return urlparse(self._host).netloc or self._host

    def _record_hub_identity(self, data: dict[str, Any]) -> None:
        version = data.get("version")
        if not isinstance(version, str) or not version.isprintable():
            version = ""
        self._hub_version = version.strip()[:HUB_VERSION_CHARS] or None
        self._api_version = "v3" if api_v3.is_v3_identity(data) else "v2"

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"}

    @property
    def _request_kwargs(self) -> dict[str, Any]:
        request_kwargs: dict[str, Any] = {
            "allow_redirects": False,
            "timeout": ClientTimeout(
                total=API_REQUEST_TIMEOUT_SECONDS,
                sock_connect=API_CONNECT_TIMEOUT_SECONDS,
            ),
        }
        if self._ignore_cert_errors:
            request_kwargs["ssl"] = False
        elif self._ssl_context is not None:
            request_kwargs["ssl"] = self._ssl_context
        return request_kwargs

    def ws_connect_kwargs(self, path: str) -> tuple[str, dict[str, Any]]:
        """Build the WebSocket URL and aiohttp ws_connect keyword arguments."""
        scheme = "wss" if self._host.startswith("https://") else "ws"
        ws_url = f"{scheme}://{self._host.split('://', 1)[1]}{path}"
        kwargs: dict[str, Any] = {
            "headers": self._headers,
            "heartbeat": WS_HEARTBEAT_SECONDS,
            "max_msg_size": WS_MAX_MESSAGE_BYTES,
        }
        if self._ignore_cert_errors:
            kwargs["ssl"] = False
        elif self._ssl_context is not None:
            kwargs["ssl"] = self._ssl_context
        return ws_url, kwargs

    _read_bounded_json = staticmethod(read_bounded_json)
    _hub_error_text = staticmethod(hub_error_text)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        expected_type: type | None = dict,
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
                    raise LabTetherAuthError("Authentication failed")
                if resp.status == 403:
                    raise LabTetherPermissionError(
                        "The API key is missing a scope this request needs"
                    )
                if resp.status < 200 or resp.status >= 300:
                    _LOGGER.debug("LabTether %s %s answered HTTP %s", method, path, resp.status)
                    raise LabTetherHubError(await self._hub_error_text(resp), resp.status)
                if expected_type is None and resp.status == 204:
                    return {}
                return await self._read_bounded_json(
                    resp, expected_type=expected_type or dict
                )
        except ClientSSLError as err:
            raise LabTetherTLSError(
                f"The certificate of {self.host_label} is not trusted"
            ) from err
        except ServerTimeoutError as err:
            # Only the connect step has its own limit, so nothing answered.
            raise LabTetherNoAnswerError(f"No answer from {self.host_label}") from err
        except asyncio.TimeoutError as err:
            raise LabTetherTimeoutError("The hub took too long to answer") from err
        except ClientError as err:
            raise LabTetherNoAnswerError(f"No answer from {self.host_label}") from err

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

    async def _async_read_hub_identity(self) -> dict[str, Any]:
        """Read who answers at this address, without sending the API key."""
        try:
            try:
                data = await self._request("GET", "/", authenticated=False)
            except LabTetherHubError as err:
                if err.status != 404:
                    raise
                # The first 3.0 Hubs have no root route, only this one.
                data = api_v3.identity_from_discover(
                    await self._request("GET", API_DISCOVER, authenticated=False)
                )
        except LabTetherHubError as err:
            if err.status >= 500:
                raise
            raise self._not_a_hub() from err
        except (
            LabTetherResponseError,
            LabTetherAuthError,
            LabTetherPermissionError,
        ) as err:
            # A Hub needs no key here; a sign-in page in front of it would.
            raise self._not_a_hub() from err
        if data.get("service") != "labtether-hub":
            raise self._not_a_hub()
        self._record_hub_identity(data)
        return data

    def _not_a_hub(self) -> LabTetherNotHubError:
        return LabTetherNotHubError(
            f"{self.host_label} answered, but it is not a LabTether hub"
        )

    async def async_verify_hub_identity(self) -> None:
        """Require a LabTether hub at this address before the API key is sent."""
        await self._async_read_hub_identity()

    async def async_get_console_url(self) -> str | None:
        """Return the web console address for the Hub device's Visit link.

        A v2 Hub names its separate console on its public root. A v3 Hub serves
        the browser console on the Hub's own address.
        """
        try:
            data = await self._async_read_hub_identity()
        except LabTetherApiError:
            return None
        console_url = console_url_or_none(data.get("console_url"))
        if console_url is not None:
            return console_url
        if self._api_version == "v3":
            return console_url_or_none(self._host)
        return None

    async def async_get_setup_preview(self) -> dict[str, Any]:
        """Return a setup preview summary."""
        await self.async_verify_hub_identity()
        assets = await self.async_get_assets()
        metrics = await self.async_get_metrics_overview()
        alerts_count = await self.async_get_firing_alerts_count()
        telemetry_assets = [asset for asset in assets if asset_usage_metrics(asset)]
        switchable_assets = [
            asset
            for asset in assets
            if asset_is_switchable(asset, self._api_version)
        ]
        sources = sorted({str(asset["source"]) for asset in assets if asset.get("source")})[:5]
        return {
            "host_label": self.host_label,
            "asset_count": len(assets),
            "telemetry_asset_count": len(telemetry_assets),
            "metric_asset_count": len(metrics),
            "switchable_asset_count": len(switchable_assets),
            "alerts_count": alerts_count,
            "sources_label": ", ".join(sources),
        }

    async def async_get_assets(self) -> list[dict]:
        """Get all assets, excluding HA-sourced ones to prevent circular mirroring."""
        if self._api_version == "v3":
            return api_v3.assets_from_nodes(await self._get(API_V2_NODES, expected_type=list))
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

            asset_id = validated_asset_id(asset.get("id"))
            if asset_id == "hub":
                raise LabTetherApiError("API returned a reserved asset id")
            if asset_id in seen_asset_ids:
                raise LabTetherApiError("API returned duplicate asset IDs")
            seen_asset_ids.add(asset_id)

            for field in ("name", "type", "source", "status"):
                validate_optional_asset_string(asset, field)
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
            # A v3 Hub sends them with each device.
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
            asset_id = validated_asset_id(entry.get("asset_id"), field="metric asset_id")
            if asset_id in result:
                raise LabTetherApiError("API returned duplicate metric asset IDs")
            metrics = entry.get("metrics", {})
            if not isinstance(metrics, dict):
                raise LabTetherApiError("API returned invalid asset metrics")
            result[asset_id] = metrics
        return result

    async def async_get_firing_alerts_count(self) -> int:
        """Return how many alerts are firing."""
        return len(await self.async_get_firing_alerts())

    async def async_get_firing_alerts(self) -> list[list[str]]:
        """Return the device IDs of each firing alert.

        Reads every page, or fails instead of publishing a partial list.
        """
        if self._api_version == "v3":
            return api_v3.firing_alerts(
                await self._get(API_V2_ALERTS, expected_type=list), MAX_ALERT_INSTANCES
            )
        seen_ids: set[str] = set()
        firing: dict[str, list[str]] = {}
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
                    firing[alert_id] = _alert_asset_ids(instance)
            if len(seen_ids) > MAX_ALERT_INSTANCES:
                break
            if len(instances) < ALERT_PAGE_SIZE:
                return list(firing.values())
            if len(seen_ids) == previous_count:
                raise LabTetherApiError("API alert pagination made no progress")
        raise LabTetherApiError("API alert pagination exceeded its safety limit")

    async def _async_run_v3_power_action(
        self,
        asset_id: str,
        connector_id: str | None,
        action_id: str | None,
        params: dict | None,
    ) -> dict:
        quoted_asset_id = quote(validated_asset_id(asset_id), safe="")
        guest_verb = api_v3.guest_action(connector_id, action_id)
        if guest_verb is not None:
            path = API_V2_GUEST_ACTION.format(
                asset_id=quoted_asset_id, action=guest_verb
            )
            return await self._request("POST", path, expected_type=None)
        path = API_V2_ASSET_POWER.format(asset_id=quoted_asset_id)
        request = api_v3.power_request(action_id, params)
        return api_v3.require_power_done(await self._post(path, request))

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
            return await self._async_run_v3_power_action(
                asset_id, connector_id, action_id, params
            )
        body: dict[str, Any] = {"type": action_type, "target": asset_id}
        if connector_id:
            body["connector_id"] = connector_id
        if action_id:
            body["action_id"] = action_id
        if params:
            body["params"] = params
        return await self._post(API_ACTIONS_EXECUTE, body)

    async def async_get_saved_actions(self) -> list[dict[str, Any]]:
        """List saved actions on a v3 Hub, returning [] when unsupported or unscoped."""
        if self._api_version != "v3":
            return []
        try:
            items = await self._get(API_V2_ACTIONS, expected_type=list)
        except LabTetherPermissionError:
            return []
        except LabTetherHubError as err:
            if err.status == 404:
                return []
            raise
        return api_v3.saved_actions_from_response(items)

    async def async_run_saved_action(self, action_id: str) -> dict[str, Any]:
        """Trigger a saved action by ID on a v3 Hub."""
        if self._api_version != "v3":
            raise LabTetherApiError("Saved actions require LabTether Hub 3.0 or newer")
        quoted_id = quote(validated_asset_id(action_id, field="action id"), safe="")
        path = API_V2_ACTION_RUN.format(action_id=quoted_id)
        return api_v3.require_action_run_accepted(await self._request("POST", path))

    async def async_acknowledge_alert(self, asset_id: str) -> dict[str, Any]:
        """Acknowledge an active device alert on a v3 Hub."""
        if self._api_version != "v3":
            raise LabTetherApiError("Acknowledging alerts requires LabTether Hub 3.0 or newer")
        quoted_id = quote(validated_asset_id(asset_id), safe="")
        path = API_V2_ALERT_ACK.format(asset_id=quoted_id)
        return await self._request("POST", path)


def _alert_asset_ids(instance: dict[str, Any]) -> list[str]:
    """Return the devices a v2 alert names; many rules cover more than one."""
    scope = instance.get("firing_scope")
    ids = scope.get("asset_ids") if isinstance(scope, dict) else None
    if not isinstance(ids, list) or not ids:
        labels = instance.get("labels")
        ids = [labels.get("asset_id")] if isinstance(labels, dict) else []
    return [asset_id for asset_id in ids if isinstance(asset_id, str) and asset_id]
