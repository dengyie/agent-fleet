"""Compatibility exports for the shared SQLite connection factory."""
import sqlite3
from fleet_core.sqlite import (
    DEFAULT_ISOLATION,
    connect,
    is_locked_error,
)

__all__ = ["DEFAULT_ISOLATION", "connect", "is_locked_error", "sqlite3"]
