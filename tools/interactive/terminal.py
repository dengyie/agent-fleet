"""Platform-neutral terminal session contract."""
from __future__ import annotations

from typing import Mapping, Protocol, Sequence
from pathlib import Path


class TerminalError(RuntimeError):
    """Stable terminal failure with a bounded code."""

    def __init__(self, code: str, detail: str = ""):
        self.code = str(code)[:64]
        self.detail = str(detail)[:200]
        super().__init__(self.code)


class TerminalSession(Protocol):
    def spawn(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str], *, size: tuple[int, int]): ...
    def pump(self) -> int: ...
    def resize(self, size: tuple[int, int]) -> None: ...
    def interrupt(self) -> None: ...
    def terminate(self) -> None: ...
    def close(self) -> int: ...
