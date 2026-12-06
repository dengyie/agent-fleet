"""Inbox persistence is bounded, owner scoped and never infers resolution."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import sqlite3

import pytest

from hub.domain.workbench_inbox import InboxError, InboxObservationPage, InboxResolution
from hub.infrastructure.platform_db import PlatformRepository, PlatformRepositoryError
from hub.infrastructure.platform_backup import PlatformBackupService
from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository, inspect_inbox_schema
from test_workbench_inbox import OWNER, OTHER, STAMP, occurrence


def database(tmp_path):
    path = tmp_path / 'platform.db'
    platform = PlatformRepository(path)
    platform.init()
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    return path, artifacts


@pytest.fixture
def repo(tmp_path):
    path, artifacts = database(tmp_path)
    value = WorkbenchInboxRepository(path, clock=lambda: 1796173200)
    value.migrate(enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'backup')
    return value


def envelope(*rows, resolutions=(), status='ok', cursor=None, watermark='sweep-1'):
    return InboxObservationPage(tuple(rows), tuple(resolutions), cursor, watermark, status,
                                'source_partial' if status != 'ok' else None)


def reconcile(repo, *rows, resolutions=(), status='ok', actor=OWNER, kind='platform', **kwargs):
    state = repo.projection_state(actor, kind)
    return repo.reconcile_page(actor, kind, envelope(*rows, resolutions=resolutions, status=status, **kwargs),
                                expected_scan_revision=state['revision'])


def test_constructor_and_default_off_never_create_database_or_directory(tmp_path):
    path = tmp_path / 'absent' / 'platform.db'
    repo = WorkbenchInboxRepository(path)
    assert not path.parent.exists()
    with pytest.raises(InboxError, match='inbox_migration_disabled'):
        repo.migrate(artifact_root=tmp_path / 'artifacts', backup_root=tmp_path / 'backup')
    assert not path.parent.exists() and not (tmp_path / 'backup').exists()
    with pytest.raises(InboxError):
        repo.page(OWNER)
    assert not path.parent.exists()


def test_explicit_migration_preserves_global_version_and_whole_backup_unit(tmp_path):
    path, artifacts = database(tmp_path)
    repo = WorkbenchInboxRepository(path)
    before = path.read_bytes()
    assert repo.migrate(enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'backup') is True
    backup = tmp_path / 'backup'
    assert PlatformBackupService().inspect_backup(backup)['platform_schema_version'] == 3
    with sqlite3.connect(backup / 'platform.db') as connection:
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='workbench_inbox_items'").fetchone()
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == '3'
        assert inspect_inbox_schema(connection) is True
        assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
    PlatformRepository(path).init()
    with sqlite3.connect(path) as connection:
        assert inspect_inbox_schema(connection) is True
    assert path.read_bytes() != before
    restored = tmp_path / 'restored'
    PlatformBackupService().restore_backup(backup, restored)
    with sqlite3.connect(restored / 'platform.db') as connection:
        assert not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='workbench_inbox_items'"
        ).fetchone()
    assert repo.migrate(enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'unused') is False
    assert not (tmp_path / 'unused').exists()


@pytest.mark.parametrize('damage', [
    'DROP INDEX idx_workbench_inbox_owner_cursor',
    'DROP TABLE workbench_inbox_read_receipts',
    'UPDATE workbench_inbox_schema_meta SET minimum_reader_version=2',
    'ALTER TABLE workbench_inbox_items ADD COLUMN private_body TEXT',
    'CREATE TRIGGER inbox_hostile AFTER INSERT ON workbench_inbox_items BEGIN SELECT 1; END',
])
def test_malformed_partial_and_future_schema_fail_without_repair(repo, tmp_path, damage):
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute(damage)
    before = Path(repo.db_path).read_bytes()
    with pytest.raises(InboxError, match='inbox_schema_unsupported'):
        repo.migrate(enabled=True, artifact_root=tmp_path / 'artifacts', backup_root=tmp_path / 'bad-backup')
    assert Path(repo.db_path).read_bytes() == before
    assert not (tmp_path / 'bad-backup').exists()
    with pytest.raises(InboxError):
        repo.page(OWNER)


def test_interrupted_ddl_rolls_back_and_prebackup_is_retained(tmp_path, monkeypatch):
    path, artifacts = database(tmp_path)
    repo = WorkbenchInboxRepository(path)
    before = path.read_bytes()
    def interrupted(connection):
        connection.execute('CREATE TABLE workbench_inbox_items(bad TEXT)')
        raise sqlite3.OperationalError('INJECTED_PRIVATE_ERROR')
    monkeypatch.setattr(repo, '_apply_schema', interrupted)
    with pytest.raises(InboxError, match='inbox_store_unavailable') as error:
        repo.migrate(enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'backup')
    assert 'INJECTED' not in str(error.value)
    assert path.read_bytes() == before
    assert PlatformBackupService().inspect_backup(tmp_path / 'backup')['platform_schema_version'] == 3


def test_occurrence_upsert_keeps_cursor_read_and_resolution_across_revision_noise(repo):
    first = occurrence()
    reconcile(repo, first)
    row = repo.page(OWNER)['items'][0]
    read = repo.mark_read(OWNER, row.item_id, 'read-once', now=STAMP)
    reconcile(repo, replace(first, source_revision='transition-9', occurred_at='2026-12-02T02:00:00Z'))
    current = repo.get(OWNER, row.item_id)
    assert current.inbox_cursor == row.inbox_cursor and current.item_id == row.item_id
    assert current.read_at == read.read_at == STAMP
    assert current.occurrence.occurred_at == STAMP and current.resolved_at is None
    assert current.occurrence.source_revision == 'transition-9'
    assert len(repo.page(OWNER)['items']) == 1
    with pytest.raises(InboxError, match='inbox_occurrence_conflict'):
        reconcile(repo, replace(first, evidence_digest='b' * 64))


def test_only_exact_explicit_resolution_resolves_and_partial_or_missing_does_not(repo):
    reconcile(repo, occurrence())
    row = repo.page(OWNER)['items'][0]
    reconcile(repo, status='partial')
    assert repo.get(OWNER, row.item_id).resolved_at is None
    reconcile(repo)  # Absence in an otherwise successful page is not proof.
    assert repo.get(OWNER, row.item_id).resolved_at is None
    wrong = InboxResolution('platform', 'run-other', 'attempt-1:transition-7',
                            'platform_failed', 'state_transition', 'transition-8', 'a' * 64)
    reconcile(repo, resolutions=(wrong,))
    assert repo.get(OWNER, row.item_id).resolved_at is None
    mismatch = replace(wrong, source_id='run-private', evidence_digest='b' * 64)
    with pytest.raises(InboxError, match='inbox_resolution_conflict'):
        reconcile(repo, resolutions=(mismatch,))
    resolution = replace(mismatch, evidence_digest='a' * 64)
    reconcile(repo, resolutions=(resolution,))
    resolved = repo.get(OWNER, row.item_id)
    assert resolved.resolved_at is not None and resolved.read_at is None
    reconcile(repo, occurrence(), status='partial')
    assert repo.get(OWNER, row.item_id).resolved_at == resolved.resolved_at


def test_owner_isolation_and_read_idempotency_conflict_do_not_resolve(repo):
    reconcile(repo, occurrence())
    reconcile(repo, occurrence(source_id='run-2'))
    one, two = repo.page(OWNER)['items']
    assert repo.page(OTHER)['items'] == ()
    for operation in (lambda: repo.get(OTHER, one.item_id),
                      lambda: repo.mark_read(OTHER, one.item_id, 'read-once', now=STAMP)):
        with pytest.raises(InboxError, match='inbox_item_not_found'):
            operation()
    first = repo.mark_read(OWNER, one.item_id, 'read-once', now=STAMP)
    assert repo.mark_read(OWNER, one.item_id, 'read-once', now='2026-12-02T02:00:00Z') == first
    with pytest.raises(InboxError, match='idempotency_conflict'):
        repo.mark_read(OWNER, two.item_id, 'read-once', now=STAMP)
    assert repo.get(OWNER, two.item_id).read_at is None
    assert repo.get(OWNER, one.item_id).resolved_at is None
    with sqlite3.connect(repo.db_path) as connection:
        assert connection.execute('SELECT count(*) FROM workbench_inbox_read_receipts').fetchone()[0] == 1
        assert 'read-once' not in repr(connection.execute('SELECT * FROM workbench_inbox_read_receipts').fetchall())


def test_same_request_concurrent_read_updates_once(repo):
    reconcile(repo, occurrence())
    item = repo.page(OWNER)['items'][0]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: repo.mark_read(OWNER, item.item_id, 'concurrent', now=STAMP), range(8)))
    assert all(value == results[0] for value in results)
    with sqlite3.connect(repo.db_path) as connection:
        assert connection.execute('SELECT count(*) FROM workbench_inbox_read_receipts').fetchone()[0] == 1


def test_scan_cas_owner_kind_and_page_envelope_are_atomic(repo):
    reconcile(repo, occurrence(), cursor='scan-1', watermark='watermark-1')
    state = repo.projection_state(OWNER, 'platform')
    assert state['revision'] == 1 and state['scan_cursor'] == 'scan-1'
    with pytest.raises(InboxError, match='inbox_scan_conflict'):
        repo.reconcile_page(OWNER, 'platform', envelope(occurrence(source_id='late-old')), expected_scan_revision=0)
    assert len(repo.page(OWNER)['items']) == 1
    assert repo.projection_state(OWNER, 'platform') == state
    for actor, kind, row in ((OWNER, 'platform', occurrence(owner_id=OTHER)),
                             (OWNER, 'native', occurrence())):
        with pytest.raises(InboxError):
            repo.reconcile_page(actor, kind, envelope(row))
    reconcile(repo, status='unavailable', watermark='watermark-2')
    later = repo.projection_state(OWNER, 'platform')
    assert later['source_status'] == 'unavailable'
    assert later['last_success_at'] == state['last_success_at']


def test_immutable_seek_has_no_duplicate_or_new_insert_and_indexed_budget(repo):
    for base in range(0, 200, 32):
        reconcile(repo, *(occurrence(source_id=f'run-{n}') for n in range(base, min(200, base + 32))))
    first = repo.page(OWNER, limit=17)
    reconcile(repo, occurrence(source_id='after-snapshot'))
    seen = {row.item_id for row in first['items']}
    current = first
    while current['next_before_cursor'] is not None:
        current = repo.page(OWNER, limit=17, snapshot_cursor=first['snapshot_cursor'],
                            before_cursor=current['next_before_cursor'])
        ids = {row.item_id for row in current['items']}
        assert not ids.intersection(seen)
        seen.update(ids)
        assert len(current['items']) <= 17 and len(seen) <= 200
    assert len(seen) == 200
    with sqlite3.connect(repo.db_path) as connection:
        plan = connection.execute('EXPLAIN QUERY PLAN SELECT inbox_cursor FROM workbench_inbox_items '
            'WHERE owner_id=? AND inbox_cursor<=? AND inbox_cursor<? ORDER BY inbox_cursor DESC LIMIT 17',
            (OWNER, 201, 180)).fetchall()
    assert any('idx_workbench_inbox_owner_cursor' in str(row) for row in plan)
    for limit in (True, 0, 101, '17'):
        with pytest.raises(InboxError):
            repo.page(OWNER, limit=limit)


def test_replaying_identical_resolution_evidence_is_idempotent(repo):
    reconcile(repo, occurrence())
    row = repo.page(OWNER)['items'][0]
    resolution = InboxResolution('platform', 'run-private', 'attempt-1:transition-7',
                                'platform_failed', 'state_transition', 'transition-8', 'a' * 64)
    reconcile(repo, resolutions=(resolution,))
    resolved = repo.get(OWNER, row.item_id)

    # The exact same source evidence may be observed again after a restart or
    # overlapping scan; replay must preserve the first resolution timestamp.
    reconcile(repo, resolutions=(resolution,))

    assert repo.get(OWNER, row.item_id) == resolved
    conflicting = replace(resolution, evidence_kind='terminal_resolution')
    with pytest.raises(InboxError, match='inbox_resolution_conflict'):
        reconcile(repo, resolutions=(conflicting,))
    assert repo.get(OWNER, row.item_id) == resolved


@pytest.mark.parametrize('object_sql', [
    'CREATE TABLE workbench_inbox_future(private TEXT)',
    'CREATE INDEX idx_workbench_inbox_future ON runs(owner_id)',
    'CREATE VIEW workbench_inbox_private AS SELECT owner_id FROM runs',
])
def test_unrecognized_inbox_namespace_is_not_a_missing_schema(tmp_path, object_sql):
    path, artifacts = database(tmp_path)
    with sqlite3.connect(path) as connection:
        connection.execute(object_sql)
    before = path.read_bytes()
    value = WorkbenchInboxRepository(path)
    with pytest.raises(InboxError, match='inbox_schema_unsupported'):
        value.migrate(enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'backup')
    assert path.read_bytes() == before
    assert not (tmp_path / 'backup').exists()


def test_platform_startup_rejects_partial_inbox_namespace_before_baseline_ddl(tmp_path):
    path = tmp_path / 'platform.db'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE workbench_inbox_private(data TEXT)')

    with pytest.raises(PlatformRepositoryError, match='inbox_schema_unsupported'):
        PlatformRepository(path).init()

    with sqlite3.connect(path) as connection:
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        assert tables == {'workbench_inbox_private'}
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='meta'"
        ).fetchone() is None


def test_platform_startup_rechecks_inbox_after_writer_admission_before_any_ddl(tmp_path, monkeypatch):
    path = tmp_path / 'platform.db'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE sentinel(value TEXT)')
    platform = PlatformRepository(path)
    original_connect = platform._connect
    raced = []

    class ConcurrentSchemaWriter:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *args):
            if sql == 'BEGIN IMMEDIATE' and not raced:
                # A distinct SQLite connection commits after the reader's
                # preflight and immediately before writer admission.
                with sqlite3.connect(path) as writer:
                    writer.execute('CREATE TABLE workbench_inbox_future(private TEXT)')
                raced.append(True)
            return self.connection.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(platform, '_connect', lambda: ConcurrentSchemaWriter(original_connect()))
    with pytest.raises(PlatformRepositoryError, match='inbox_schema_unsupported'):
        platform.init()
    assert raced == [True]
    with sqlite3.connect(path) as connection:
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    assert tables == {'sentinel', 'workbench_inbox_future'}


def test_migration_rechecks_after_backup_and_preserves_the_independent_restore_point(tmp_path, monkeypatch):
    path, artifacts = database(tmp_path)
    repo = WorkbenchInboxRepository(path)
    backup = tmp_path / 'backup'
    original_backup = PlatformBackupService.create_backup

    def race_after_backup(self, *args, **kwargs):
        result = original_backup(self, *args, **kwargs)
        with sqlite3.connect(path) as writer:
            writer.execute('CREATE TABLE workbench_inbox_future(private TEXT)')
        return result

    monkeypatch.setattr(PlatformBackupService, 'create_backup', race_after_backup)
    with pytest.raises(InboxError, match='inbox_schema_unsupported'):
        repo.migrate(enabled=True, artifact_root=artifacts, backup_root=backup)
    with sqlite3.connect(path) as connection:
        names = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE name GLOB 'workbench_inbox_*'")}
    assert names == {'workbench_inbox_future'}
    assert PlatformBackupService().inspect_backup(backup)['platform_schema_version'] == 3
    with sqlite3.connect(backup / 'platform.db') as connection:
        assert not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name GLOB 'workbench_inbox_*'").fetchall()
