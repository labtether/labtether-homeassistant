"""The repair for a CA certificate file that Home Assistant can't read."""

from unittest.mock import AsyncMock, MagicMock

import pytest

import labtether as integration
from labtether import repairs
from labtether.errors import HubCACertificateError


def _entry():
    entry = MagicMock(entry_id="entry-1", title="My Lab", options={})
    entry.data = {
        "host": "https://lab.local:8443",
        "api_key": "token",
        "ca_certificate": "/config/old-ca.pem",
    }
    return entry


@pytest.mark.asyncio
async def test_missing_ca_file_opens_a_repair(monkeypatch):
    """Setup retried for ever, and nothing on screen said which file was missing."""
    monkeypatch.setattr(
        integration, "async_load_hub_ca_context", AsyncMock(side_effect=HubCACertificateError("x"))
    )
    monkeypatch.setattr(
        integration, "ConfigEntryNotReady", type("ConfigEntryNotReady", (Exception,), {})
    )
    created = MagicMock()
    monkeypatch.setattr(integration.ir, "async_create_issue", created)

    with pytest.raises(integration.ConfigEntryNotReady, match="/config/old-ca.pem"):
        await integration.async_setup_entry(MagicMock(), _entry())

    assert created.call_args.kwargs["data"] == {"entry_id": "entry-1"}
    assert created.call_args.kwargs["is_fixable"] is True


@pytest.mark.asyncio
async def test_repair_saves_only_a_path_that_can_be_read(monkeypatch):
    """The fix must not replace one unreadable path with another, or drop the key."""
    entry = _entry()
    flow = await repairs.async_create_fix_flow(None, "issue", {"entry_id": "entry-1"})
    flow.hass = MagicMock()
    flow.hass.config_entries.async_get_entry.return_value = entry
    load = AsyncMock(side_effect=HubCACertificateError("x"))
    monkeypatch.setattr(repairs, "async_load_hub_ca_context", load)

    form = await flow.async_step_init()
    assert form["step_id"] == "certificate"
    refused = await flow.async_step_certificate({"ca_certificate": "/config/nothing.pem"})
    assert refused["errors"] == {"ca_certificate": "invalid_ca_certificate"}
    flow.hass.config_entries.async_update_entry.assert_not_called()

    load.side_effect = None
    done = await flow.async_step_certificate({"ca_certificate": " /config/new-ca.pem "})
    assert done["type"] == "create_entry"
    saved = flow.hass.config_entries.async_update_entry.call_args.kwargs["data"]
    assert saved == {**entry.data, "ca_certificate": "/config/new-ca.pem"}
    flow.hass.config_entries.async_schedule_reload.assert_called_once_with("entry-1")
