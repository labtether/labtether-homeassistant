"""Constants for the LabTether integration."""

DOMAIN = "labtether"

CONF_HOST = "host"
CONF_API_KEY = "api_key"
CONF_CA_CERTIFICATE = "ca_certificate"
CONF_NAME = "name"
CONF_IGNORE_CERT_ERRORS = "ignore_cert_errors"
CONF_ALLOW_INSECURE_HTTP = "allow_insecure_http"
CONF_IMPORT_BINARY_SENSORS = "import_status_entities"
CONF_IMPORT_SENSORS = "import_telemetry_sensors"
CONF_IMPORT_SWITCHES = "import_power_switches"
CONF_ENABLE_RUN_ACTION_SERVICE = "enable_run_action_service"
CONF_SCAN_INTERVAL = "scan_interval_seconds"

DEFAULT_SCAN_INTERVAL = 30  # seconds
MIN_SCAN_INTERVAL = 5
MAX_SCAN_INTERVAL = 3600
MAX_ASSETS_PER_RESPONSE = 2048
MAX_SAVED_ACTIONS_PER_RESPONSE = 512
MAX_ASSET_IDENTITIES_PER_ENTRY = 4096
# Asset IDs count toward the budget above for this long after they were last
# seen, so normal churn (such as recreated Docker containers) ages out.
ASSET_IDENTITY_WINDOW_SECONDS = 24 * 60 * 60
# Names listed on the Active alerts sensor; its count covers every alert.
ALERTING_DEVICES_SHOWN = 50
MAX_ASSET_ID_LENGTH = 256
MAX_ASSET_FIELD_LENGTH = 1024
DEFAULT_IMPORT_BINARY_SENSORS = True
DEFAULT_IMPORT_SENSORS = True
DEFAULT_IMPORT_SWITCHES = True
DEFAULT_ENABLE_RUN_ACTION_SERVICE = False
DEFAULT_ALLOW_INSECURE_HTTP = False

# The generic service deliberately exposes only the same bounded power actions
# represented by integration switch entities. Arbitrary connector actions can
# carry destructive parameters and must be initiated through the LabTether UI,
# where the hub can present action-specific authorization and confirmation.
RUN_ACTION_ALLOWLIST = {
    "proxmox": frozenset(
        {"vm.start", "vm.shutdown", "vm.stop", "ct.start", "ct.shutdown", "ct.stop"}
    ),
    "truenas": frozenset({"vm.start", "vm.stop"}),
    "docker": frozenset({"container.start", "container.stop"}),
}

# LabTether API endpoints
API_ASSETS = "/assets"
API_METRICS_OVERVIEW = "/metrics/overview"
API_ALERTS_INSTANCES = "/alerts/instances"
API_ACTIONS_EXECUTE = "/actions/execute"

# LabTether v3 Rust Hub API endpoints
API_V2_NODES = "/api/v2/nodes"
API_V2_ALERTS = "/api/v2/alerts"
API_V2_ALERT_ACK = "/api/v2/alerts/{asset_id}/ack"
API_V2_ASSET_POWER = "/api/v2/assets/{asset_id}/power"
API_V2_GUEST_ACTION = "/api/v2/guests/{asset_id}/{action}"
API_V2_ACTIONS = "/api/v2/actions"
API_V2_ACTION_RUN = "/api/v2/actions/{action_id}/run"
API_V2_EVENTS_WS = "/api/v2/events/ws"

# Home Assistant event bus names fired by live Hub 3.0 WebSocket push
EVENT_ALERT = f"{DOMAIN}_alert"
EVENT_DEVICE_STATUS = f"{DOMAIN}_device_status"
EVENT_COMMAND_COMPLETED = f"{DOMAIN}_command_completed"

# Public on every v3 Hub, also those without a root route
API_DISCOVER = "/api/v1/discover"

# HA platforms to set up
PLATFORMS = ["sensor", "binary_sensor", "switch", "button"]

# Asset kinds that support power control (start/stop). The Hub reports Docker
# containers as "docker-container"; "container" covers Proxmox LXC and older Hubs.
CONTROLLABLE_KINDS = {"vm", "container", "docker-container"}
POWER_ACTION_SOURCES = {"proxmox", "truenas", "docker"}
# A v3 Hub controls Proxmox VMs and LXC containers via /api/v2/guests/{id}/{action}
# and agent hosts via /api/v2/assets/{id}/power.
V3_POWER_ACTION_SOURCES = frozenset({"proxmox"})
V3_RUN_ACTION_ALLOWLIST = {
    "proxmox": RUN_ACTION_ALLOWLIST["proxmox"],
    "agent": frozenset({"reboot", "shutdown", "wake_on_lan"}),
}
# A degraded device is connected and reports a problem.
ACTIVE_ASSET_STATUSES = frozenset(
    {"online", "running", "up", "active", "healthy", "degraded"}
)
# The Hub has no answer yet, which is not the same as offline.
UNKNOWN_ASSET_STATUSES = frozenset({"", "unknown"})
# A device in one of these states sends no telemetry, so its last CPU, memory
# and disk values are old. The LabTether console hides them too.
INACTIVE_ASSET_STATUSES = frozenset({"offline", "stopped", "exited", "down", "dead"})

# Asset source to exclude (prevents circular entity mirroring)
EXCLUDED_SOURCES = frozenset({"home-assistant", "homeassistant"})

CPU_METRIC = "cpu_used_percent"
MEMORY_METRIC = "memory_used_percent"
DISK_METRIC = "disk_used_percent"
_ALL_USAGE_METRICS = frozenset({CPU_METRIC, MEMORY_METRIC, DISK_METRIC})

# The usage metrics the Hub sends for each asset kind. A Docker host sends none
# (the agent on that machine reports them for its host device) and a Docker
# container sends no disk value, so those sensors would stay unknown.
USAGE_METRICS_BY_KIND = {
    "host": _ALL_USAGE_METRICS,
    "hypervisor-node": _ALL_USAGE_METRICS,
    "vm": _ALL_USAGE_METRICS,
    "container": _ALL_USAGE_METRICS,
    "docker-container": frozenset({CPU_METRIC, MEMORY_METRIC}),
}

# Asset kinds that get at least one usage sensor
TELEMETRY_KINDS = frozenset(USAGE_METRICS_BY_KIND)


def usage_metrics(kind) -> frozenset[str]:
    """Return the usage metrics the Hub sends for an asset kind."""
    return USAGE_METRICS_BY_KIND.get(kind, frozenset())


# Set on assets of a v3 Hub: the usage values it measured for that device. A v2
# Hub sends usage apart from the assets, by kind.
MEASURED_USAGE = "measured_usage"


def asset_usage_metrics(asset) -> frozenset[str]:
    """Return the usage metrics that have a value to show for an asset."""
    metrics = usage_metrics(asset.get("type"))
    measured = asset.get(MEASURED_USAGE)
    return metrics if measured is None else metrics & measured.keys()


def asset_is_on(asset) -> bool | None:
    """Return whether the Hub reports an asset as up, or None if it can't tell."""
    status = str(asset.get("status") or "").strip().lower()
    return None if status in UNKNOWN_ASSET_STATUSES else status in ACTIVE_ASSET_STATUSES


def power_scope(api_version) -> str:
    """Return the API key scope a Hub asks for before it changes power."""
    return "assets:run" if api_version == "v3" else "actions:exec"


def power_action_sources(api_version) -> frozenset[str]:
    """Return the asset sources that support power switches for this Hub."""
    return V3_POWER_ACTION_SOURCES if api_version == "v3" else frozenset(POWER_ACTION_SOURCES)


def asset_is_switchable(asset, api_version=None) -> bool:
    """Return whether an asset should get a power switch on this Hub."""
    return (
        asset.get("type") in CONTROLLABLE_KINDS
        and str(asset.get("source", "")).strip().lower()
        in power_action_sources(api_version)
    )


def run_action_allowlist(source: str, api_version=None) -> frozenset[str]:
    """Return the allowed run_action verbs for a device source on this Hub."""
    allowlist = V3_RUN_ACTION_ALLOWLIST if api_version == "v3" else RUN_ACTION_ALLOWLIST
    return allowlist.get(source, frozenset())


DEFAULT_HUB_DEVICE_NAME = "LabTether Hub"


def hub_device_name(entry) -> str:
    """The Name typed at setup, so two hubs are told apart, else LabTether Hub."""
    return str(entry.data.get(CONF_NAME) or "").strip() or DEFAULT_HUB_DEVICE_NAME


def entry_pref(entry, key: str, default):
    """Return a config entry preference, favoring options over stored data."""
    return entry.options.get(key, entry.data.get(key, default))


def parse_scan_interval(value) -> int | None:
    """Return a valid scan interval, or None for malformed/out-of-range input."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped.isascii() or not stripped.isdecimal():
            return None
        parsed = int(stripped, 10)
    else:
        return None

    if MIN_SCAN_INTERVAL <= parsed <= MAX_SCAN_INTERVAL:
        return parsed
    return None


def scan_interval_or_default(value, default: int = DEFAULT_SCAN_INTERVAL) -> int:
    """Return a safe scan interval, falling back to the integration default."""
    parsed = parse_scan_interval(value)
    if parsed is not None:
        return parsed
    parsed_default = parse_scan_interval(default)
    if parsed_default is not None:
        return parsed_default
    return DEFAULT_SCAN_INTERVAL


def hub_registry_key(entry_id: str) -> str:
    """Return the hub device registry key for a config entry."""
    return f"{entry_id}:hub"


def asset_registry_key(entry_id: str, asset_id: str) -> str:
    """Return the asset device registry key for a config entry."""
    return f"{entry_id}:asset:{asset_id}"


def ca_issue_id(entry_id: str) -> str:
    """Return the repair ID for a config entry whose CA file can't be read."""
    return f"ca_certificate_unreadable_{entry_id}"
