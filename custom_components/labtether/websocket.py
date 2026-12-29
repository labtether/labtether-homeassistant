"""Live WebSocket event stream for LabTether Hub 3.0."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any

from aiohttp import (
    ClientError,
    ClientSSLError,
    WSCloseCode,
    WSMsgType,
    WSServerHandshakeError,
)

from .const import (
    API_V2_EVENTS_WS,
    EVENT_ALERT,
    EVENT_COMMAND_COMPLETED,
    EVENT_DEVICE_STATUS,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from .api import LabTetherApiClient
    from .coordinator import LabTetherCoordinator

_LOGGER = logging.getLogger(__name__)

WS_INITIAL_BACKOFF_SECONDS = 1.0
WS_MAX_BACKOFF_SECONDS = 30.0
WS_REFRESH_DEBOUNCE_SECONDS = 0.5


class LabTetherEventStream:
    """Maintain a live /api/v2/events/ws connection with backoff and HA bus events."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: LabTetherApiClient,
        coordinator: LabTetherCoordinator,
        *,
        initial_backoff: float = WS_INITIAL_BACKOFF_SECONDS,
        max_backoff: float = WS_MAX_BACKOFF_SECONDS,
        refresh_debounce: float = WS_REFRESH_DEBOUNCE_SECONDS,
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._coordinator = coordinator
        self._initial_backoff = initial_backoff
        self._max_backoff = max_backoff
        self._refresh_debounce = refresh_debounce
        self._task: asyncio.Task[None] | None = None
        self._refresh_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._status = "idle"
        self._events_received = 0

    @property
    def status(self) -> str:
        """Return the current connection state for diagnostics."""
        return self._status

    @property
    def events_received(self) -> int:
        """Return how many valid Hub events were processed."""
        return self._events_received

    def start(self) -> None:
        """Start the background listener when connected to a v3 Hub."""
        if getattr(self._client, "api_version", None) != "v3":
            self._status = "unsupported"
            return
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._status = "connecting"
        self._task = asyncio.create_task(self._run(), name=f"labtether_ws_{self._entry.entry_id}")

    async def async_stop(self) -> None:
        """Cancel the listener and any pending debounced refresh."""
        self._stopping = True
        self._status = "stopped"
        for task in (self._refresh_task, self._task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._refresh_task = None
        self._task = None

    def _trigger_reauth(self) -> None:
        start_reauth = getattr(self._entry, "async_start_reauth", None)
        if callable(start_reauth):
            start_reauth(self._hass)

    def _schedule_refresh(self) -> None:
        if self._stopping:
            return
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        self._refresh_task = asyncio.create_task(self._debounced_refresh())

    async def _debounced_refresh(self) -> None:
        try:
            if self._refresh_debounce > 0:
                await asyncio.sleep(self._refresh_debounce)
            if not self._stopping:
                await self._coordinator.async_request_refresh()
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Debounced refresh after live event failed: %s", err)

    async def _run(self) -> None:
        backoff = self._initial_backoff
        while not self._stopping:
            try:
                url, kwargs = self._client.ws_connect_kwargs(API_V2_EVENTS_WS)
                async with self._client.session.ws_connect(url, **kwargs) as ws:
                    self._status = "connected"
                    backoff = self._initial_backoff
                    _LOGGER.debug(
                        "Connected to LabTether live event stream at %s",
                        self._client.host_label,
                    )
                    async for msg in ws:
                        if self._stopping:
                            return
                        if msg.type == WSMsgType.TEXT:
                            self.handle_raw_message(msg.data)
                        elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED):
                            if msg.data == WSCloseCode.POLICY_VIOLATION or ws.close_code == WSCloseCode.POLICY_VIOLATION:
                                self._status = "auth_failed"
                                _LOGGER.warning(
                                    "LabTether revoked live event access on %s; requesting reauthentication",
                                    self._client.host_label,
                                )
                                self._trigger_reauth()
                                return
                            break
                        elif msg.type == WSMsgType.ERROR:
                            break
            except asyncio.CancelledError:
                return
            except WSServerHandshakeError as err:
                if err.status == 401:
                    self._status = "auth_failed"
                    _LOGGER.warning(
                        "LabTether rejected the API key on the live event stream for %s; requesting reauthentication",
                        self._client.host_label,
                    )
                    self._trigger_reauth()
                    return
                if err.status == 403:
                    self._status = "forbidden"
                    _LOGGER.warning(
                        "LabTether API key for %s lacks the events:read scope; falling back to polling",
                        self._client.host_label,
                    )
                    return
                if err.status == 404:
                    self._status = "unsupported"
                    return
                _LOGGER.debug(
                    "LabTether live event handshake failed on %s (status %s); retrying",
                    self._client.host_label,
                    err.status,
                )
            except (ClientSSLError, ClientError, asyncio.TimeoutError, OSError) as err:
                _LOGGER.debug(
                    "LabTether live event stream disconnected on %s (%s); retrying",
                    self._client.host_label,
                    err,
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Unexpected LabTether live event stream error: %s", err)

            if self._stopping:
                return
            self._status = "reconnecting"
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                return
            backoff = min(backoff * 2.0, self._max_backoff)

    def handle_raw_message(self, raw: str) -> None:
        """Decode one text frame from /api/v2/events/ws and dispatch it."""
        try:
            payload = json.loads(raw)
        except ValueError:
            return
        if not isinstance(payload, dict):
            return
        self.handle_event(payload)

    def _device_name(self, asset_id: str) -> str:
        asset = self._coordinator.data.get_asset(asset_id) if self._coordinator.data else None
        if asset is not None and asset.get("name"):
            return str(asset["name"])
        return asset_id

    def _hub_name(self) -> str:
        return str(getattr(self._coordinator, "hub_name", "") or "LabTether Hub")

    def _fire_bus_event(self, event_type: str, data: dict[str, Any]) -> None:
        bus = getattr(self._hass, "bus", None)
        async_fire = getattr(bus, "async_fire", None)
        if callable(async_fire):
            async_fire(event_type, data)

    def handle_event(self, payload: dict[str, Any]) -> None:
        """Apply one HubEvent to coordinator state and fire the matching HA event."""
        kind = payload.get("event")
        asset_id = payload.get("asset_id")
        if not isinstance(kind, str) or not isinstance(asset_id, str) or not asset_id:
            return

        self._events_received += 1
        base = {
            "entry_id": self._entry.entry_id,
            "hub_name": self._hub_name(),
            "asset_id": asset_id,
            "device_name": self._device_name(asset_id),
        }

        if kind in ("agent_connected", "agent_disconnected"):
            online = kind == "agent_connected"
            event_data: dict[str, Any] = {**base, "online": online}
            if online:
                if isinstance(payload.get("platform"), str):
                    event_data["platform"] = payload["platform"]
                if isinstance(payload.get("capabilities"), list):
                    event_data["capabilities"] = list(payload["capabilities"])
            if hasattr(self._coordinator, "apply_live_event"):
                self._coordinator.apply_live_event(payload)
            self._fire_bus_event(EVENT_DEVICE_STATUS, event_data)
            self._schedule_refresh()
        elif kind == "alert_changed":
            active = bool(payload.get("active", False))
            acknowledged = bool(payload.get("acknowledged", False))
            summary = str(payload.get("summary") or "")
            if hasattr(self._coordinator, "apply_live_event"):
                self._coordinator.apply_live_event(payload)
            self._fire_bus_event(
                EVENT_ALERT,
                {
                    **base,
                    "active": active,
                    "acknowledged": acknowledged,
                    "summary": summary,
                },
            )
            self._schedule_refresh()
        elif kind == "heartbeat_received":
            changed = (
                self._coordinator.apply_live_event(payload)
                if hasattr(self._coordinator, "apply_live_event")
                else False
            )
            if changed:
                self._schedule_refresh()
        elif kind == "command_completed":
            reply = payload.get("reply") if isinstance(payload.get("reply"), dict) else {}
            self._fire_bus_event(
                EVENT_COMMAND_COMPLETED,
                {
                    **base,
                    "request_id": str(payload.get("request_id") or ""),
                    "status": str(reply.get("status") or ""),
                    "exit_code": reply.get("exit_code"),
                },
            )
