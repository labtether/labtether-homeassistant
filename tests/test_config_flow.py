"""Tests for the LabTether config flow logic."""

import json

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "custom_components"))

from labtether import errors
from labtether.const import (
    CONF_API_KEY,
    CONF_CA_CERTIFICATE,
    CONF_ALLOW_INSECURE_HTTP,
    CONF_ENABLE_RUN_ACTION_SERVICE,
    CONF_HOST,
    CONF_IGNORE_CERT_ERRORS,
    CONF_IMPORT_BINARY_SENSORS,
    CONF_IMPORT_SENSORS,
    CONF_IMPORT_SWITCHES,
    CONF_NAME,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    parse_scan_interval,
)


def test_parse_scan_interval_rejects_signed_and_non_ascii_strings():
    """Scan intervals must be plain ASCII decimal seconds."""
    assert parse_scan_interval(str(MIN_SCAN_INTERVAL)) == MIN_SCAN_INTERVAL
    assert parse_scan_interval(str(MAX_SCAN_INTERVAL)) == MAX_SCAN_INTERVAL
    assert parse_scan_interval("+30") is None
    assert parse_scan_interval("-30") is None
    assert parse_scan_interval("30abc") is None
    assert parse_scan_interval("３0") is None


PREVIEW = {
    "host_label": "lab.local:8443",
    "asset_count": 9,
    "telemetry_asset_count": 0,
    "switchable_asset_count": 3,
    "alerts_count": 1,
    "sources_label": "proxmox",
}


def _flow(entry=None):
    """A flow, for an existing entry when one is given."""
    from labtether.config_flow import LabTetherConfigFlow

    flow = LabTetherConfigFlow()
    flow.hass = MagicMock()
    flow.hass.config_entries.async_entries.return_value = [entry] if entry else []
    if entry:
        flow.context = {"entry_id": entry.entry_id}
        flow.hass.config_entries.async_get_entry.return_value = entry
    return flow


def _entry(**data):
    entry = MagicMock(entry_id="entry-1", options={}, title="My Lab")
    entry.data = {
        CONF_HOST: "https://lab.local:8443",
        CONF_API_KEY: "old-token",
        CONF_NAME: "My Lab",
        CONF_IGNORE_CERT_ERRORS: False,
        **data,
    }
    return entry


def _connection(**overrides):
    """The connection form as Home Assistant sends it, Certificate group nested."""
    certificate = {
        CONF_IGNORE_CERT_ERRORS: overrides.pop(CONF_IGNORE_CERT_ERRORS, False),
        CONF_ALLOW_INSECURE_HTTP: overrides.pop(CONF_ALLOW_INSECURE_HTTP, False),
    }
    if CONF_CA_CERTIFICATE in overrides:
        certificate[CONF_CA_CERTIFICATE] = overrides.pop(CONF_CA_CERTIFICATE)
    return {
        CONF_HOST: "https://lab.local:8443",
        CONF_API_KEY: "token",
        "certificate": certificate,
        **overrides,
    }


def _hub(result):
    """Answer the connection test with a preview, or fail it with an error."""
    probe = (
        AsyncMock(side_effect=result)
        if isinstance(result, Exception)
        else AsyncMock(return_value=result)
    )
    return patch(
        "labtether.config_flow.LabTetherApiClient.async_get_setup_preview", new=probe
    )


def _suggested(schema, field):
    marker = next(key for key in schema.schema if key == field)
    return marker.description["suggested_value"]


@pytest.mark.asyncio
async def test_config_flow_rejects_ca_with_certificate_bypass():
    """A configured CA must never coexist with disabled certificate checks."""
    result = await _flow().async_step_user(_connection(**{
        CONF_CA_CERTIFICATE: "/config/labtether-ca.pem",
        CONF_IGNORE_CERT_ERRORS: True,
    }))
    assert result["errors"] == {"certificate": "invalid_tls_config"}
    assert result["data_schema"].schema["certificate"].options == {"collapsed": False}


@pytest.mark.asyncio
async def test_config_flow_rejects_invalid_url():
    """User step should validate URL format before network calls."""
    result = await _flow().async_step_user(_connection(host="https://lab.local:8443/api"))

    assert result["type"] == "form"
    assert result["errors"] == {CONF_HOST: "invalid_url"}


@pytest.mark.asyncio
async def test_config_flow_accepts_an_address_without_a_scheme():
    """The iOS app takes 192.0.2.10:8443; here it was an invalid URL."""
    flow = _flow()
    with _hub(PREVIEW):
        result = await flow.async_step_user(_connection(host=" 192.0.2.10:8443 "))

    assert result["step_id"] == "import_options"
    assert flow._pending_data[CONF_HOST] == "https://192.0.2.10:8443"


@pytest.mark.parametrize(
    "host",
    [
        "https://user:secret@lab.local:8443",
        "https://lab.local:8443?token=secret",
        "https://lab.local:8443#fragment",
        "https://lab.local:8443/api",
        "https://lab.local:0",
        "https://lab.local:99999",
        "https://lab.local:bad",
        "https://lab.local\n.evil.test",
        "http://192.168.1.10:8080",
        "http://lab.local:8080",
    ],
)
def test_config_flow_rejects_ambiguous_or_insecure_origins(host):
    """Stored bearer credentials require one unambiguous secure origin."""
    from labtether.config_flow import LabTetherConfigFlow

    assert LabTetherConfigFlow._host_is_valid(host) is False


def test_config_flow_allows_loopback_http_or_explicit_insecure_opt_in():
    """Plaintext is local-only unless the operator deliberately opts in."""
    from labtether.config_flow import LabTetherConfigFlow

    assert LabTetherConfigFlow._host_is_valid("http://localhost:8080") is True
    assert LabTetherConfigFlow._host_is_valid("http://127.0.0.1:8080") is True
    assert LabTetherConfigFlow._host_is_valid("http://[::1]:8080") is True
    assert LabTetherConfigFlow._host_is_valid(
        "http://lab.local:8080",
        allow_insecure_http=True,
    ) is True


@pytest.mark.asyncio
async def test_config_flow_saves_flat_data_after_two_steps():
    """Entries keep the shape older versions saved, without the form's group."""
    flow = _flow()
    with _hub(PREVIEW):
        result = await flow.async_step_user(_connection(name="My Lab"))
    assert result["step_id"] == "import_options"
    assert result["description_placeholders"] == {
        "host_label": "lab.local:8443",
        "summary": "- Devices: 9\n- With power control: 3\n- Active alerts: 1\n- Sources: proxmox",
    }

    created = await flow.async_step_import_options({
        CONF_IMPORT_BINARY_SENSORS: True,
        CONF_IMPORT_SENSORS: True,
        CONF_IMPORT_SWITCHES: False,
        CONF_ENABLE_RUN_ACTION_SERVICE: True,
        CONF_SCAN_INTERVAL: 45,
    })

    assert created == {
        "type": "create_entry",
        "title": "My Lab",
        "data": {
            CONF_HOST: "https://lab.local:8443",
            CONF_API_KEY: "token",
            CONF_CA_CERTIFICATE: "",
            CONF_NAME: "My Lab",
            CONF_IGNORE_CERT_ERRORS: False,
            CONF_ALLOW_INSECURE_HTTP: False,
        },
        "options": {
            CONF_IMPORT_BINARY_SENSORS: True,
            CONF_IMPORT_SENSORS: True,
            CONF_IMPORT_SWITCHES: False,
            CONF_ENABLE_RUN_ACTION_SERVICE: True,
            CONF_SCAN_INTERVAL: 45,
            CONF_IGNORE_CERT_ERRORS: False,
        },
    }


@pytest.mark.asyncio
async def test_config_flow_rejects_malformed_scan_interval():
    """Malformed polling intervals should return a form error instead of crashing."""
    from labtether.config_flow import LabTetherConfigFlow

    flow = LabTetherConfigFlow()
    flow.hass = MagicMock()
    flow._pending_data = {
        CONF_HOST: "https://lab.local:8443",
        CONF_API_KEY: "token",
        CONF_NAME: "My Lab",
    }
    flow._preview = {"host_label": "lab.local:8443"}

    result = await flow.async_step_import_options({CONF_SCAN_INTERVAL: "30abc"})

    assert result["type"] == "form"
    assert result["step_id"] == "import_options"
    assert result["errors"][CONF_SCAN_INTERVAL] == "invalid_scan_interval"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "field", "code", "kept_key"),
    [
        (errors.LabTetherAuthError("Authentication failed"), CONF_API_KEY, "invalid_auth", ""),
        (errors.LabTetherPermissionError("scope"), CONF_API_KEY, "missing_scope", ""),
        (errors.LabTetherNoAnswerError("x"), CONF_HOST, "cannot_connect", "token"),
        (errors.LabTetherTimeoutError("x"), CONF_HOST, "timeout", "token"),
        (errors.LabTetherNotHubError("x"), CONF_HOST, "not_labtether", "token"),
        (errors.LabTetherHubError("Database is starting.", 503), CONF_HOST, "hub_error", "token"),
        (errors.LabTetherTLSError("x"), "certificate", "tls_error", "token"),
        (errors.HubCACertificateError("x"), "certificate", "invalid_ca_certificate", "token"),
    ],
)
async def test_config_flow_puts_each_error_on_its_field_and_keeps_the_key(
    error, field, code, kept_key
):
    """A typo in the address made people find and paste their API key again."""
    with _hub(error):
        result = await _flow().async_step_user(_connection())

    assert result["errors"] == {field: code}
    assert _suggested(result["data_schema"], CONF_HOST) == "https://lab.local:8443"
    assert _suggested(result["data_schema"], CONF_API_KEY) == kept_key
    assert result["description_placeholders"]["host"] == "lab.local:8443"
    if code == "hub_error":
        assert result["description_placeholders"]["error"] == "Database is starting"
    component = Path(__file__).parent.parent / "custom_components" / "labtether"
    assert code in json.loads((component / "strings.json").read_text())["config"]["error"]


@pytest.mark.asyncio
async def test_config_flow_reports_missing_scope_instead_of_connection_failure():
    """A Hub 403 means the key lacks a scope, not that the URL is wrong."""
    from labtether.api import LabTetherApiClient, LabTetherPermissionError

    client = LabTetherApiClient(
        host="https://lab.local:8443", api_key="key", session=MagicMock()
    )
    response = MagicMock(status=403)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    client._session.request = MagicMock(return_value=response)
    with pytest.raises(LabTetherPermissionError) as refused:
        await client.async_get_assets()

    with _hub(refused.value):
        result = await _flow().async_step_user(_connection(api_key="narrow-token"))

    assert result["errors"][CONF_API_KEY] == "missing_scope"
    component = Path(__file__).parent.parent / "custom_components" / "labtether"
    for path in (component / "strings.json", component / "translations" / "en.json"):
        assert "actions:exec" in json.loads(path.read_text())["config"]["error"]["missing_scope"]


def test_every_config_flow_abort_reason_has_user_text():
    """HA shows a raw key when an abort reason has no catalog entry."""
    import re

    component = Path(__file__).parent.parent / "custom_components" / "labtether"
    source = (component / "config_flow.py").read_text()
    reasons = set(re.findall(r'reason="([a-z_]+)"', source))
    assert "unknown" in reasons
    catalogs = [component / "strings.json", *sorted((component / "translations").glob("*.json"))]
    for path in catalogs:
        aborts = json.loads(path.read_text())["config"]["abort"]
        assert reasons <= set(aborts), (path.name, sorted(reasons - set(aborts)))


@pytest.mark.asyncio
async def test_options_flow_defaults_malformed_stored_scan_interval():
    """Corrupt stored polling intervals should not crash the options form."""
    from labtether.config_flow import LabTetherOptionsFlow

    entry = MagicMock()
    entry.data = {}
    entry.options = {CONF_SCAN_INTERVAL: "30abc"}

    flow = LabTetherOptionsFlow()
    flow.config_entry = entry

    result = await flow.async_step_init()
    validated = result["data_schema"]({})

    assert result["type"] == "form"
    assert validated[CONF_SCAN_INTERVAL] == DEFAULT_SCAN_INTERVAL


@pytest.mark.asyncio
async def test_options_flow_rejects_malformed_submitted_scan_interval():
    """Malformed submitted polling intervals should return a form error."""
    from labtether.config_flow import LabTetherOptionsFlow

    entry = MagicMock()
    entry.data = {}
    entry.options = {}

    flow = LabTetherOptionsFlow()
    flow.config_entry = entry

    result = await flow.async_step_init({CONF_SCAN_INTERVAL: "1e3"})

    assert result["type"] == "form"
    assert result["errors"][CONF_SCAN_INTERVAL] == "invalid_scan_interval"


@pytest.mark.asyncio
async def test_options_flow_keeps_the_tls_setting_it_no_longer_shows():
    """Saving options must not turn certificate checks back on, or off, unseen."""
    from labtether.config_flow import LabTetherOptionsFlow

    flow = LabTetherOptionsFlow()
    flow.config_entry = MagicMock(data={}, options={CONF_IGNORE_CERT_ERRORS: True})

    form = await flow.async_step_init()
    assert [str(key) for key in form["data_schema"].schema] == [
        CONF_IMPORT_BINARY_SENSORS,
        CONF_IMPORT_SENSORS,
        CONF_IMPORT_SWITCHES,
        CONF_ENABLE_RUN_ACTION_SERVICE,
        CONF_SCAN_INTERVAL,
    ]
    saved = await flow.async_step_init({CONF_IMPORT_SWITCHES: False, CONF_SCAN_INTERVAL: 60})
    assert saved["data"] == {
        CONF_IGNORE_CERT_ERRORS: True,
        CONF_IMPORT_SWITCHES: False,
        CONF_SCAN_INTERVAL: 60,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_host", ["https://lab.local:8443", "https://Lab.Local:8443/"])
async def test_config_flow_aborts_when_host_already_configured(saved_host):
    """The same hub, written another way, must not become a second entry."""
    flow = _flow(_entry(host=saved_host))
    with _hub(PREVIEW):
        result = await flow.async_step_user(_connection(host="https://lab.local:8443/"))

    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("title", "new_title"), [("My Lab", "New Lab"), ("Garage rack", None)]
)
async def test_reconfigure_keeps_the_saved_key_and_a_title_the_user_typed(title, new_title):
    """Moving a hub to a new address needed the key again and reset the title."""
    entry = _entry()
    entry.title = title
    flow = _flow(entry)

    form = await flow.async_step_reconfigure()
    assert _suggested(form["data_schema"], CONF_API_KEY) == ""
    values = _connection(host="https://new.local:8443", name="New Lab", ignore_cert_errors=True)
    del values[CONF_API_KEY]
    with _hub({**PREVIEW, "host_label": "new.local:8443"}):
        result = await flow.async_step_reconfigure(values)

    assert result["reason"] == "reconfigure_successful"
    update = flow.hass.config_entries.async_update_entry.call_args.kwargs
    assert update["data"][CONF_HOST] == "https://new.local:8443"
    assert update["data"][CONF_API_KEY] == "old-token"
    assert update["options"][CONF_IGNORE_CERT_ERRORS] is True
    assert update.get("title") == new_title
    flow.hass.config_entries.async_schedule_reload.assert_called_once_with("entry-1")


@pytest.mark.asyncio
async def test_reauth_changes_only_the_api_key():
    """Reauth uses the saved TLS setting and leaves it alone."""
    entry = _entry()
    entry.options = {CONF_IGNORE_CERT_ERRORS: True}
    flow = _flow(entry)
    form = await flow.async_step_reauth({})
    assert [str(key) for key in form["data_schema"].schema] == [CONF_API_KEY]

    with patch("labtether.config_flow.LabTetherApiClient") as client:
        client.return_value.async_get_setup_preview = AsyncMock(return_value=PREVIEW)
        result = await flow.async_step_reauth_confirm({CONF_API_KEY: "fresh-token"})

    assert client.call_args.kwargs["ignore_cert_errors"] is True
    assert result["reason"] == "reauth_successful"
    update = flow.hass.config_entries.async_update_entry.call_args.kwargs
    assert update == {"data": {**entry.data, CONF_API_KEY: "fresh-token"}}
    flow.hass.config_entries.async_schedule_reload.assert_called_once_with("entry-1")
