"""Checks for addresses and device fields that come from a person or a Hub."""

from __future__ import annotations

from ipaddress import ip_address
from typing import Any
from urllib.parse import urlparse

from .const import MAX_ASSET_FIELD_LENGTH, MAX_ASSET_ID_LENGTH
from .errors import LabTetherApiError


def validated_asset_id(value: Any, *, field: str = "id") -> str:
    """Return a safe asset identifier or reject the complete API snapshot."""
    if not isinstance(value, str):
        raise LabTetherApiError(f"API returned a non-string asset {field}")
    if not value or value != value.strip() or len(value) > MAX_ASSET_ID_LENGTH:
        raise LabTetherApiError(f"API returned an invalid asset {field}")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise LabTetherApiError(f"API returned an invalid asset {field}")
    return value


def validate_optional_asset_string(asset: dict[str, Any], field: str) -> None:
    """Validate an optional asset string without rejecting future values."""
    if field not in asset:
        return
    value = asset[field]
    if not isinstance(value, str) or len(value) > MAX_ASSET_FIELD_LENGTH:
        raise LabTetherApiError(f"API returned an invalid asset {field}")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise LabTetherApiError(f"API returned an invalid asset {field}")


def hub_origin_is_valid(host: str, *, allow_insecure_http: bool = False) -> bool:
    """Return whether a credential-bearing API origin is safe and unambiguous."""
    if not host or any(ord(character) < 0x20 or ord(character) == 0x7F for character in host):
        return False
    parsed = urlparse(host)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.params
        or parsed.path not in {"", "/"}
    ):
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and port == 0:
        return False
    if parsed.scheme == "http" and not allow_insecure_http:
        hostname = parsed.hostname.rstrip(".").lower()
        if hostname != "localhost":
            try:
                if not ip_address(hostname).is_loopback:
                    return False
            except ValueError:
                return False
    return True


def console_url_or_none(value: Any) -> str | None:
    """Return the Hub's console address when it is a plain http(s) URL."""
    if not isinstance(value, str) or len(value) > MAX_ASSET_FIELD_LENGTH:
        return None
    value = value.strip()
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        return None
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    try:
        parsed.port
    except ValueError:
        return None
    return value
