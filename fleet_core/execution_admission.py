"""Versioned, bounded scheduling hints; never account authorization."""
from __future__ import annotations

from dataclasses import dataclass
import re

_ACCOUNT = re.compile(r'pa_[0-9a-f]{32}\Z')


@dataclass(frozen=True)
class ExecutionAvailability:
    limit: int
    active: int
    busy_accounts: tuple[str, ...]
    native_default_busy: bool
    exclusive_busy: bool

    def __post_init__(self) -> None:
        if (type(self.limit) is not int or not 1 <= self.limit <= 8
                or type(self.active) is not int or not 0 <= self.active <= self.limit
                or type(self.busy_accounts) is not tuple or len(self.busy_accounts) > 8
                or any(not isinstance(value, str) or not _ACCOUNT.fullmatch(value)
                       for value in self.busy_accounts)
                or len(set(self.busy_accounts)) != len(self.busy_accounts)
                or type(self.native_default_busy) is not bool or type(self.exclusive_busy) is not bool
                or len(self.busy_accounts) + self.native_default_busy + self.exclusive_busy != self.active
                or self.exclusive_busy and self.active != 1):
            raise ValueError('invalid_execution_admission')

    @property
    def available(self) -> int:
        return 0 if self.exclusive_busy else self.limit - self.active

    @classmethod
    def from_wire(cls, value: object) -> ExecutionAvailability:
        if (not isinstance(value, dict) or set(value) != {'schema', 'limit', 'active',
                'busy_accounts', 'native_default_busy', 'exclusive_busy'}
                or type(value['schema']) is not int or value['schema'] != 1
                or not isinstance(value['busy_accounts'], list)):
            raise ValueError('invalid_execution_admission')
        return cls(value['limit'], value['active'], tuple(value['busy_accounts']),
                   value['native_default_busy'], value['exclusive_busy'])

    def to_wire(self) -> dict[str, object]:
        return {'schema': 1, 'limit': self.limit, 'active': self.active,
                'busy_accounts': list(self.busy_accounts),
                'native_default_busy': self.native_default_busy, 'exclusive_busy': self.exclusive_busy}
