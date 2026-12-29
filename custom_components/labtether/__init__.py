"""The LabTether integration."""

from __future__ import annotations

import logging

from homeassistant import config_entries as ha_config_entries
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.exceptions import ConfigEntryNotReady
import voluptuous as vol

from .api import LabTetherApiClient
from .errors import HubCACertificateError
from .services import (
    SERVICE_ACKNOWLEDGE_ALERT as SERVICE_ACKNOWLEDGE_ALERT,
    SERVICE_ACKNOWLEDGE_ALERT_SCHEMA as SERVICE_ACKNOWLEDGE_ALERT_SCHEMA,
    SERVICE_RUN_ACTION as SERVICE_RUN_ACTION,
    SERVICE_RUN_ACTION_SCHEMA as SERVICE_RUN_ACTION_SCHEMA,
    SERVICE_RUN_SAVED_ACTION as SERVICE_RUN_SAVED_ACTION,
    SERVICE_RUN_SAVED_ACTION_SCHEMA as SERVICE_RUN_SAVED_ACTION_SCHEMA,
    asset_of_device as _asset_of_device,
    register_run_action_service as _services_register_run_action,
    run_action_enabled as _run_action_enabled,
    select_service_target as _select_service_target,
    sync_services as _services_sync,
)
from .tls import async_load_hub_ca_context
from .websocket import LabTetherEventStream
from .const import (
    DOMAIN,
    CONF_HOST,
    CONF_API_KEY,
    CONF_CA_CERTIFICATE,
    CONF_ALLOW_INSECURE_HTTP,
    CONF_IGNORE_CERT_ERRORS,
    CONF_IMPORT_BINARY_SENSORS,
    CONF_IMPORT_SENSORS,
    CONF_IMPORT_SWITCHES,
    CONF_SCAN_INTERVAL,
    DEFAULT_ALLOW_INSECURE_HTTP,
    DEFAULT_IMPORT_BINARY_SENSORS,
    DEFAULT_IMPORT_SENSORS,
    DEFAULT_IMPORT_SWITCHES,
    DEFAULT_SCAN_INTERVAL,
    PLATFORMS,
    entry_pref,
    scan_interval_or_default,
    usage_metrics,
    hub_device_name,
    asset_is_switchable,
    hub_registry_key,
    asset_registry_key,
    ca_issue_id,
)
from .coordinator import LabTetherCoordinator

_LOGGER = logging.getLogger(__name__)


def _build_client(hass: HomeAssistant, entry: ConfigEntry, ssl_context=None) -> LabTetherApiClient:
    session = async_get_clientsession(hass)
    return LabTetherApiClient(
        host=entry.data[CONF_HOST],
        api_key=entry.data[CONF_API_KEY],
        session=session,
        ignore_cert_errors=bool(entry_pref(entry, CONF_IGNORE_CERT_ERRORS, False)),
        allow_insecure_http=bool(
            entry.data.get(CONF_ALLOW_INSECURE_HTTP, DEFAULT_ALLOW_INSECURE_HTTP)
        ),
        ssl_context=ssl_context,
    )


def _ensure_hub_device(
    hass: HomeAssistant, entry: ConfigEntry, configuration_url: str | None
):
    """Ensure the hub device exists even if hub entities are disabled."""
    device_registry = dr.async_get(hass)
    return device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, hub_registry_key(entry.entry_id))},
        name=hub_device_name(entry),
        manufacturer="LabTether",
        model="Hub",
        configuration_url=configuration_url,
    )


def _legacy_unique_id_migrations(coordinator: LabTetherCoordinator) -> dict[tuple[str, str], str]:
    """Build entity-registry unique-id migrations for older global IDs."""
    entry_id = coordinator.entry_id
    migrations = {
        ("binary_sensor", f"{DOMAIN}_hub_status"): f"{DOMAIN}_{entry_id}_hub_status",
        ("sensor", f"{DOMAIN}_hub_total_assets"): f"{DOMAIN}_{entry_id}_hub_total_assets",
        ("sensor", f"{DOMAIN}_hub_active_alerts"): f"{DOMAIN}_{entry_id}_hub_active_alerts",
    }

    for asset in coordinator.data.assets:
        asset_id = asset.get("id")
        if not asset_id:
            continue

        migrations[("binary_sensor", f"{DOMAIN}_{asset_id}_status")] = (
            f"{DOMAIN}_{entry_id}_{asset_id}_status"
        )

        for metric_key in usage_metrics(asset.get("type")):
            migrations[("sensor", f"{DOMAIN}_{asset_id}_{metric_key}")] = (
                f"{DOMAIN}_{entry_id}_{asset_id}_{metric_key}"
            )

        if asset_is_switchable(asset, getattr(coordinator.api, "api_version", None)):
            migrations[("switch", f"{DOMAIN}_{asset_id}_power")] = (
                f"{DOMAIN}_{entry_id}_{asset_id}_power"
            )

    return migrations


def _migrate_entity_unique_ids(hass: HomeAssistant, entry: ConfigEntry, coordinator: LabTetherCoordinator) -> None:
    """Migrate older global entity unique IDs to per-entry namespaced IDs."""
    entity_registry = er.async_get(hass)
    migrations = _legacy_unique_id_migrations(coordinator)
    for entity_entry in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        entity_domain = entity_entry.entity_id.partition(".")[0]
        new_unique_id = migrations.get((entity_domain, entity_entry.unique_id))
        if new_unique_id and new_unique_id != entity_entry.unique_id:
            entity_registry.async_update_entity(
                entity_entry.entity_id, new_unique_id=new_unique_id
            )


def _reconcile_registry_entries(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: LabTetherCoordinator,
) -> None:
    """Remove stale LabTether entities and devices after a complete inventory poll."""
    entry_id = entry.entry_id
    expected_unique_ids: set[str] = set()
    current_device_keys: set[str] = set()

    if entry_pref(entry, CONF_IMPORT_BINARY_SENSORS, DEFAULT_IMPORT_BINARY_SENSORS):
        expected_unique_ids.add(f"{DOMAIN}_{entry_id}_hub_status")
    expected_unique_ids.update(
        {
            f"{DOMAIN}_{entry_id}_hub_total_assets",
            f"{DOMAIN}_{entry_id}_hub_active_alerts",
        }
    )

    for asset in coordinator.data.assets:
        asset_id = asset["id"]
        current_device_keys.add(asset_registry_key(entry_id, asset_id))
        if entry_pref(entry, CONF_IMPORT_BINARY_SENSORS, DEFAULT_IMPORT_BINARY_SENSORS):
            expected_unique_ids.add(f"{DOMAIN}_{entry_id}_{asset_id}_status")
        if entry_pref(entry, CONF_IMPORT_SENSORS, DEFAULT_IMPORT_SENSORS):
            # Sensors for metrics the Hub never sends for this kind (all three
            # on a Docker host, disk on a Docker container) are removed here.
            expected_unique_ids.update(
                f"{DOMAIN}_{entry_id}_{asset_id}_{metric_key}"
                for metric_key in usage_metrics(asset.get("type"))
            )
        if (
            entry_pref(entry, CONF_IMPORT_SWITCHES, DEFAULT_IMPORT_SWITCHES)
            and asset_is_switchable(asset, getattr(coordinator.api, "api_version", None))
        ):
            expected_unique_ids.add(f"{DOMAIN}_{entry_id}_{asset_id}_power")

    if _run_action_enabled(entry):
        for action in getattr(coordinator.data, "saved_actions", ()):
            action_id = action.get("id")
            if isinstance(action_id, str) and action_id:
                expected_unique_ids.add(f"{DOMAIN}_{entry_id}_action_{action_id}")

    entity_registry = er.async_get(hass)
    for entity_entry in list(
        er.async_entries_for_config_entry(entity_registry, entry_id)
    ):
        if (
            entity_entry.platform == DOMAIN
            and entity_entry.unique_id not in expected_unique_ids
        ):
            entity_registry.async_remove(entity_entry.entity_id)

    asset_key_prefix = f"{entry_id}:asset:"
    device_registry = dr.async_get(hass)
    for device_entry in list(
        dr.async_entries_for_config_entry(device_registry, entry_id)
    ):
        labtether_asset_keys = {
            identifier
            for identifier_domain, identifier in device_entry.identifiers
            if identifier_domain == DOMAIN and identifier.startswith(asset_key_prefix)
        }
        if labtether_asset_keys and labtether_asset_keys.isdisjoint(current_device_keys):
            device_registry.async_remove_device(device_entry.id)


def _registry_inventory(entry: ConfigEntry, coordinator: LabTetherCoordinator) -> tuple:
    """Only membership, entity kinds and import settings affect stale records."""
    return (
        getattr(coordinator.api, "api_version", None),
        frozenset(
            (asset["id"], asset.get("type"), asset.get("source", ""))
            for asset in coordinator.data.assets
        ),
        frozenset(
            action["id"]
            for action in getattr(coordinator.data, "saved_actions", ())
            if isinstance(action.get("id"), str) and action["id"]
        ),
        bool(entry_pref(entry, CONF_IMPORT_BINARY_SENSORS, DEFAULT_IMPORT_BINARY_SENSORS)),
        bool(entry_pref(entry, CONF_IMPORT_SENSORS, DEFAULT_IMPORT_SENSORS)),
        bool(entry_pref(entry, CONF_IMPORT_SWITCHES, DEFAULT_IMPORT_SWITCHES)),
        _run_action_enabled(entry),
    )


def _register_run_action_service(hass: HomeAssistant) -> None:
    _services_register_run_action(
        hass,
        register_admin_service=async_register_admin_service,
        device_registry_getter=lambda h: dr.async_get(h),
    )


def _sync_run_action_service(hass: HomeAssistant) -> None:
    _services_sync(
        hass,
        register_admin_service=async_register_admin_service,
        device_registry_getter=lambda h: dr.async_get(h),
    )


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry after options change."""
    await hass.config_entries.async_reload(entry.entry_id)


def _needs_update_listener() -> bool:
    """Return whether this Home Assistant lacks OptionsFlowWithReload (2025.8).

    Newer versions reload after options, reauth and reconfigure on their own; an
    update listener on top makes them reload twice and log a warning.
    """
    return not hasattr(ha_config_entries, "OptionsFlowWithReload")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up LabTether from a config entry."""
    ca_certificate = entry.data.get(CONF_CA_CERTIFICATE, "")
    try:
        ssl_context = await async_load_hub_ca_context(hass, ca_certificate)
    except HubCACertificateError as err:
        ir.async_create_issue(
            hass,
            DOMAIN,
            ca_issue_id(entry.entry_id),
            data={"entry_id": entry.entry_id},
            is_fixable=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key="ca_certificate_unreadable",
            translation_placeholders={"path": ca_certificate, "name": entry.title},
        )
        raise ConfigEntryNotReady(
            f"Can't read the CA certificate at {ca_certificate}"
        ) from err
    ir.async_delete_issue(hass, DOMAIN, ca_issue_id(entry.entry_id))
    client = _build_client(hass, entry, ssl_context)
    # The device page's Visit link opens the console. The API origin shows only
    # JSON, so a Hub that names no console gets no link.
    configuration_url = await client.async_get_console_url()
    hub_device = _ensure_hub_device(hass, entry, configuration_url)
    coordinator = LabTetherCoordinator(
        hass,
        client,
        entry.entry_id,
        scan_interval_seconds=scan_interval_or_default(entry_pref(entry, CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
        include_saved_actions=_run_action_enabled(entry),
    )
    coordinator.hub_device_id = getattr(hub_device, "id", None)
    coordinator.configuration_url = configuration_url
    coordinator.hub_name = hub_device_name(entry)
    await coordinator.async_config_entry_first_refresh()
    _migrate_entity_unique_ids(hass, entry, coordinator)
    _reconcile_registry_entries(hass, entry, coordinator)
    registry_inventory = _registry_inventory(entry, coordinator)

    event_stream = LabTetherEventStream(hass, entry, client, coordinator)

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = {
        "coordinator": coordinator,
        "client": client,
        "entry": entry,
        "event_stream": event_stream,
    }
    if _needs_update_listener():
        entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    event_stream.start()

    @callback
    def _async_reconcile_after_refresh() -> None:
        nonlocal registry_inventory
        if not coordinator.last_update_success:
            return
        current_inventory = _registry_inventory(entry, coordinator)
        if current_inventory == registry_inventory:
            return
        _reconcile_registry_entries(hass, entry, coordinator)
        registry_inventory = current_inventory

    entry.async_on_unload(coordinator.async_add_listener(_async_reconcile_after_refresh))
    _sync_run_action_service(hass)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a LabTether config entry."""
    loaded = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    event_stream = loaded.get("event_stream") if isinstance(loaded, dict) else None
    if event_stream is not None:
        await event_stream.async_stop()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        _sync_run_action_service(hass)
    elif event_stream is not None:
        event_stream.start()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the repair of a hub that is no longer set up."""
    ir.async_delete_issue(hass, DOMAIN, ca_issue_id(entry.entry_id))


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow manual removal of stale asset devices from the registry."""
    if (DOMAIN, hub_registry_key(entry.entry_id)) in device_entry.identifiers:
        return False

    current_assets = hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get("coordinator")
    current_asset_ids = set()
    if current_assets is not None:
        current_asset_ids = {
            asset_registry_key(entry.entry_id, asset["id"])
            for asset in current_assets.data.assets
            if "id" in asset
        }

    return not any(
        identifier_domain == DOMAIN and identifier_id in current_asset_ids
        for identifier_domain, identifier_id in device_entry.identifiers
    )
