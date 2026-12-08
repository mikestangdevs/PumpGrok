"""Errors for the paper data path."""

from __future__ import annotations


class LiveRefused(RuntimeError):
    """Raised when a call would leave the public market-data allowlist."""


class DataError(RuntimeError):
    """Raised when a public response is missing or unusable."""
