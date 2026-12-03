"""Bounded shared session and transcript errors."""
from __future__ import annotations


class TranscriptError(RuntimeError):
    """A stable transcript error code without paths, content or exception text."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)

    def __str__(self) -> str:
        return self.code
