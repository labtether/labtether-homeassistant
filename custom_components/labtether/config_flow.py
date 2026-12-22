"""Config flow for LabTether integration."""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import LabTetherApiClient
from .const import (
    DOMAIN,
    CONF_HOST,
    CONF_API_KEY,
    CONF_CA_CERTIFICATE,
    CONF_ALLOW_INSECURE_HTTP,
    CONF_NAME,
    CONF_IGNORE_CERT_ERRORS,
    CONF_IMPORT_BINARY_SENSORS,
    CONF_IMPORT_SENSORS,
    CONF_IMPORT_SWITCHES,
    CONF_ENABLE_RUN_ACTION_SERVICE,
    CONF_SCAN_INTERVAL,
    DEFAULT_IMPORT_BINARY_SENSORS,
    DEFAULT_IMPORT_SENSORS,
    DEFAULT_IMPORT_SWITCHES,
    DEFAULT_ALLOW_INSECURE_HTTP,
    DEFAULT_ENABLE_RUN_ACTION_SERVICE,
    DEFAULT_SCAN_INTERVAL,
    entry_pref,
    parse_scan_interval,
)
from .errors import (
    HubCACertificateError,
    LabTetherApiError,
    LabTetherAuthError,
    LabTetherNoAnswerError,
    LabTetherNotHubError,
    LabTetherPermissionError,
    LabTetherTLSError,
    LabTetherTimeoutError,
)
from .flow_forms import (
    API_KEY_SELECTOR,
    KEY_ERRORS,
    SECTION_CERTIFICATE,
    connection_schema,
    flatten_connection,
    host_label,
    import_schema,
    normalize_host,
    place_error,
    preview_summary,
)
from .tls import async_load_hub_ca_context
from .validation import hub_origin_is_valid

_LOGGER = logging.getLogger(__name__)


class LabTetherConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for LabTether."""

    VERSION = 1

    def __init__(self) -> None:
        self._pending_data: dict | None = None
        self._preview: dict | None = None
        self._hub_error = ""

    @staticmethod
    def _host_is_valid(host: str, *, allow_insecure_http: bool = False) -> bool:
        return hub_origin_is_valid(
            host,
            allow_insecure_http=allow_insecure_http,
        )

    @staticmethod
    def _default_title(data: dict, preview: dict | None) -> str:
        if data.get(CONF_NAME):
            return str(data[CONF_NAME]).strip()
        if preview and preview.get("host_label"):
            return f"LabTether ({preview['host_label']})"
        return "LabTether"

    def _error_placeholders(self, host: str) -> dict[str, str]:
        """Fill in the address and the Hub's own words in error texts."""
        return {"host": host_label(host), "error": self._hub_error}

    @staticmethod
    def _options_with_tls_pref(entry, ignore_cert_errors: bool) -> dict:
        options = dict(entry.options)
        options[CONF_IGNORE_CERT_ERRORS] = ignore_cert_errors
        return options

    def _current_entries(self):
        return self._async_current_entries()

    def _entry_for_host(self, host: str, ignore_entry_id: str | None = None):
        normalized_host = normalize_host(host)
        for entry in self._current_entries():
            if ignore_entry_id is not None and getattr(entry, "entry_id", None) == ignore_entry_id:
                continue
            if normalize_host(entry.data.get(CONF_HOST, "")) == normalized_host:
                return entry
        return None

    @staticmethod
    def _classify_api_error(err: LabTetherApiError) -> str:
        for error_type, error in (
            (LabTetherAuthError, "invalid_auth"),
            (LabTetherPermissionError, "missing_scope"),
            (LabTetherTimeoutError, "timeout"),
            (LabTetherNoAnswerError, "cannot_connect"),
            (LabTetherTLSError, "tls_error"),
            (LabTetherNotHubError, "not_labtether"),
        ):
            if isinstance(err, error_type):
                return error
        return "hub_error"

    async def _async_preview_connection(self, user_input: dict) -> tuple[dict | None, str | None]:
        """Test flat connection values; return what to save, or an error."""
        self._hub_error = ""
        candidate_host = user_input.get(CONF_HOST, "").strip()
        if candidate_host and "://" not in candidate_host:
            candidate_host = f"https://{candidate_host}"
        allow_insecure_http = bool(
            user_input.get(CONF_ALLOW_INSECURE_HTTP, DEFAULT_ALLOW_INSECURE_HTTP)
        )
        if not self._host_is_valid(
            candidate_host,
            allow_insecure_http=allow_insecure_http,
        ):
            return None, "invalid_url"
        normalized_host = normalize_host(candidate_host)
        ca_certificate = str(user_input.get(CONF_CA_CERTIFICATE, "")).strip()
        ignore_cert_errors = bool(user_input.get(CONF_IGNORE_CERT_ERRORS, False))
        if ca_certificate and (ignore_cert_errors or normalized_host.startswith("http://")):
            return None, "invalid_tls_config"

        try:
            session = async_get_clientsession(self.hass)
            ssl_context = await async_load_hub_ca_context(self.hass, ca_certificate)
            client = LabTetherApiClient(
                host=normalized_host,
                api_key=user_input[CONF_API_KEY],
                session=session,
                ignore_cert_errors=ignore_cert_errors,
                allow_insecure_http=allow_insecure_http,
                ssl_context=ssl_context,
            )
            preview = await client.async_get_setup_preview()
            data = {
                CONF_HOST: normalized_host,
                CONF_API_KEY: user_input[CONF_API_KEY],
                CONF_CA_CERTIFICATE: ca_certificate,
                CONF_NAME: str(user_input.get(CONF_NAME) or "").strip(),
                CONF_IGNORE_CERT_ERRORS: ignore_cert_errors,
                CONF_ALLOW_INSECURE_HTTP: allow_insecure_http,
            }
            return {"data": data, "preview": preview}, None
        except HubCACertificateError:
            return None, "invalid_ca_certificate"
        except LabTetherApiError as err:
            self._hub_error = str(err).rstrip(".")
            return None, self._classify_api_error(err)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected exception")
            return None, "unknown"

    def _show_connection_form(self, step_id: str, values: dict, error: str | None = None):
        """Show the connection form with the values typed so far."""
        reconfigure = step_id == "reconfigure"
        if error in KEY_ERRORS:
            values = {**values, CONF_API_KEY: ""}
        schema = connection_schema(values, key_optional=reconfigure)
        errors = place_error(error, schema) if error else {}
        if SECTION_CERTIFICATE in errors:
            schema = connection_schema(
                values, key_optional=reconfigure, open_certificate=True
            )
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=errors,
            description_placeholders=self._error_placeholders(values.get(CONF_HOST, "")),
        )

    async def async_step_user(self, user_input=None):
        """Handle the connection step."""
        if user_input is None:
            return self._show_connection_form("user", {})

        values = flatten_connection(user_input)
        preview_result, error = await self._async_preview_connection(values)
        if error:
            return self._show_connection_form("user", values, error)
        data = preview_result["data"]
        if self._entry_for_host(data[CONF_HOST]) is not None:
            return self.async_abort(reason="already_configured")
        self._pending_data = data
        self._preview = preview_result["preview"]
        return await self.async_step_import_options()

    async def async_step_import_options(self, user_input=None):
        """Choose what to import, then create the entry."""
        errors = {}
        if self._pending_data is None or self._preview is None:
            return await self.async_step_user()

        if user_input is not None:
            scan_interval = parse_scan_interval(user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
            if scan_interval is None:
                errors[CONF_SCAN_INTERVAL] = "invalid_scan_interval"
            else:
                return self.async_create_entry(
                    title=self._default_title(self._pending_data, self._preview),
                    data=self._pending_data,
                    options={
                        CONF_IMPORT_BINARY_SENSORS: bool(user_input.get(CONF_IMPORT_BINARY_SENSORS, DEFAULT_IMPORT_BINARY_SENSORS)),
                        CONF_IMPORT_SENSORS: bool(user_input.get(CONF_IMPORT_SENSORS, DEFAULT_IMPORT_SENSORS)),
                        CONF_IMPORT_SWITCHES: bool(user_input.get(CONF_IMPORT_SWITCHES, DEFAULT_IMPORT_SWITCHES)),
                        CONF_ENABLE_RUN_ACTION_SERVICE: bool(user_input.get(CONF_ENABLE_RUN_ACTION_SERVICE, DEFAULT_ENABLE_RUN_ACTION_SERVICE)),
                        CONF_SCAN_INTERVAL: scan_interval,
                        CONF_IGNORE_CERT_ERRORS: bool(
                            self._pending_data.get(CONF_IGNORE_CERT_ERRORS, False)
                        ),
                    },
                )

        return self.async_show_form(
            step_id="import_options",
            data_schema=import_schema(),
            errors=errors,
            description_placeholders={
                "host_label": str(self._preview.get("host_label", "")),
                "summary": preview_summary(self._preview),
            },
        )

    async def async_step_reconfigure(self, user_input=None):
        """Allow updating connection details for an existing entry."""
        try:
            entry = self._get_reconfigure_entry()
        except Exception:  # noqa: BLE001
            return self.async_abort(reason="unknown")

        if user_input is None:
            return self._show_connection_form(
                "reconfigure",
                {
                    CONF_HOST: entry.data.get(CONF_HOST, ""),
                    CONF_CA_CERTIFICATE: entry.data.get(CONF_CA_CERTIFICATE, ""),
                    CONF_NAME: entry.data.get(CONF_NAME, ""),
                    CONF_IGNORE_CERT_ERRORS: entry_pref(entry, CONF_IGNORE_CERT_ERRORS, False),
                    CONF_ALLOW_INSECURE_HTTP: entry.data.get(
                        CONF_ALLOW_INSECURE_HTTP, DEFAULT_ALLOW_INSECURE_HTTP
                    ),
                },
            )

        values = flatten_connection(user_input)
        # Never fill the saved key in the form: an empty field keeps it.
        api_key = values.get(CONF_API_KEY) or entry.data.get(CONF_API_KEY, "")
        preview_result, error = await self._async_preview_connection(
            {**values, CONF_API_KEY: api_key}
        )
        if error:
            return self._show_connection_form("reconfigure", values, error)
        data = preview_result["data"]
        if self._entry_for_host(data[CONF_HOST], ignore_entry_id=entry.entry_id) is not None:
            return self.async_abort(reason="already_configured")
        update = {}
        # A title typed in Home Assistant stays; the one setup made follows along.
        if entry.title == self._default_title(
            entry.data, {"host_label": host_label(entry.data.get(CONF_HOST, ""))}
        ):
            update["title"] = self._default_title(data, preview_result["preview"])
        return self.async_update_reload_and_abort(
            entry,
            data=data,
            options=self._options_with_tls_pref(entry, data[CONF_IGNORE_CERT_ERRORS]),
            reason="reconfigure_successful",
            **update,
        )

    async def async_step_reauth(self, _entry_data):
        """Begin reauthentication flow."""
        try:
            self._get_reauth_entry()
        except Exception:  # noqa: BLE001
            return self.async_abort(reason="unknown")
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        """Ask for a new API key; every other setting stays."""
        errors = {}
        api_key = ""
        try:
            entry = self._get_reauth_entry()
        except Exception:  # noqa: BLE001
            return self.async_abort(reason="unknown")

        host = str(entry.data.get(CONF_HOST, ""))
        if user_input is not None:
            api_key = user_input[CONF_API_KEY]
            _, error = await self._async_preview_connection(
                {
                    **entry.data,
                    CONF_API_KEY: api_key,
                    CONF_IGNORE_CERT_ERRORS: entry_pref(entry, CONF_IGNORE_CERT_ERRORS, False),
                }
            )
            if not error:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_API_KEY: api_key},
                    reason="reauth_successful",
                )
            errors[CONF_API_KEY if error in KEY_ERRORS else "base"] = error
            if error in KEY_ERRORS:
                api_key = ""

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_API_KEY, description={"suggested_value": api_key}
                    ): API_KEY_SELECTOR
                }
            ),
            errors=errors,
            description_placeholders=self._error_placeholders(host),
        )

    @staticmethod
    def async_get_options_flow(config_entry):
        """Return the options flow."""
        return LabTetherOptionsFlow()


# Home Assistant 2025.8 and newer reload the entry after an options change.
# Older versions rely on the update listener added in async_setup_entry.
_OptionsFlowBase = getattr(
    config_entries, "OptionsFlowWithReload", config_entries.OptionsFlow
)


class LabTetherOptionsFlow(_OptionsFlowBase):
    """Handle LabTether integration options."""

    async def async_step_init(self, user_input=None):
        """Manage integration options."""
        entry = self.config_entry
        errors = {}
        if user_input is not None:
            scan_interval = parse_scan_interval(user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
            if scan_interval is None:
                errors[CONF_SCAN_INTERVAL] = "invalid_scan_interval"
            else:
                # Keep the stored TLS setting, which Reconfigure changes.
                return self.async_create_entry(
                    title="",
                    data={**entry.options, **user_input, CONF_SCAN_INTERVAL: scan_interval},
                )

        return self.async_show_form(
            step_id="init",
            data_schema=import_schema({**entry.data, **entry.options}),
            errors=errors,
        )
