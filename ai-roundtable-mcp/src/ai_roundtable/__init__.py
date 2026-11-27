"""AI Roundtable MCP — zero-dependency local multi-agent collaboration hub."""

from __future__ import annotations

__version__ = "0.1.0"


class RoundtableError(RuntimeError):
    """Domain error raised by AI Roundtable operations."""


class LockTimeoutError(RoundtableError):
    """Raised when a blocking cross-process state lock cannot be acquired in time."""
