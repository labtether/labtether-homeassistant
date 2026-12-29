"""Shared fixtures for LabTether HA integration tests.

Mocks the homeassistant package so tests can run without HA installed.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock


# Mock homeassistant and all its submodules before any imports
_HA_MODULES = [
    "homeassistant",
    "homeassistant.auth",
    "homeassistant.auth.permissions",
    "homeassistant.auth.permissions.const",
    "homeassistant.config_entries",
    "homeassistant.core",
    "homeassistant.const",
    "homeassistant.data_entry_flow",
    "homeassistant.exceptions",
    "homeassistant.helpers",
    "homeassistant.helpers.aiohttp_client",
    "homeassistant.helpers.config_validation",
    "homeassistant.helpers.device_registry",
    "homeassistant.helpers.entity_registry",
    "homeassistant.helpers.entity_platform",
    "homeassistant.helpers.issue_registry",
    "homeassistant.helpers.selector",
    "homeassistant.helpers.service",
    "homeassistant.helpers.update_coordinator",
    "homeassistant.components",
    "homeassistant.components.binary_sensor",
    "homeassistant.components.button",
    "homeassistant.components.repairs",
    "homeassistant.components.sensor",
    "homeassistant.components.switch",
    "homeassistant.loader",
]

for mod_name in _HA_MODULES:
    if mod_name not in sys.modules:
        sys.modules[mod_name] = MagicMock()

# Wire parent-child module relationships so `from homeassistant import X` works
# (MagicMock.__getattr__ would otherwise return a new mock instead of sys.modules child)
_ha = sys.modules["homeassistant"]
_ha.auth = sys.modules["homeassistant.auth"]
_ha.auth.permissions = sys.modules["homeassistant.auth.permissions"]
_ha.auth.permissions.const = sys.modules["homeassistant.auth.permissions.const"]
_ha.config_entries = sys.modules["homeassistant.config_entries"]
_ha.core = sys.modules["homeassistant.core"]
_ha.const = sys.modules["homeassistant.const"]
_ha.exceptions = sys.modules["homeassistant.exceptions"]
_ha.helpers = sys.modules["homeassistant.helpers"]
_ha.components = sys.modules["homeassistant.components"]
_ha_helpers = sys.modules["homeassistant.helpers"]
_ha_helpers.aiohttp_client = sys.modules["homeassistant.helpers.aiohttp_client"]
_ha_helpers.config_validation = sys.modules["homeassistant.helpers.config_validation"]
_ha_helpers.device_registry = sys.modules["homeassistant.helpers.device_registry"]
_ha_helpers.entity_registry = sys.modules["homeassistant.helpers.entity_registry"]
_ha_helpers.entity_platform = sys.modules["homeassistant.helpers.entity_platform"]
_ha_helpers.issue_registry = sys.modules["homeassistant.helpers.issue_registry"]
_ha_helpers.service = sys.modules["homeassistant.helpers.service"]
_ha_helpers.update_coordinator = sys.modules["homeassistant.helpers.update_coordinator"]
_ha_components = sys.modules["homeassistant.components"]
_ha_components.binary_sensor = sys.modules["homeassistant.components.binary_sensor"]
_ha_components.button = sys.modules["homeassistant.components.button"]
_ha_components.sensor = sys.modules["homeassistant.components.sensor"]
_ha_components.switch = sys.modules["homeassistant.components.switch"]

# Set specific values that our code actually uses
ha_const = sys.modules["homeassistant.const"]
ha_const.PERCENTAGE = "%"
sys.modules["homeassistant.auth.permissions.const"].POLICY_CONTROL = "control"

# Make ConfigFlow usable as a base class
ha_config_entries = sys.modules["homeassistant.config_entries"]


class _ConfigFlow:
    def __init__(self):
        self.hass = MagicMock()
        self.context = {}

    def __init_subclass__(cls, **kw):
        super().__init_subclass__()

    async def async_set_unique_id(self, *a, **kw):
        return None

    def _abort_if_unique_id_configured(self, *a, **kw):
        return None

    def async_create_entry(self, **kw):
        return {"type": "create_entry", **kw}

    def async_show_form(self, **kw):
        return {"type": "form", **kw}

    def async_abort(self, **kw):
        return {"type": "abort", **kw}

    def _async_current_entries(self):
        config_entries = getattr(self.hass, "config_entries", None)
        if config_entries is None or not hasattr(config_entries, "async_entries"):
            return []
        return config_entries.async_entries()

    def _get_reauth_entry(self):
        entry_id = self.context.get("entry_id")
        if entry_id is None:
            raise KeyError("entry_id")
        return self.hass.config_entries.async_get_entry(entry_id)

    def _get_reconfigure_entry(self):
        entry_id = self.context.get("entry_id")
        if entry_id is None:
            raise KeyError("entry_id")
        return self.hass.config_entries.async_get_entry(entry_id)

    def async_update_reload_and_abort(self, entry, **kw):
        data = kw.pop("data", None)
        data_updates = kw.pop("data_updates", None)
        options = kw.pop("options", None)
        title = kw.pop("title", None)
        if data_updates is not None:
            data = {**dict(entry.data), **dict(data_updates)}
        update_kwargs = {}
        if data is not None:
            update_kwargs["data"] = data
        if options is not None:
            update_kwargs["options"] = options
        if title is not None:
            update_kwargs["title"] = title
        if update_kwargs:
            self.hass.config_entries.async_update_entry(entry, **update_kwargs)
        if hasattr(self.hass.config_entries, "async_schedule_reload"):
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return {"type": "abort", "reason": kw.get("reason", "updated")}


ha_config_entries.ConfigFlow = _ConfigFlow
ha_config_entries.OptionsFlow = _ConfigFlow
# Home Assistant 2025.8+ options flows reload the entry themselves.
ha_config_entries.OptionsFlowWithReload = _ConfigFlow
ha_config_entries.ConfigEntry = MagicMock

# Make CoordinatorEntity usable as a base class (must support Generic[] subscript)
ha_coordinator = sys.modules["homeassistant.helpers.update_coordinator"]


class _CoordinatorEntity:
    # Entity attributes HA sets when it adds an entity or calls a service on it.
    hass = None
    entity_id = None
    _context = None

    def __init__(self, coordinator, **kw):
        self.coordinator = coordinator

    def async_set_context(self, context):
        self._context = context

    def async_write_ha_state(self):
        pass

    def _handle_coordinator_update(self):
        self.async_write_ha_state()

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)

    def __class_getitem__(cls, item):
        return cls


class _DataUpdateCoordinator:
    def __init__(self, *a, **kw):
        pass

    def __class_getitem__(cls, item):
        return cls


ha_coordinator.CoordinatorEntity = _CoordinatorEntity
ha_coordinator.DataUpdateCoordinator = _DataUpdateCoordinator
ha_coordinator.UpdateFailed = Exception

# Make entity base classes usable
ha_binary_sensor = sys.modules["homeassistant.components.binary_sensor"]
ha_binary_sensor.BinarySensorEntity = type("BinarySensorEntity", (), {})
ha_binary_sensor.BinarySensorDeviceClass = MagicMock()

ha_button = sys.modules["homeassistant.components.button"]
ha_button.ButtonEntity = type("ButtonEntity", (), {})

ha_sensor = sys.modules["homeassistant.components.sensor"]
ha_sensor.SensorEntity = type("SensorEntity", (), {})
ha_sensor.SensorDeviceClass = MagicMock()
ha_sensor.SensorStateClass = MagicMock()

ha_switch = sys.modules["homeassistant.components.switch"]
ha_switch.SwitchEntity = type("SwitchEntity", (), {})
ha_switch.SwitchDeviceClass = MagicMock()

ha_device_registry = sys.modules["homeassistant.helpers.device_registry"]
ha_device_registry.DeviceInfo = dict  # DeviceInfo is basically a TypedDict
ha_device_registry.DeviceEntry = type("DeviceEntry", (), {})
ha_device_registry.async_get = lambda hass: MagicMock()

ha_entity_registry = sys.modules["homeassistant.helpers.entity_registry"]
ha_entity_registry.async_get = lambda hass: MagicMock()
ha_entity_registry.async_entries_for_config_entry = lambda registry, entry_id: []

ha_exceptions = sys.modules["homeassistant.exceptions"]
ha_exceptions.ConfigEntryAuthFailed = type("ConfigEntryAuthFailed", (Exception,), {})
ha_exceptions.HomeAssistantError = type("HomeAssistantError", (Exception,), {})


class _Unauthorized(ha_exceptions.HomeAssistantError):
    def __init__(self, context=None, user_id=None, entity_id=None, config_entry_id=None,
                 perm_category=None, permission=None):
        super().__init__("Unauthorized")
        self.context = context
        self.permission = permission


ha_exceptions.Unauthorized = _Unauthorized

ha_cv = sys.modules["homeassistant.helpers.config_validation"]
ha_cv.string = str

ha_aiohttp_client = sys.modules["homeassistant.helpers.aiohttp_client"]
ha_aiohttp_client.async_get_clientsession = lambda hass: MagicMock()



class _Section:
    """A group of form fields; Home Assistant sends its values nested."""

    def __init__(self, schema, options=None):
        self.schema = schema
        self.options = options or {}

    def __call__(self, value):
        return self.schema(value)


sys.modules["homeassistant.data_entry_flow"].section = _Section


class _TextSelector:
    def __init__(self, config=None):
        self.config = config or {}

    def __call__(self, value):
        return str(value)


ha_selector = sys.modules["homeassistant.helpers.selector"]
ha_selector.TextSelector = _TextSelector
ha_selector.TextSelectorConfig = dict
ha_selector.TextSelectorType = MagicMock(PASSWORD="password")
sys.modules["homeassistant.components.repairs"].RepairsFlow = _ConfigFlow

ha_core = sys.modules["homeassistant.core"]
ha_core.callback = lambda func: func


class _Context:
    def __init__(self, user_id=None, parent_id=None, id=None):
        self.user_id = user_id
        self.parent_id = parent_id
        self.id = id


ha_core.Context = _Context

# Add custom_components to the path for imports
sys.path.insert(0, str(Path(__file__).parent.parent / "custom_components"))
