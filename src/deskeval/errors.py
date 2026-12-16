"""Errors a caller can report without touching a ledger."""

from __future__ import annotations


class LedgerError(Exception):
    """The file exists but is not a readable paper ledger of the expected shape."""
