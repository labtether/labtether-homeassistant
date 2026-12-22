"""Errors the LabTether API client raises."""

from __future__ import annotations


class LabTetherApiError(Exception):
    """Exception for LabTether API errors."""


class HubCACertificateError(LabTetherApiError):
    """The configured Hub CA certificate could not be used."""


class LabTetherAuthError(LabTetherApiError):
    """The Hub rejected the API key."""


class LabTetherPermissionError(LabTetherApiError):
    """The Hub accepted the API key but refused the request (missing scope)."""


class LabTetherHubError(LabTetherApiError):
    """The Hub answered with an error; the message is the Hub's own text."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class LabTetherTLSError(LabTetherApiError):
    """The Hub's certificate is not trusted."""


class LabTetherNoAnswerError(LabTetherApiError):
    """Nothing accepted the connection at the Hub's address."""


class LabTetherTimeoutError(LabTetherApiError):
    """The Hub accepted the connection but did not answer in time."""


class LabTetherResponseError(LabTetherApiError):
    """The answer is not the JSON a Hub sends."""


class LabTetherNotHubError(LabTetherApiError):
    """Something other than a LabTether hub answered at this address."""
