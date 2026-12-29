"""Bounded HTTP response helpers shared by the LabTether API client."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from aiohttp import ClientError

from .errors import LabTetherResponseError

MAX_API_RESPONSE_BYTES = 8 * 1024 * 1024
API_RESPONSE_CHUNK_BYTES = 64 * 1024
HUB_ERROR_BODY_BYTES = 4096
HUB_ERROR_TEXT_CHARS = 200


async def read_bounded_json(resp, *, expected_type: type = dict) -> Any:
    """Read one bounded JSON value matching expected_type from a response."""
    content_length = resp.content_length
    if content_length is not None and content_length > MAX_API_RESPONSE_BYTES:
        raise LabTetherResponseError("API response is too large")
    if resp.content_type != "application/json":
        raise LabTetherResponseError("API returned a non-JSON response")

    body = bytearray()
    while len(body) <= MAX_API_RESPONSE_BYTES:
        chunk = await resp.content.read(
            min(API_RESPONSE_CHUNK_BYTES, MAX_API_RESPONSE_BYTES + 1 - len(body))
        )
        if not chunk:
            break
        body.extend(chunk)
    if len(body) > MAX_API_RESPONSE_BYTES:
        raise LabTetherResponseError("API response is too large")

    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as err:
        raise LabTetherResponseError("API returned invalid JSON") from err
    if not isinstance(payload, expected_type):
        kind = "list" if expected_type is list else "object"
        raise LabTetherResponseError(f"API returned an invalid response {kind}")
    return payload


async def hub_error_text(resp) -> str:
    """Return the Hub's error message, or a plain line without a status code."""
    try:
        if resp.content_type == "application/json":
            payload = json.loads(await resp.content.read(HUB_ERROR_BODY_BYTES))
            message = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(message, str):
                message = " ".join(message.split())[:HUB_ERROR_TEXT_CHARS]
                if message and message.isprintable():
                    return message[:1].upper() + message[1:]
    except (ClientError, asyncio.TimeoutError, ValueError):
        pass
    if resp.status >= 500:
        return "The hub had an internal error"
    return "The hub refused the request"
