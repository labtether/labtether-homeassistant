"""Runtime behavior tests for the LabTether integration bootstrap."""

from unittest.mock import AsyncMock, MagicMock, call

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "custom_components"))

import pytest

import labtether as integration
from labtether.coordinator import LabTetherData
from labtether.const import (
    CONF_ENABLE_RUN_ACTION_SERVICE,
    CONF_IMPORT_BINARY_SENSORS,
    CONF_IMPORT_SENSORS,
    CONF_IMPORT_SWITCHES,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    asset_registry_key,
    hub_registry_key,
)


def _client(console_url="http://lab.local:3000"):
    client = MagicMock(host="https://lab.local:8443")
    client.async_get_console_url = AsyncMock(return_value=console_url)
    return client


def _run_action_entry(enabled=True):
    entry = MagicMock()
    entry.options = {CONF_ENABLE_RUN_ACTION_SERVICE: enabled}
    entry.data = {}
    return entry


def test_select_service_target_returns_matching_entry():
    """Service routing should choose the entry that actually owns the asset."""
    coordinator_a = MagicMock()
    coordinator_a.data = LabTetherData(
        assets=[{"id": "a1", "name": "A1", "type": "vm", "source": "proxmox", "status": "online", "metadata": {}}],
        metrics={},
        firing_alerts_count=0,
    )
    coordinator_b = MagicMock()
    coordinator_b.data = LabTetherData(
        assets=[{"id": "b1", "name": "B1", "type": "vm", "source": "proxmox", "status": "online", "metadata": {}}],
        metrics={},
        firing_alerts_count=0,
    )
    hass = MagicMock()
    hass.data = {
        "labtether": {
            "entry-a": {"coordinator": coordinator_a},
            "entry-b": {"coordinator": coordinator_b},
        }
    }

    selected = integration._select_service_target(hass, "b1")

    assert selected["coordinator"] is coordinator_b


def test_select_service_target_rejects_ambiguous_asset_without_entry_id():
    """Duplicate cross-hub asset IDs must not route to iteration order."""
    coordinator_a = MagicMock()
    coordinator_a.data = LabTetherData(
        assets=[{"id": "shared", "name": "A", "type": "vm", "source": "proxmox", "status": "online", "metadata": {}}],
        metrics={},
        firing_alerts_count=0,
    )
    coordinator_b = MagicMock()
    coordinator_b.data = LabTetherData(
        assets=[{"id": "shared", "name": "B", "type": "vm", "source": "proxmox", "status": "online", "metadata": {}}],
        metrics={},
        firing_alerts_count=0,
    )
    hass = MagicMock()
    hass.data = {
        "labtether": {
            "entry-a": {"coordinator": coordinator_a},
            "entry-b": {"coordinator": coordinator_b},
        }
    }

    with pytest.raises(integration.vol.Invalid, match="set entry_id"):
        integration._select_service_target(hass, "shared")

    selected = integration._select_service_target(hass, "shared", "entry-b")
    assert selected["coordinator"] is coordinator_b


@pytest.mark.asyncio
@pytest.mark.parametrize("asset_type,action", [("vm", "vm.start"), ("container", "ct.start"), ("container", "ct.stop")])
async def test_run_action_service_is_admin_only_and_bounded_to_power_actions(monkeypatch, asset_type, action):
    coordinator = MagicMock()
    coordinator.data = LabTetherData(
        assets=[{"id": "vm-1", "name": "VM", "type": asset_type, "source": "proxmox", "status": "online", "metadata": {}}],
        metrics={},
        firing_alerts_count=0,
    )
    client = MagicMock()
    client.async_run_action = AsyncMock()
    hass = MagicMock()
    hass.services.has_service.return_value = False
    hass.data = {
        "labtether": {
            "entry": {
                "coordinator": coordinator,
                "client": client,
                "entry": _run_action_entry(),
            }
        }
    }
    register_admin_service = MagicMock()
    monkeypatch.setattr(integration, "async_register_admin_service", register_admin_service)

    integration._register_run_action_service(hass)

    register_admin_service.assert_called_once()
    handler = register_admin_service.call_args.args[3]
    allowed_call = MagicMock()
    allowed_call.data = {
        "asset_id": "vm-1",
        "action": action,
        "connector_id": "proxmox",
    }
    await handler(allowed_call)
    client.async_run_action.assert_awaited_once_with(
        asset_id="vm-1",
        action_type="connector_action",
        connector_id="proxmox",
        action_id=action,
        params=None,
    )

    arbitrary_call = MagicMock()
    arbitrary_call.data = {
        "asset_id": "vm-1",
        "action": "snapshot.delete",
        "connector_id": "proxmox",
        "params": {"force": True},
    }
    with pytest.raises(integration.vol.Invalid, match="can.t run snapshot.delete on VM"):
        await handler(arbitrary_call)


@pytest.mark.asyncio
async def test_run_action_service_takes_the_device_picked_in_the_editor(monkeypatch):
    """Two hubs can have the same device ID; a picked device names its hub."""
    entries = {}
    for entry_id in ("entry-a", "entry-b"):
        coordinator = MagicMock()
        coordinator.data = LabTetherData(
            assets=[{"id": "vm:100", "name": "web01", "type": "vm", "source": "proxmox"}]
        )
        client = MagicMock()
        client.async_run_action = AsyncMock()
        entries[entry_id] = {"coordinator": coordinator, "client": client, "entry": _run_action_entry()}
    hass = MagicMock()
    hass.services.has_service.return_value = False
    hass.data = {"labtether": entries}
    register = MagicMock()
    monkeypatch.setattr(integration, "async_register_admin_service", register)
    integration._register_run_action_service(hass)
    handler = register.call_args.args[3]
    devices = {
        "device-b": MagicMock(
            identifiers={("other", "x", "y"), ("labtether", asset_registry_key("entry-b", "vm:100"))}
        ),
        "device-hub": MagicMock(identifiers={("labtether", hub_registry_key("entry-b"))}),
    }
    monkeypatch.setattr(integration.dr, "async_get", lambda hass: MagicMock(async_get=devices.get))

    await handler(MagicMock(data={"device_id": "device-b", "action": "vm.start"}))
    entries["entry-a"]["client"].async_run_action.assert_not_awaited()
    assert entries["entry-b"]["client"].async_run_action.call_args.kwargs["asset_id"] == "vm:100"
    for device_id in ("device-hub", "removed"):
        with pytest.raises(integration.vol.Invalid, match="Pick a VM or container"):
            await handler(MagicMock(data={"device_id": device_id, "action": "vm.start"}))


@pytest.mark.asyncio
async def test_run_action_service_requires_entry_for_duplicate_asset_ids(monkeypatch):
    """Ambiguous multi-hub actions fail closed and explicit routing is exact."""
    clients = []
    entries = {}
    for entry_id in ("entry-a", "entry-b"):
        coordinator = MagicMock()
        coordinator.data = LabTetherData(
            assets=[{"id": "shared", "name": entry_id, "type": "vm", "source": "proxmox", "status": "online", "metadata": {}}],
            metrics={},
            firing_alerts_count=0,
        )
        client = MagicMock()
        client.async_run_action = AsyncMock()
        clients.append(client)
        entries[entry_id] = {
            "coordinator": coordinator,
            "client": client,
            "entry": _run_action_entry(),
        }

    hass = MagicMock()
    hass.services.has_service.return_value = False
    hass.data = {"labtether": entries}
    register_admin_service = MagicMock()
    monkeypatch.setattr(integration, "async_register_admin_service", register_admin_service)
    integration._register_run_action_service(hass)
    handler = register_admin_service.call_args.args[3]

    ambiguous_call = MagicMock()
    ambiguous_call.data = {"asset_id": "shared", "action": "vm.start"}
    with pytest.raises(integration.vol.Invalid, match="set entry_id"):
        await handler(ambiguous_call)
    clients[0].async_run_action.assert_not_awaited()
    clients[1].async_run_action.assert_not_awaited()

    explicit_call = MagicMock()
    explicit_call.data = {
        "asset_id": "shared",
        "action": "vm.start",
        "entry_id": "entry-b",
    }
    await handler(explicit_call)
    clients[0].async_run_action.assert_not_awaited()
    clients[1].async_run_action.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_action_service_does_not_expose_disabled_entry(monkeypatch):
    """One enabled hub must not make disabled hubs mutable through the global service."""
    enabled_coordinator = MagicMock()
    enabled_coordinator.data = LabTetherData(assets=[], metrics={}, firing_alerts_count=0)
    disabled_coordinator = MagicMock()
    disabled_coordinator.data = LabTetherData(
        assets=[{"id": "vm-disabled", "name": "VM", "type": "vm", "source": "proxmox", "status": "online", "metadata": {}}],
        metrics={},
        firing_alerts_count=0,
    )
    disabled_client = MagicMock()
    disabled_client.async_run_action = AsyncMock()
    hass = MagicMock()
    hass.services.has_service.return_value = False
    hass.data = {
        "labtether": {
            "entry-enabled": {
                "coordinator": enabled_coordinator,
                "client": MagicMock(),
                "entry": _run_action_entry(True),
            },
            "entry-disabled": {
                "coordinator": disabled_coordinator,
                "client": disabled_client,
                "entry": MagicMock(options={}, data={}),
            },
        }
    }
    register_admin_service = MagicMock()
    monkeypatch.setattr(integration, "async_register_admin_service", register_admin_service)
    integration._register_run_action_service(hass)
    handler = register_admin_service.call_args.args[3]

    call = MagicMock()
    call.data = {
        "asset_id": "vm-disabled",
        "action": "vm.start",
        "entry_id": "entry-disabled",
    }
    with pytest.raises(integration.vol.Invalid, match="No hub with actions turned on"):
        await handler(call)
    disabled_client.async_run_action.assert_not_awaited()


def test_legacy_unique_id_migrations_namespace_old_ids():
    """Older global unique ids should migrate to per-entry namespaced ones."""
    coordinator = MagicMock()
    coordinator.entry_id = "entry-1"
    coordinator.data = LabTetherData(
        assets=[{"id": "vm-100", "name": "VM 100", "type": "vm", "source": "proxmox", "status": "online", "metadata": {}}],
        metrics={},
        firing_alerts_count=0,
    )

    migrations = integration._legacy_unique_id_migrations(coordinator)

    assert migrations[("binary_sensor", "labtether_hub_status")] == "labtether_entry-1_hub_status"
    assert migrations[("sensor", "labtether_vm-100_cpu_used_percent")] == "labtether_entry-1_vm-100_cpu_used_percent"
    assert migrations[("switch", "labtether_vm-100_power")] == "labtether_entry-1_vm-100_power"


def test_migrate_entity_unique_ids_updates_entity_registry():
    """Setup migration should rewrite older entity unique ids before platform setup."""
    hass = MagicMock()
    entry = MagicMock()
    entry.entry_id = "entry-1"

    coordinator = MagicMock()
    coordinator.entry_id = "entry-1"
    coordinator.data = LabTetherData(
        assets=[{"id": "vm-100", "name": "VM 100", "type": "vm", "source": "proxmox", "status": "online", "metadata": {}}],
        metrics={},
        firing_alerts_count=0,
    )

    entity_registry = MagicMock()
    old_entry = MagicMock()
    old_entry.platform = "labtether"
    old_entry.unique_id = "labtether_vm-100_status"
    old_entry.entity_id = "binary_sensor.vm_100_status"
    integration.er.async_get = MagicMock(return_value=entity_registry)
    integration.er.async_entries_for_config_entry = MagicMock(return_value=[old_entry])

    integration._migrate_entity_unique_ids(hass, entry, coordinator)

    entity_registry.async_update_entity.assert_called_once_with(
        "binary_sensor.vm_100_status",
        new_unique_id="labtether_entry-1_vm-100_status",
    )


def test_reconcile_registry_entries_removes_stale_and_disabled_records():
    """A complete inventory should bound stale entity and device registry state."""
    hass = MagicMock()
    entry = MagicMock()
    entry.entry_id = "entry-1"
    entry.data = {}
    entry.options = {
        CONF_IMPORT_BINARY_SENSORS: True,
        CONF_IMPORT_SENSORS: False,
        CONF_IMPORT_SWITCHES: True,
    }
    coordinator = MagicMock()
    coordinator.data = LabTetherData(
        assets=[
            {
                "id": "vm-1",
                "name": "VM 1",
                "type": "vm",
                "source": "proxmox",
                "status": "online",
                "metadata": {},
            }
        ],
        metrics={},
        firing_alerts_count=0,
    )

    entity_registry = MagicMock()
    entries = []
    for entity_id, platform, unique_id in (
        ("sensor.stale_cpu", "labtether", "labtether_entry-1_stale_cpu_used_percent"),
        ("sensor.hub_total_assets", "labtether", "labtether_entry-1_hub_total_assets"),
        ("binary_sensor.vm_status", "labtether", "labtether_entry-1_vm-1_status"),
        ("switch.vm_power", "labtether", "labtether_entry-1_vm-1_power"),
        ("sensor.foreign", "other_integration", "foreign_unique_id"),
    ):
        entity_entry = MagicMock()
        entity_entry.entity_id = entity_id
        entity_entry.platform = platform
        entity_entry.unique_id = unique_id
        entries.append(entity_entry)

    integration.er.async_get = MagicMock(return_value=entity_registry)
    integration.er.async_entries_for_config_entry = MagicMock(return_value=entries)
    device_registry = MagicMock()
    current_device = MagicMock(
        id="current-device",
        identifiers={("labtether", asset_registry_key("entry-1", "vm-1"))},
    )
    stale_device = MagicMock(
        id="stale-device",
        identifiers={("labtether", asset_registry_key("entry-1", "stale"))},
    )
    hub_device = MagicMock(
        id="hub-device",
        identifiers={("labtether", hub_registry_key("entry-1"))},
    )
    integration.dr.async_get = MagicMock(return_value=device_registry)
    integration.dr.async_entries_for_config_entry = MagicMock(
        return_value=[current_device, stale_device, hub_device]
    )

    integration._reconcile_registry_entries(hass, entry, coordinator)

    # The hub's device count stays: the sensors option covers usage sensors only.
    assert entity_registry.async_remove.call_args_list == [
        call("sensor.stale_cpu"),
    ]
    device_registry.async_remove_device.assert_called_once_with("stale-device")


@pytest.mark.asyncio
async def test_remove_config_entry_device_blocks_hub_device_removal():
    """The synthetic hub device should not be removable."""
    hass = MagicMock()
    entry = MagicMock()
    entry.entry_id = "entry-1"
    device_entry = MagicMock()
    device_entry.identifiers = {("labtether", hub_registry_key("entry-1"))}

    assert await integration.async_remove_config_entry_device(hass, entry, device_entry) is False


@pytest.mark.asyncio
async def test_remove_config_entry_device_allows_stale_asset_removal():
    """Assets not present in current coordinator data should be removable."""
    hass = MagicMock()
    entry = MagicMock()
    entry.entry_id = "entry-1"
    coordinator = MagicMock()
    coordinator.data = LabTetherData(
        assets=[{"id": "a1", "name": "A1", "type": "vm", "source": "proxmox", "status": "online", "metadata": {}}],
        metrics={},
        firing_alerts_count=0,
    )
    hass.data = {"labtether": {"entry-1": {"coordinator": coordinator}}}

    stale_device = MagicMock()
    stale_device.identifiers = {("labtether", asset_registry_key("entry-1", "missing"))}

    assert await integration.async_remove_config_entry_device(hass, entry, stale_device) is True


@pytest.mark.asyncio
async def test_setup_entry_ensures_hub_device_exists():
    """Setup should create the hub device even when hub entities are disabled."""
    hass = MagicMock()
    hass.data = {}
    hass.services.has_service.return_value = False
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    device_registry = MagicMock()

    entry = MagicMock()
    entry.entry_id = "entry-1"
    entry.data = {"host": "https://lab.local:8443", "api_key": "token"}
    entry.options = {}
    entry.async_on_unload = MagicMock()
    entry.add_update_listener = MagicMock(return_value=lambda: None)

    coordinator = MagicMock()
    coordinator.async_config_entry_first_refresh = AsyncMock()

    integration.dr.async_get = MagicMock(return_value=device_registry)
    integration._build_client = MagicMock(return_value=_client())
    integration.LabTetherCoordinator = MagicMock(return_value=coordinator)

    result = await integration.async_setup_entry(hass, entry)

    assert result is True
    device_registry.async_get_or_create.assert_called_once()
    # Visit on the hub device opens the console, not the JSON-only API origin.
    assert device_registry.async_get_or_create.call_args.kwargs["configuration_url"] == "http://lab.local:3000"
    assert integration.LabTetherCoordinator.call_args.kwargs["scan_interval_seconds"] == DEFAULT_SCAN_INTERVAL
    coordinator.async_add_listener.assert_called_once()


@pytest.mark.asyncio
async def test_setup_entry_defaults_malformed_stored_scan_interval():
    """Corrupt stored polling intervals should not crash integration setup."""
    hass = MagicMock()
    hass.data = {}
    hass.services.has_service.return_value = False
    hass.config_entries.async_forward_entry_setups = AsyncMock()

    entry = MagicMock()
    entry.entry_id = "entry-1"
    entry.data = {"host": "https://lab.local:8443", "api_key": "token"}
    entry.options = {CONF_SCAN_INTERVAL: "30abc"}
    entry.async_on_unload = MagicMock()
    entry.add_update_listener = MagicMock(return_value=lambda: None)

    coordinator = MagicMock()
    coordinator.async_config_entry_first_refresh = AsyncMock()

    integration.dr.async_get = MagicMock(return_value=MagicMock())
    integration._build_client = MagicMock(return_value=_client())
    integration.LabTetherCoordinator = MagicMock(return_value=coordinator)

    result = await integration.async_setup_entry(hass, entry)

    assert result is True
    assert integration.LabTetherCoordinator.call_args.kwargs["scan_interval_seconds"] == DEFAULT_SCAN_INTERVAL


@pytest.mark.asyncio
async def test_setup_entry_update_listener_matches_options_flow_reload(monkeypatch):
    """Home Assistant refuses to save options from a reloading options flow when
    the entry also has an update listener, and reloads twice after reauth or
    reconfigure. Only versions without OptionsFlowWithReload get the listener."""
    from homeassistant import config_entries as ha_config_entries
    from labtether.config_flow import LabTetherOptionsFlow

    def make_entry():
        entry = MagicMock()
        entry.entry_id = "entry-1"
        entry.data = {"host": "https://lab.local:8443", "api_key": "token"}
        entry.options = {}
        entry.add_update_listener = MagicMock(return_value=lambda: None)
        return entry

    hass = MagicMock()
    hass.data = {}
    hass.services.has_service.return_value = False
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    coordinator = MagicMock()
    coordinator.async_config_entry_first_refresh = AsyncMock()
    integration.dr.async_get = MagicMock(return_value=MagicMock())
    integration._build_client = MagicMock(return_value=_client())
    integration.LabTetherCoordinator = MagicMock(return_value=coordinator)

    assert issubclass(LabTetherOptionsFlow, ha_config_entries.OptionsFlowWithReload)
    entry = make_entry()
    assert await integration.async_setup_entry(hass, entry) is True
    entry.add_update_listener.assert_not_called()

    monkeypatch.delattr(ha_config_entries, "OptionsFlowWithReload")
    hass.data = {}
    entry = make_entry()
    assert await integration.async_setup_entry(hass, entry) is True
    entry.add_update_listener.assert_called_once()


def test_existing_never_filled_usage_sensors_are_removed_at_setup():
    """Before 2.0 a Docker host got CPU, memory and disk sensors and a Docker
    container a disk sensor; the Hub sends none of those, so they stayed
    unknown. Existing installs lose exactly those sensors."""
    hass = MagicMock()
    entry = MagicMock(entry_id="entry-1", data={}, options={})
    coordinator = MagicMock()
    coordinator.data = LabTetherData(assets=[
        {"id": "docker-host-h1", "type": "container-host", "source": "docker", "status": "online"},
        {"id": "docker-ct-h1-abc", "type": "docker-container", "source": "docker", "status": "online"},
        # A v3 Hub that has no value right now must not cost the device its sensors.
        {"id": "h1", "type": "host", "source": "agent", "status": "online", "measured_usage": {}},
    ])
    entries = []
    for unique_id in (
        "labtether_entry-1_docker-host-h1_cpu_used_percent",
        "labtether_entry-1_docker-host-h1_memory_used_percent",
        "labtether_entry-1_docker-host-h1_disk_used_percent",
        "labtether_entry-1_docker-ct-h1-abc_cpu_used_percent",
        "labtether_entry-1_docker-ct-h1-abc_memory_used_percent",
        "labtether_entry-1_docker-ct-h1-abc_disk_used_percent",
        "labtether_entry-1_h1_disk_used_percent",
    ):
        entries.append(MagicMock(entity_id=f"sensor.{unique_id}", platform="labtether", unique_id=unique_id))
    entity_registry = MagicMock()
    integration.er.async_get = MagicMock(return_value=entity_registry)
    integration.er.async_entries_for_config_entry = MagicMock(return_value=entries)
    integration.dr.async_get = MagicMock(return_value=MagicMock())
    integration.dr.async_entries_for_config_entry = MagicMock(return_value=[])

    integration._reconcile_registry_entries(hass, entry, coordinator)

    assert [c.args[0] for c in entity_registry.async_remove.call_args_list] == [
        "sensor.labtether_entry-1_docker-host-h1_cpu_used_percent",
        "sensor.labtether_entry-1_docker-host-h1_memory_used_percent",
        "sensor.labtether_entry-1_docker-host-h1_disk_used_percent",
        "sensor.labtether_entry-1_docker-ct-h1-abc_disk_used_percent",
    ]


@pytest.mark.asyncio
async def test_hub_device_takes_the_name_typed_at_setup():
    """Two hubs were both "LabTether Hub"; the Name field only set the title."""
    hass = MagicMock()
    hass.data = {}
    hass.services.has_service.return_value = False
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    device_registry = MagicMock()
    integration.dr.async_get = MagicMock(return_value=device_registry)
    integration._build_client = MagicMock(return_value=_client())
    for name, expected in (("Garage lab ", "Garage lab"), ("", "LabTether Hub")):
        coordinator = MagicMock()
        coordinator.async_config_entry_first_refresh = AsyncMock()
        integration.LabTetherCoordinator = MagicMock(return_value=coordinator)
        entry = MagicMock(entry_id="entry-1", options={})
        entry.data = {"host": "https://lab.local:8443", "api_key": "token", "name": name}
        await integration.async_setup_entry(hass, entry)
        assert device_registry.async_get_or_create.call_args.kwargs["name"] == expected
        assert coordinator.hub_name == expected
