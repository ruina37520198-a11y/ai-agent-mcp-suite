"""Zero-dependency local MCP server, code graph, tiered FTS5 search, and staged commit guard."""
from __future__ import annotations

from pathlib import Path

__version__ = "0.8.0"
INDEX_SCHEMA_VERSION = "11"
DEFAULT_CONFIG_NAME = ".project-brain.json"
LOCAL_CONFIG_NAME = ".project-brain.local.json"
DEFAULT_DB_REL = ".project-brain/brain.db"
PACKAGE_DIR = Path(__file__).resolve().parent
PRESETS_DIR = PACKAGE_DIR / "presets"


class BrainError(ValueError):
    """Domain validation error raised by Project Brain."""
