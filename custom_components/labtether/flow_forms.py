"""Forms of the config and options flows, and where their errors show."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse, urlunparse

import voluptuous as vol

from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ALLOW_INSECURE_HTTP,
    CONF_API_KEY,
    CONF_CA_CERTIFICATE,
    CONF_ENABLE_RUN_ACTION_SERVICE,
    CONF_HOST,
    CONF_IGNORE_CERT_ERRORS,
    CONF_IMPORT_BINARY_SENSORS,
    CONF_IMPORT_SENSORS,
    CONF_IMPORT_SWITCHES,
    CONF_NAME,
    CONF_SCAN_INTERVAL,
    DEFAULT_ENABLE_RUN_ACTION_SERVICE,
    DEFAULT_IMPORT_BINARY_SENSORS,
    DEFAULT_IMPORT_SENSORS,
    DEFAULT_IMPORT_SWITCHES,
    DEFAULT_SCAN_INTERVAL,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    scan_interval_or_default,
)

# The form groups these fields. Saved entries keep them flat, as before.
SECTION_CERTIFICATE = "certificate"

# The Hub answered these about the key itself, so the person needs another one.
KEY_ERRORS = frozenset({"invalid_auth", "missing_scope"})

_ERROR_FIELDS = {
    "invalid_auth": CONF_API_KEY,
    "missing_scope": CONF_API_KEY,
    "invalid_url": CONF_HOST,
    "cannot_connect": CONF_HOST,
    "timeout": CONF_HOST,
    "not_labtether": CONF_HOST,
    "hub_error": CONF_HOST,
    "invalid_ca_certificate": SECTION_CERTIFICATE,
    "invalid_tls_config": SECTION_CERTIFICATE,
    "tls_error": SECTION_CERTIFICATE,
}

API_KEY_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
)


def place_error(error: str, schema: vol.Schema) -> dict[str, str]:
    """Show an error on its field, or above the form when it has none."""
    field = _ERROR_FIELDS.get(error)
    return {field if field in schema.schema else "base": error}


def normalize_host(host: str) -> str:
    """Return the hub address in the one form that is saved and compared."""
    trimmed = host.strip().rstrip("/")
    if trimmed and "://" not in trimmed:
        trimmed = f"https://{trimmed}"
    parsed = urlparse(trimmed)
    if (
        parsed.scheme
        and parsed.hostname
        and parsed.username is None
        and parsed.password is None
    ):
        hostname = parsed.hostname.lower()
        if ":" in hostname:
            hostname = f"[{hostname}]"
        try:
            port = parsed.port
        except ValueError:
            return trimmed
        netloc = hostname if port is None else f"{hostname}:{port}"
        normalized = parsed._replace(
            scheme=parsed.scheme.lower(),
            netloc=netloc,
            path="",
            params="",
            query="",
            fragment="",
        )
        return urlunparse(normalized).rstrip("/")
    return trimmed


def host_label(host: str) -> str:
    """Return the host and port of an address, without its scheme."""
    return urlparse(normalize_host(host)).netloc.rpartition("@")[2] or host.strip()


def flatten_connection(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Return the connection form's values without the Certificate group."""
    values = {key: value for key, value in user_input.items() if key != SECTION_CERTIFICATE}
    return {**values, **user_input.get(SECTION_CERTIFICATE, {})}


def connection_schema(
    values: Mapping[str, Any] | None = None,
    *,
    key_optional: bool = False,
    open_certificate: bool = False,
) -> vol.Schema:
    """Return the connection form, filled in with flat values."""
    values = values or {}

    def filled(key: str) -> dict[str, Any]:
        # A suggested value can be cleared; a default would come back.
        return {"suggested_value": values.get(key) or ""}

    required_key = vol.Optional if key_optional else vol.Required
    ignore_cert_errors = bool(values.get(CONF_IGNORE_CERT_ERRORS, False))
    allow_insecure_http = bool(values.get(CONF_ALLOW_INSECURE_HTTP, False))
    in_use = values.get(CONF_CA_CERTIFICATE) or ignore_cert_errors or allow_insecure_http
    return vol.Schema(
        {
            vol.Required(CONF_HOST, description=filled(CONF_HOST)): str,
            required_key(CONF_API_KEY, description=filled(CONF_API_KEY)): API_KEY_SELECTOR,
            vol.Optional(CONF_NAME, description=filled(CONF_NAME)): str,
            vol.Required(SECTION_CERTIFICATE): section(
                vol.Schema(
                    {
                        vol.Optional(
                            CONF_CA_CERTIFICATE, description=filled(CONF_CA_CERTIFICATE)
                        ): str,
                        vol.Optional(CONF_IGNORE_CERT_ERRORS, default=ignore_cert_errors): bool,
                        vol.Optional(CONF_ALLOW_INSECURE_HTTP, default=allow_insecure_http): bool,
                    }
                ),
                {"collapsed": not (open_certificate or in_use)},
            ),
        }
    )


def import_schema(values: Mapping[str, Any] | None = None) -> vol.Schema:
    """Return the choices of what to import, for setup and for Configure."""
    values = values or {}
    switches = {
        CONF_IMPORT_BINARY_SENSORS: DEFAULT_IMPORT_BINARY_SENSORS,
        CONF_IMPORT_SENSORS: DEFAULT_IMPORT_SENSORS,
        CONF_IMPORT_SWITCHES: DEFAULT_IMPORT_SWITCHES,
        CONF_ENABLE_RUN_ACTION_SERVICE: DEFAULT_ENABLE_RUN_ACTION_SERVICE,
    }
    interval = scan_interval_or_default(values.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    return vol.Schema(
        {
            **{
                vol.Optional(key, default=bool(values.get(key, default))): bool
                for key, default in switches.items()
            },
            vol.Optional(CONF_SCAN_INTERVAL, default=interval): vol.All(
                vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL)
            ),
        }
    )


def preview_summary(preview: Mapping[str, Any]) -> str:
    """List what the hub has, without the rows that are zero."""
    rows = (
        ("Devices", preview.get("asset_count")),
        ("With CPU, memory and disk", preview.get("telemetry_asset_count")),
        ("With power control", preview.get("switchable_asset_count")),
        ("Active alerts", preview.get("alerts_count")),
        ("Sources", preview.get("sources_label")),
    )
    return "\n".join(f"- {label}: {value}" for label, value in rows if value)
