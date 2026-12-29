"""DataUpdateCoordinator for LabTether."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from .const import (
    ALERTING_DEVICES_SHOWN,
    ASSET_IDENTITY_WINDOW_SECONDS,
    DOMAIN,
    DEFAULT_SCAN_INTERVAL,
    MAX_ASSET_IDENTITIES_PER_ENTRY,
    MEASURED_USAGE,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class LabTetherData:
    """One poll result with fixed asset membership and indexed asset IDs.

    Copy each asset's fields so caller edits cannot invalidate the index. Nested
    metadata and metrics are read-only by convention, and need no deep copy.
    Publish a new result when assets change, as the coordinator does each poll.
    """

    assets: Sequence[Mapping[str, Any]] = field(default_factory=tuple)
    metrics: dict[str, dict[str, Any]] = field(default_factory=dict)
    firing_alerts_count: int = 0
    alerting_device_names: Sequence[str] = field(default_factory=tuple)
    saved_actions: Sequence[Mapping[str, Any]] = field(default_factory=tuple)
    firing_alert_asset_ids: frozenset[str] = field(default_factory=frozenset)
    _assets_by_id: dict[str, Mapping[str, Any]] = field(
        init=False, repr=False, compare=False
    )
    _saved_actions_by_id: dict[str, Mapping[str, Any]] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        """Own the asset and saved-action collections and keep indexed lookups."""
        assets = tuple(MappingProxyType(dict(asset)) for asset in self.assets)
        index: dict[str, Mapping[str, Any]] = {}
        for asset in assets:
            asset_id = asset.get("id")
            if isinstance(asset_id, str):
                index.setdefault(asset_id, asset)
        actions = tuple(MappingProxyType(dict(action)) for action in self.saved_actions)
        actions_index: dict[str, Mapping[str, Any]] = {}
        for action in actions:
            action_id = action.get("id")
            if isinstance(action_id, str):
                actions_index.setdefault(action_id, action)
        object.__setattr__(self, "assets", assets)
        object.__setattr__(self, "_assets_by_id", index)
        object.__setattr__(self, "saved_actions", actions)
        object.__setattr__(self, "_saved_actions_by_id", actions_index)

    def get_asset(self, asset_id: str) -> Mapping[str, Any] | None:
        """Get an asset by ID."""
        return self._assets_by_id.get(asset_id)

    def get_metrics(self, asset_id: str) -> dict[str, Any]:
        """Get metrics for an asset, or empty dict if none."""
        return self.metrics.get(asset_id, {})

    def get_saved_action(self, action_id: str) -> Mapping[str, Any] | None:
        """Get a saved action by ID."""
        return self._saved_actions_by_id.get(action_id)


def _alerting_device_names(
    assets: Sequence[Mapping[str, Any]], alerts: Sequence[Sequence[str]]
) -> tuple[str, ...]:
    """Names of the devices with a firing alert, in order, without repeats."""
    ids = {asset_id for alert in alerts for asset_id in alert}
    names = {str(asset.get("name") or asset["id"]) for asset in assets if asset["id"] in ids}
    return tuple(sorted(names, key=str.casefold)[:ALERTING_DEVICES_SHOWN])


def _build_coordinator_class() -> type:
    """Build LabTetherCoordinator class when homeassistant is available."""
    from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
    from homeassistant.exceptions import ConfigEntryAuthFailed
    from .api import LabTetherApiClient
    from .errors import LabTetherApiError, LabTetherAuthError

    class LabTetherCoordinator(DataUpdateCoordinator[LabTetherData]):
        """Coordinator to poll LabTether API."""

        def __init__(
            self,
            hass: HomeAssistant,
            api: LabTetherApiClient,
            entry_id: str,
            scan_interval_seconds: int = DEFAULT_SCAN_INTERVAL,
            *,
            include_saved_actions: bool = False,
        ) -> None:
            super().__init__(
                hass,
                _LOGGER,
                name=DOMAIN,
                update_interval=timedelta(seconds=scan_interval_seconds),
            )
            self.api = api
            self.entry_id = entry_id
            self._include_saved_actions = include_saved_actions
            # Asset ID -> monotonic time it was last seen, within the window.
            self._seen_asset_ids: dict[str, float] = {}
            self._clock = time.monotonic

        async def _async_update_data(self) -> LabTetherData:
            """Fetch data from LabTether API."""
            if getattr(self.api, "api_version", "v2") is None and hasattr(
                self.api, "async_verify_hub_identity"
            ):
                try:
                    await self.api.async_verify_hub_identity()
                except LabTetherApiError as err:
                    raise UpdateFailed(str(err)) from err
            fetch_saved_actions = (
                self._include_saved_actions
                and getattr(self.api, "api_version", None) == "v3"
                and callable(getattr(self.api, "async_get_saved_actions", None))
            )
            requests = [
                asyncio.create_task(self.api.async_get_assets()),
                asyncio.create_task(self.api.async_get_metrics_overview()),
                asyncio.create_task(self.api.async_get_firing_alerts()),
            ]
            if fetch_saved_actions:
                requests.append(asyncio.create_task(self.api.async_get_saved_actions()))
            try:
                try:
                    results = await asyncio.gather(*requests)
                except BaseException:
                    # gather propagates failures without stopping sibling requests.
                    # Finish their cleanup before a failed/cancelled poll returns.
                    for request in requests:
                        request.cancel()
                    await asyncio.gather(*requests, return_exceptions=True)
                    raise
            except LabTetherAuthError as err:
                raise ConfigEntryAuthFailed from err
            except LabTetherApiError as err:
                raise UpdateFailed(str(err)) from err

            assets, metrics, alerts = results[0], results[1], results[2]
            saved_actions = results[3] if fetch_saved_actions else ()

            # Bound how many distinct asset IDs (and so entities) a Hub can
            # create in a day, without stopping for good under normal churn.
            now = self._clock()
            cutoff = now - ASSET_IDENTITY_WINDOW_SECONDS
            seen_asset_ids = {
                asset_id: last_seen
                for asset_id, last_seen in self._seen_asset_ids.items()
                if last_seen >= cutoff
            }
            seen_asset_ids.update(dict.fromkeys((asset["id"] for asset in assets), now))
            if len(seen_asset_ids) > MAX_ASSET_IDENTITIES_PER_ENTRY:
                raise UpdateFailed(
                    "This hub has more devices than the integration can load. The "
                    f"limit is {MAX_ASSET_IDENTITIES_PER_ENTRY} different devices in 24 hours."
                )

            self._seen_asset_ids = seen_asset_ids
            # A v3 Hub sends usage with each device instead of in one overview.
            measured = {
                asset["id"]: asset[MEASURED_USAGE]
                for asset in assets
                if asset.get(MEASURED_USAGE)
            }
            alert_ids = frozenset(asset_id for alert in alerts for asset_id in alert)
            return LabTetherData(
                assets=assets,
                metrics={**metrics, **measured},
                firing_alerts_count=len(alerts),
                alerting_device_names=_alerting_device_names(assets, alerts),
                saved_actions=saved_actions,
                firing_alert_asset_ids=alert_ids,
            )

        def apply_live_event(self, event: Mapping[str, Any]) -> bool:
            """Apply one live WebSocket HubEvent to current data immediately.

            Returns True when coordinator state changed or an unknown asset appeared.
            """
            current = getattr(self, "data", None)
            if not isinstance(current, LabTetherData):
                return False
            kind = event.get("event")
            asset_id = event.get("asset_id")
            if not isinstance(kind, str) or not isinstance(asset_id, str) or not asset_id:
                return False

            if kind in ("agent_connected", "agent_disconnected"):
                new_status = "online" if kind == "agent_connected" else "offline"
                return self._update_asset_status(current, asset_id, new_status)

            if kind == "heartbeat_received":
                hb = event.get("heartbeat")
                if not isinstance(hb, Mapping):
                    return False
                if current.get_asset(asset_id) is None:
                    return True
                hb_status = hb.get("status")
                if isinstance(hb_status, str) and hb_status.strip():
                    return self._update_asset_status(current, asset_id, hb_status.strip())
                return False

            if kind == "alert_changed":
                active = bool(event.get("active", False))
                next_ids = (
                    current.firing_alert_asset_ids | {asset_id}
                    if active
                    else current.firing_alert_asset_ids - {asset_id}
                )
                if next_ids == current.firing_alert_asset_ids:
                    return False
                next_names = _alerting_device_names(
                    current.assets, [[aid] for aid in next_ids]
                )
                updated = LabTetherData(
                    assets=current.assets,
                    metrics=current.metrics,
                    firing_alerts_count=len(next_ids),
                    alerting_device_names=next_names,
                    saved_actions=current.saved_actions,
                    firing_alert_asset_ids=next_ids,
                )
                self._publish_live_data(updated)
                return True

            return False

        def _update_asset_status(
            self, current: LabTetherData, asset_id: str, new_status: str
        ) -> bool:
            existing = current.get_asset(asset_id)
            if existing is None:
                return True
            if str(existing.get("status") or "").strip().lower() == new_status.lower():
                return False
            next_assets = [
                {**dict(asset), "status": new_status}
                if asset.get("id") == asset_id
                else dict(asset)
                for asset in current.assets
            ]
            updated = LabTetherData(
                assets=next_assets,
                metrics=current.metrics,
                firing_alerts_count=current.firing_alerts_count,
                alerting_device_names=current.alerting_device_names,
                saved_actions=current.saved_actions,
                firing_alert_asset_ids=current.firing_alert_asset_ids,
            )
            self._publish_live_data(updated)
            return True

        def _publish_live_data(self, updated: LabTetherData) -> None:
            setter = getattr(self, "async_set_updated_data", None)
            if callable(setter):
                setter(updated)
            else:
                self.data = updated

    return LabTetherCoordinator


try:
    LabTetherCoordinator = _build_coordinator_class()
except ImportError:
    # homeassistant not installed — coordinator unavailable outside HA runtime.
    # LabTetherData remains importable for standalone testing.
    LabTetherCoordinator = None  # type: ignore[assignment,misc]
