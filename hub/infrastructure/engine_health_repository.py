"""Authenticated bounded facts in the original platform DB, no alternate queue."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from fleet_core.engine_health import (
    _BOOT,
    _DIGEST,
    MAX_CANDIDATES,
    MAX_REVISION,
    EngineAccountBinding,
    EngineAccountHealthV1,
    EngineHealthObservation,
    EngineHealthProposal,
    _family,
    _identity,
    _match,
    _time,
    parse_engine_account_health,
)
from hub.domain.capability import TargetBinding
from hub.platform.artifact_lock import artifact_snapshot_barrier

from . import engine_health_schema as schema
from .capability_repository import CapabilityRepository
from .engine_health_schema import EngineHealthStoreError
from .platform_db import node_credential_is_current

MAX_NODE_ACCOUNTS = 64
MAX_NODE_BOOTS = 1024
MAX_PINS = 10000
MAX_OBSERVATIONS = 65536
MAX_BOOTS = 100000


def _freeze(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'),
        allow_nan=False).encode('ascii')


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _stamp(value):
    # Python 3.10 compatibility; the strict wire parser checked the UTC value.
    return datetime.fromisoformat(value[:-1] + '+00:00')  # noqa: FURB162


@dataclass(frozen=True, slots=True)
class StoredEngineHealth:
    owner_id: str
    node_id: str
    credential_fingerprint: str
    hub_boot_id: str
    observation: EngineHealthObservation


@dataclass(frozen=True, slots=True)
class EngineHealthRoute:
    health: EngineHealthProposal
    account: EngineAccountBinding
    capability: TargetBinding
    admission_capacity: int

    def __post_init__(self):
        if (type(self.health) is not EngineHealthProposal or type(self.account) is not EngineAccountBinding
                or type(self.capability) is not TargetBinding
                or (self.health.node_id, self.health.family, self.health.account_ref) !=
                   (self.account.node_id, self.account.family, self.account.account_ref)
                or self.capability.node_id != self.health.node_id
                or type(self.admission_capacity) is not int
                or not 1 <= self.admission_capacity <= self.health.capacity):
            raise EngineHealthStoreError('invalid_engine_health_route')

    @property
    def snapshot(self):
        return _freeze({'health': asdict(self.health), 'account': asdict(self.account),
            'capability': json.loads(self.capability.snapshot), 'admission_capacity': self.admission_capacity})

    @classmethod
    def from_snapshot(cls, raw):
        try:
            value = json.loads(raw)
            if type(value) is not dict or set(value) != {'health', 'account', 'capability', 'admission_capacity'}:
                raise ValueError
            route = cls(EngineHealthProposal(**value['health']), EngineAccountBinding(**value['account']),
                TargetBinding.from_snapshot(_freeze(value['capability'])), value['admission_capacity'])
            if route.snapshot != raw:
                raise ValueError
            return route
        except (ValueError, TypeError, KeyError) as exc:
            raise EngineHealthStoreError('engine_health_binding_corrupt') from exc


class EngineHealthRepository:
    def __init__(self, capabilities: CapabilityRepository, *, boot_id: str):
        if type(capabilities) is not CapabilityRepository:
            raise EngineHealthStoreError('invalid_engine_health_authority')
        _match(_BOOT, boot_id)
        self.capabilities = capabilities
        self.boot_id = boot_id
        self.db_path = capabilities.workflows.db_path

    @staticmethod
    def _require_schema(connection):
        if not schema.inspect_optional_schema(connection):
            raise EngineHealthStoreError('engine_health_uninitialized')

    def _connect_readonly(self):
        connection = sqlite3.connect(self.db_path.as_uri() + '?mode=ro', uri=True, timeout=10,
            isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('PRAGMA query_only=ON')
        return connection

    @contextmanager
    def read(self):
        connection = None
        try:
            connection = self._connect_readonly()
            connection.execute('BEGIN')
            self._require_schema(connection)
            yield connection
        except sqlite3.Error as exc:
            raise EngineHealthStoreError('engine_health_unavailable') from exc
        finally:
            if connection is not None:
                connection.close()

    def validate_read(self):
        with self.read():
            return True

    def migrate(self, *, enabled=False, backup_root=None, artifact_root=None):
        if enabled is False:
            return False
        if enabled is not True:
            raise EngineHealthStoreError('invalid_engine_health_migration_gate')
        connection = self._connect_readonly()
        try:
            if schema.inspect_optional_schema(connection):
                return False
        finally:
            connection.close()
        if backup_root is None or artifact_root is None:
            raise EngineHealthStoreError('engine_health_backup_required')
        from .platform_backup import BackupError, PlatformBackupService
        # Match publication/GC/backup lock order: artifact barrier, then DB
        # writer. The backup reader sees pre-DDL committed state while the
        # original BEGIN IMMEDIATE prevents any backup/install writer gap.
        with (artifact_snapshot_barrier(Path(artifact_root)),
                self.capabilities.workflows.transaction() as connection):
            if schema.inspect_optional_schema(connection):
                return False
            try:
                PlatformBackupService()._create_backup_under_barrier(
                    self.db_path, Path(artifact_root), Path(backup_root))
            except (BackupError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
                raise EngineHealthStoreError('engine_health_backup_failed') from exc
            return schema.install(connection)

    @staticmethod
    def _decode(row):
        try:
            raw = bytes(row['snapshot'])
            if not 0 < len(raw) <= 4096 or _sha(raw) != row['digest']:
                raise ValueError
            value = parse_engine_account_health(json.loads(raw))
            if (_freeze(value.payload()) != raw or (value.family, value.account_ref, value.boot_id) !=
                    (row['family'], row['account_ref'], row['node_boot_id'])):
                raise ValueError
            _identity(row['owner_id'])
            _identity(row['node_id'])
            _match(_DIGEST, row['credential_fingerprint'])
            _match(_BOOT, row['hub_boot_id'])
            if type(row['report_revision']) is not int:
                raise ValueError
            observation = EngineHealthObservation(value, str(row['report_revision']), row['received_s'])
            return StoredEngineHealth(row['owner_id'], row['node_id'], row['credential_fingerprint'],
                row['hub_boot_id'], observation)
        except (ValueError, TypeError, KeyError) as exc:
            raise EngineHealthStoreError('engine_health_observation_corrupt') from exc

    def record(self, owner, node, health, *, credential_fingerprint, now):
        _identity(owner)
        _identity(node)
        _match(_DIGEST, credential_fingerprint)
        now = _time(now)
        if type(health) is not EngineAccountHealthV1:
            raise EngineHealthStoreError('invalid_engine_health_report')
        raw = _freeze(health.payload())
        if len(raw) > 4096:
            raise EngineHealthStoreError('engine_health_report_limit')
        with self.capabilities._transaction() as connection:
            self._require_schema(connection)
            if not node_credential_is_current(connection, owner=owner, node=node, fingerprint=credential_fingerprint):
                raise EngineHealthStoreError('credential_revoked')
            if connection.execute('SELECT 1 FROM capability_node_policies WHERE owner_id=? AND node_id=?',
                    (owner, node)).fetchone() is None:
                raise EngineHealthStoreError('node_unregistered')
            known = connection.execute('SELECT retired FROM engine_health_boots WHERE owner_id=? AND node_id=? AND boot_id=?',
                (owner, node, health.boot_id)).fetchone()
            if known is not None and known[0]:
                raise EngineHealthStoreError('engine_health_boot_retired')
            current = connection.execute('SELECT current_boot_id FROM engine_health_node_boots WHERE owner_id=? AND node_id=?',
                (owner, node)).fetchone()
            previous = connection.execute('SELECT * FROM engine_health_observations '
                'WHERE owner_id=? AND node_id=? AND family=? AND account_ref=?',
                (owner, node, health.family, health.account_ref)).fetchone()
            if previous is not None:
                saved = self._decode(previous)
                observation = saved.observation
                if now < observation.received_s:
                    raise EngineHealthStoreError('engine_health_receipt_regressed')
                if observation.health.boot_id == health.boot_id:
                    if _stamp(health.observed_at) < _stamp(observation.health.observed_at):
                        raise EngineHealthStoreError('engine_health_report_regressed')
                    if _stamp(health.observed_at) == _stamp(observation.health.observed_at):
                        if observation.health != health:
                            raise EngineHealthStoreError('engine_health_report_conflict')
                        if saved.credential_fingerprint == credential_fingerprint and saved.hub_boot_id == self.boot_id:
                            return saved
            else:
                if connection.execute('SELECT count(*) FROM engine_health_observations').fetchone()[0] >= MAX_OBSERVATIONS:
                    raise EngineHealthStoreError('engine_health_observation_limit')
                count = connection.execute('SELECT count(*) FROM engine_health_observations WHERE owner_id=? AND node_id=?',
                    (owner, node)).fetchone()[0]
                if count >= MAX_NODE_ACCOUNTS:
                    raise EngineHealthStoreError('engine_health_account_limit')
            if known is None:
                if connection.execute('SELECT count(*) FROM engine_health_boots').fetchone()[0] >= MAX_BOOTS:
                    raise EngineHealthStoreError('engine_health_boot_limit')
                if connection.execute('SELECT count(*) FROM engine_health_boots WHERE owner_id=? AND node_id=?',
                        (owner, node)).fetchone()[0] >= MAX_NODE_BOOTS:
                    raise EngineHealthStoreError('engine_health_boot_limit')
                connection.execute('INSERT INTO engine_health_boots VALUES(?,?,?,0)', (owner, node, health.boot_id))
            if current is not None and current[0] != health.boot_id:
                connection.execute('UPDATE engine_health_boots SET retired=1 WHERE owner_id=? AND node_id=? AND boot_id=?',
                    (owner, node, current[0]))
            connection.execute('INSERT INTO engine_health_node_boots VALUES(?,?,?) ON CONFLICT(owner_id,node_id) '
                'DO UPDATE SET current_boot_id=excluded.current_boot_id', (owner, node, health.boot_id))
            revision = connection.execute('SELECT report_sequence FROM engine_health_schema_meta WHERE singleton=1').fetchone()[0] + 1
            if revision > MAX_REVISION:
                raise EngineHealthStoreError('engine_health_revision_limit')
            connection.execute('UPDATE engine_health_schema_meta SET report_sequence=? WHERE singleton=1', (revision,))
            connection.execute('INSERT INTO engine_health_observations VALUES(?,?,?,?,?,?,?,?,?,?,?) '
                'ON CONFLICT(owner_id,node_id,family,account_ref) DO UPDATE SET '
                'credential_fingerprint=excluded.credential_fingerprint,node_boot_id=excluded.node_boot_id,'
                'hub_boot_id=excluded.hub_boot_id,report_revision=excluded.report_revision,snapshot=excluded.snapshot,'
                'digest=excluded.digest,received_s=excluded.received_s',
                (owner, node, health.family, health.account_ref, credential_fingerprint, health.boot_id, self.boot_id,
                 revision, raw, _sha(raw), now))
            return StoredEngineHealth(owner, node, credential_fingerprint, self.boot_id,
                EngineHealthObservation(health, str(revision), now))

    def _observations(self, connection, owner, nodes, family):
        _identity(owner)
        _family(family)
        if type(nodes) is not tuple or len(nodes) > MAX_CANDIDATES or len(set(nodes)) != len(nodes):
            raise EngineHealthStoreError('engine_health_candidate_limit')
        for node in nodes:
            _identity(node)
        placeholders = ','.join('?' for _ in nodes) or 'NULL'
        rows = connection.execute('SELECT * FROM engine_health_observations WHERE owner_id=? AND family=? '
            f'AND node_id IN ({placeholders}) ORDER BY node_id,account_ref LIMIT 257', (owner, family, *nodes)).fetchall()
        if len(rows) > MAX_CANDIDATES:
            raise EngineHealthStoreError('engine_health_candidate_limit')
        sequence = connection.execute('SELECT report_sequence FROM engine_health_schema_meta WHERE singleton=1').fetchone()[0]
        if any(row['report_revision'] > sequence for row in rows):
            raise EngineHealthStoreError('engine_health_observation_corrupt')
        return tuple(self._decode(row) for row in rows)

    def observations(self, owner, nodes, family):
        with self.read() as connection:
            return self._observations(connection, owner, nodes, family)

    def current_boot(self, connection, owner, node):
        row = connection.execute('SELECT b.current_boot_id,k.retired FROM engine_health_node_boots b '
            'JOIN engine_health_boots k ON k.owner_id=b.owner_id AND k.node_id=b.node_id AND k.boot_id=b.current_boot_id '
            'WHERE b.owner_id=? AND b.node_id=?', (owner, node)).fetchone()
        if row is None or row['retired'] != 0:
            raise EngineHealthStoreError('engine_health_boot_corrupt')
        return row['current_boot_id']

    def replay(self, connection, claim, step_key, generation):
        identity = (claim.owner_id, claim.workflow_id, step_key, generation)
        row = connection.execute('SELECT * FROM engine_health_step_bindings '
            'WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?', identity).fetchone()
        original = connection.execute('SELECT snapshot FROM capability_step_bindings '
            'WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?', identity).fetchone()
        if row is None:
            if original is not None:
                raise EngineHealthStoreError('engine_health_binding_missing')
            return None
        raw = bytes(row['snapshot'])
        if not 0 < len(raw) <= 8192 or _sha(raw) != row['digest'] or original is None:
            raise EngineHealthStoreError('engine_health_binding_corrupt')
        route = EngineHealthRoute.from_snapshot(raw)
        if ((route.account.owner_id, row['workspace_id'], route.health.node_id, route.health.family, route.health.account_ref) !=
                (claim.owner_id, claim.workspace_id, row['node_id'], row['family'], row['account_ref'])
                or route.capability.snapshot != bytes(original['snapshot'])):
            raise EngineHealthStoreError('engine_health_binding_corrupt')
        return route

    def _pin(self, connection, claim, step_key, generation, route):
        if connection.execute('SELECT count(*) FROM engine_health_step_bindings').fetchone()[0] >= MAX_PINS:
            raise EngineHealthStoreError('engine_health_binding_limit')
        raw = route.snapshot
        connection.execute('INSERT INTO engine_health_step_bindings VALUES(?,?,?,?,?,?,?,?,?,?)',
            (claim.owner_id, claim.workspace_id, claim.workflow_id, step_key, generation,
             route.health.node_id, route.health.family, route.health.account_ref, raw, _sha(raw)))

    @classmethod
    def validate_snapshot(cls, connection):
        """Bounded original-backup validation; no freshness or authority grants."""
        if not schema.inspect_optional_schema(connection):
            return
        for table in schema.DDL:
            if connection.execute(f'PRAGMA foreign_key_check({table})').fetchone() is not None:
                raise EngineHealthStoreError('engine_health_snapshot_corrupt')
        sequence = connection.execute('SELECT report_sequence FROM engine_health_schema_meta WHERE singleton=1').fetchone()[0]
        rows = connection.execute('SELECT * FROM engine_health_observations LIMIT ?', (MAX_OBSERVATIONS + 1,))
        for count, row in enumerate(rows, 1):
            if count > MAX_OBSERVATIONS or row['report_revision'] > sequence:
                raise EngineHealthStoreError('engine_health_observation_corrupt')
            cls._decode(row)
        for count, row in enumerate(connection.execute('SELECT * FROM engine_health_boots LIMIT ?', (MAX_BOOTS + 1,)), 1):
            if count > MAX_BOOTS or type(row['retired']) is not int or row['retired'] not in {0, 1}:
                raise EngineHealthStoreError('engine_health_boot_corrupt')
            try:
                _identity(row['owner_id'])
                _identity(row['node_id'])
                _match(_BOOT, row['boot_id'])
            except ValueError as exc:
                raise EngineHealthStoreError('engine_health_boot_corrupt') from exc
        if connection.execute('SELECT 1 FROM engine_health_node_boots b JOIN engine_health_boots k '
                'ON k.owner_id=b.owner_id AND k.node_id=b.node_id AND k.boot_id=b.current_boot_id '
                'WHERE k.retired<>0 LIMIT 1').fetchone() is not None:
            raise EngineHealthStoreError('engine_health_boot_corrupt')
        rows = connection.execute('SELECT h.*,b.snapshot AS capability_snapshot FROM engine_health_step_bindings h '
            'JOIN capability_step_bindings b USING(owner_id,workflow_id,step_key,generation) LIMIT ?', (MAX_PINS + 1,))
        for count, row in enumerate(rows, 1):
            if count > MAX_PINS:
                raise EngineHealthStoreError('engine_health_binding_limit')
            raw = bytes(row['snapshot'])
            if not 0 < len(raw) <= 8192 or _sha(raw) != row['digest']:
                raise EngineHealthStoreError('engine_health_binding_corrupt')
            route = EngineHealthRoute.from_snapshot(raw)
            if ((route.account.owner_id, route.health.node_id, route.health.family, route.health.account_ref) !=
                    (row['owner_id'], row['node_id'], row['family'], row['account_ref'])
                    or route.capability.snapshot != bytes(row['capability_snapshot'])):
                raise EngineHealthStoreError('engine_health_binding_corrupt')
