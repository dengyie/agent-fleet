"""Small core-side contract for retained sandbox roots and controllers."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RootIdentity:
    canonical_root: str
    lineage_digest: str

    def __post_init__(self) -> None:
        if (type(self.canonical_root) is not str or not self.canonical_root.startswith("/")
                or self.canonical_root == "/" or "\x00" in self.canonical_root
                or type(self.lineage_digest) is not str or len(self.lineage_digest) != 64
                or any(char not in "0123456789abcdef" for char in self.lineage_digest)):
            raise ValueError("invalid_sandbox_root_identity")


class RetainedSandboxRootContract(Protocol):
    @property
    def identity(self) -> RootIdentity: ...

    def fileno(self) -> int: ...

    def assert_current(self) -> None: ...


class SandboxControllerContract(Protocol):
    def fileno(self) -> int: ...

    def observe(self) -> object: ...

    def execute(self) -> object: ...

    def stop(self) -> None: ...

    def confirm_closed(self) -> object: ...

    def release(self) -> None: ...


__all__ = ["RetainedSandboxRootContract", "RootIdentity", "SandboxControllerContract"]
