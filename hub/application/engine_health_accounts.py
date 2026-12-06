"""Explicit AGY account authority over the existing Supervisor account fence.

Node health reports supply no mapping or ready grant. The read path uses only
metadata and the original provider service; admission holds commands.db before
the caller acquires its original platform writer.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from types import MappingProxyType

from fleet_core.engine_health import (
    MAX_CANDIDATES,
    MAX_REVISION,
    EngineAccountBinding,
    EngineHealthError,
    _digest,
    _identity,
)
from fleet_core.provider_accounts import account_id
from hub.application.errors import ApplicationError
from hub.application.provider_account_service import ProviderAccountService
from hub.infrastructure.engine_health_schema import EngineHealthStoreError
from hub.infrastructure.provider_account_repository import ProviderAccountRepository


@dataclass(frozen=True, slots=True)
class EngineProviderAccountMapping:
    """Trusted registration; platform nodes and runner machines are distinct."""
    owner_id: str
    node_id: str
    family: str
    machine_id: str
    account_id: str

    def __post_init__(self):
        try:
            _identity(self.owner_id)
            _identity(self.node_id)
            if type(self.family) is not str or self.family != 'agy':
                raise ValueError
            ProviderAccountService._machine(self.machine_id)
            account_id(self.account_id)
        except (EngineHealthError, ApplicationError, TypeError, ValueError):
            raise EngineHealthStoreError('invalid_engine_account_mapping') from None

    @property
    def key(self):
        return self.owner_id, self.node_id, self.family, self.account_id


def _binding(target, revision):
    return EngineAccountBinding(target.owner_id, target.node_id, target.family, target.account_id,
        str(revision), _digest({'schema_version': 1, 'owner_id': target.owner_id,
            'node_id': target.node_id, 'family': target.family, 'machine_id': target.machine_id,
            'account_id': target.account_id, 'revision': revision, 'state': 'ready', 'enabled': True}))


class _AccountAdmissionAborted(Exception):
    """Rollback the provider scope without reinterpreting a caller's error."""


class EngineProviderAccountAuthority:
    def __init__(self, service=None, *, mappings=()):
        if (service is not None and (type(service) is not ProviderAccountService
                or type(service.repository) is not ProviderAccountRepository)):
            raise EngineHealthStoreError('invalid_engine_account_authority')
        if (type(mappings) is not tuple or len(mappings) > MAX_CANDIDATES
                or any(type(target) is not EngineProviderAccountMapping for target in mappings)
                or len({target.key for target in mappings}) != len(mappings)):
            raise EngineHealthStoreError('invalid_engine_account_mapping')
        self.service = service
        self._mappings = MappingProxyType({target.key: target for target in mappings})

    def _authorized(self, target):
        service = self.service
        if service is None or not callable(service.authorize) or not service.authorize(target.owner_id):
            return False
        service._supported(target.machine_id)
        return True

    def _revision_readonly(self, target):
        """The original readonly grant omits revision; supplement metadata only.

        This second snapshot is a proposal, never admission. The exact revision
        is checked under the original provider writer before any platform write.
        """
        path = self.service.repository.db_path
        if path.is_symlink() or not path.is_file():
            raise EngineHealthStoreError('engine_account_unavailable')
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True,
                isolation_level=None, timeout=1)) as connection:
            connection.execute('PRAGMA query_only=ON')
            connection.execute('BEGIN')
            marker = connection.execute("SELECT value FROM supervisor_meta WHERE key='provider_accounts_schema'").fetchone()
            if marker is None or marker[0] != '1':
                raise EngineHealthStoreError('engine_account_unavailable')
            rows = connection.execute('SELECT account_id,owner_id,machine,provider,revision,state,enabled '
                'FROM provider_accounts WHERE account_id=? AND owner_id=? AND machine=? LIMIT 2',
                (target.account_id, target.owner_id, target.machine_id)).fetchall()
            if len(rows) != 1:
                return None
            identifier, owner, machine, provider, revision, state, enabled = rows[0]
            if ((identifier, owner, machine, provider) !=
                    (target.account_id, target.owner_id, target.machine_id, 'agy')
                    or type(revision) is not int or not 1 <= revision <= MAX_REVISION
                    or type(enabled) is not int or enabled != 1 or state != 'ready'):
                return None
            return revision

    def read_ready(self, owner, node, family, account_ref):
        target = self._mappings.get((owner, node, family, account_ref))
        if target is None or self.service is None:
            return None
        try:
            if not self._authorized(target):
                return None
            self.service.assert_ready_readonly(target.account_id, target.machine_id, target.owner_id)
            revision = self._revision_readonly(target)
            return None if revision is None else _binding(target, revision)
        except ApplicationError as exc:
            if exc.status in {400, 403, 404, 409}:
                return None
            raise EngineHealthStoreError('engine_account_unavailable') from None
        except (sqlite3.Error, OSError, TypeError, ValueError):
            raise EngineHealthStoreError('engine_account_unavailable') from None

    @contextmanager
    def admission(self, binding):
        if type(binding) is not EngineAccountBinding:
            raise EngineHealthStoreError('engine_account_changed')
        target = self._mappings.get((binding.owner_id, binding.node_id, binding.family, binding.account_ref))
        revision = int(binding.revision)
        if target is None or self.service is None or _binding(target, revision) != binding:
            raise EngineHealthStoreError('engine_account_changed')
        try:
            if not self._authorized(target):
                raise EngineHealthStoreError('engine_account_changed')
            scope = self.service.task_admission(target.account_id, target.machine_id, target.owner_id,
                expected_revision=revision)
            proof = scope.__enter__()
        except ApplicationError as exc:
            code = 'engine_account_changed' if exc.status in {400, 403, 404, 409} else 'engine_account_unavailable'
            raise EngineHealthStoreError(code) from None
        active = True

        def current():
            if not active:
                return None
            try:
                return binding if self._authorized(target) else None
            except (ApplicationError, OSError, sqlite3.Error, TypeError, ValueError):
                return None

        try:
            if dict(proof) != {'account_id': target.account_id, 'owner_id': target.owner_id,
                    'machine': target.machine_id, 'revision': revision}:
                raise EngineHealthStoreError('engine_account_changed')
            yield current
        except BaseException:
            # ProviderAccountService translates ProviderAccountStoreError from
            # its scope. A private rollback marker preserves even that exact
            # downstream exception while the original fence releases normally.
            aborted = _AccountAdmissionAborted()
            scope.__exit__(_AccountAdmissionAborted, aborted, None)
            raise
        else:
            try:
                scope.__exit__(None, None, None)
            except ApplicationError:
                raise EngineHealthStoreError('engine_account_unavailable') from None
        finally:
            active = False
