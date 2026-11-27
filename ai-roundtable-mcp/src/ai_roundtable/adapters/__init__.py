"""Pluggable platform wakeup adapters for AI Roundtable."""

from __future__ import annotations

from ai_roundtable import core
from ai_roundtable.adapters.antigravity import notify_antigravity_targets
from ai_roundtable.adapters.codex import notify_codex_targets
from ai_roundtable.adapters.hermes import notify_hermes_targets

_REGISTERED = False


def register_default_adapters() -> None:
    global _REGISTERED
    if _REGISTERED:
        return
    core.register_delivery_hook(notify_antigravity_targets)
    core.register_delivery_hook(notify_hermes_targets)
    core.register_delivery_hook(notify_codex_targets)
    _REGISTERED = True
