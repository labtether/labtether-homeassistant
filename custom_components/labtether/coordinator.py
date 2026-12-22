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
    _assets_by_id: dict[str, Mapping[str, Any]] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        """Own the asset collection and keep the first match for each ID."""
        assets = tuple(MappingProxyType(dict(asset)) for asset in self.assets)
        index: dict[str, Mapping[str, Any]] = {}
        for asset in assets:
            asset_id = asset.get("id")
            if isinstance(asset_id, str):
                index.setdefault(asset_id, asset)
        object.__setattr__(self, "assets", assets)
        object.__setattr__(self, "_assets_by_id", index)

    def get_asset(self, asset_id: str) -> Mapping[str, Any] | None:
        """Get an asset by ID."""
        return self._assets_by_id.get(asset_id)

    def get_metrics(self, asset_id: str) -> dict[str, Any]:
        """Get metrics for an asset, or empty dict if none."""
        return self.metrics.get(asset_id, {})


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
        ) -> None:
            super().__init__(
                hass,
                _LOGGER,
                name=DOMAIN,
                update_interval=timedelta(seconds=scan_interval_seconds),
            )
            self.api = api
            self.entry_id = entry_id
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
            requests = (
                asyncio.create_task(self.api.async_get_assets()),
                asyncio.create_task(self.api.async_get_metrics_overview()),
                asyncio.create_task(self.api.async_get_firing_alerts()),
            )
            try:
                try:
                    assets, metrics, alerts = await asyncio.gather(*requests)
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
            return LabTetherData(
                assets=assets,
                metrics={**metrics, **measured},
                firing_alerts_count=len(alerts),
                alerting_device_names=_alerting_device_names(assets, alerts),
            )

    return LabTetherCoordinator


try:
    LabTetherCoordinator = _build_coordinator_class()
except ImportError:
    # homeassistant not installed — coordinator unavailable outside HA runtime.
    # LabTetherData remains importable for standalone testing.
    LabTetherCoordinator = None  # type: ignore[assignment,misc]
