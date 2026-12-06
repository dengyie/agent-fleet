"""Installed notifications remain a reader obligation with every gate off."""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.infrastructure.notification_schema import install
from hub.infrastructure.platform_db import PlatformRepository, PlatformRepositoryError
from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository


def _installed(tmp_path):
    path = tmp_path / "platform.db"
    PlatformRepository(path).init()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    with sqlite3.connect(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        # Install the pre-existing inbox declarations directly.  This fixture
        # isolates the notification reader obligation; inbox migration and its
        # backup protocol are covered by the dedicated migration suite.
        WorkbenchInboxRepository._base_schema(connection)
        WorkbenchInboxRepository._apply_schema(connection)
        install(connection)
    return path


def _snapshot(path):
    with closing(sqlite3.connect(path)) as connection:
        return tuple(connection.iterdump())


@pytest.mark.parametrize("change", ["future", "partial", "index", "trigger"])
def test_platform_init_rejects_drifted_notification_ledger_before_any_write(tmp_path, change):
    path = _installed(tmp_path)
    with sqlite3.connect(path) as connection:
        if change == "future":
            connection.execute("UPDATE notification_schema_meta SET schema_version=2")
        elif change == "partial":
            connection.execute("DROP TABLE notification_projection_state")
        elif change == "index":
            connection.execute("DROP INDEX idx_notification_due")
        else:
            connection.execute("CREATE TRIGGER unexpected_notification AFTER INSERT "
                "ON notification_devices BEGIN SELECT 1; END")
    before = _snapshot(path)
    with pytest.raises(PlatformRepositoryError, match="notification_schema_unsupported"):
        PlatformRepository(path).init()
    assert _snapshot(path) == before


@pytest.mark.parametrize("declaration", [
    "CREATE TABLE notification_orphan(value TEXT)",
    "CREATE INDEX idx_notification_orphan ON meta(value)",
    "CREATE INDEX IDX_NOTIFICATION_ORPHAN ON meta(value)",
    "CREATE TABLE NOTIFICATION_ORPHAN(value TEXT)",
])
def test_orphan_notification_object_cannot_be_hidden_by_all_off_configuration(tmp_path, declaration):
    path = tmp_path / "platform.db"
    PlatformRepository(path).init()
    with sqlite3.connect(path) as connection:
        connection.execute(declaration)
    before = _snapshot(path)
    with pytest.raises(PlatformRepositoryError, match="notification_schema_unsupported"):
        PlatformRepository(path).init()
    assert _snapshot(path) == before


def test_platform_init_rechecks_notification_drift_under_original_writer_lock(tmp_path, monkeypatch):
    path = _installed(tmp_path)
    original = PlatformRepository._inspect_reader_schemas
    calls = []
    drifted = []

    def inspect(connection):
        calls.append(connection.in_transaction)
        original(connection)
        if len(calls) == 1:
            with sqlite3.connect(path) as competing_writer:
                competing_writer.execute(
                    "UPDATE notification_schema_meta SET minimum_reader_version=2"
                )
            drifted.extend(_snapshot(path))

    monkeypatch.setattr(PlatformRepository, "_inspect_reader_schemas", staticmethod(inspect))
    with pytest.raises(PlatformRepositoryError, match="notification_schema_unsupported"):
        PlatformRepository(path).init()
    assert calls == [False, True]
    assert _snapshot(path) == tuple(drifted)


def test_notification_preflight_reads_only_and_leaves_original_transaction_untouched(tmp_path):
    path = _installed(tmp_path)
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        trace = []
        connection.set_trace_callback(trace.append)
        before = connection.total_changes
        PlatformRepository._inspect_reader_schemas(connection)
        assert connection.total_changes == before
        assert connection.in_transaction
        assert connection.row_factory is sqlite3.Row
        assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
        assert any("notification_schema_meta" in sql for sql in trace)


def test_real_root_validates_installed_notifications_while_gates_stay_off(tmp_path, monkeypatch):
    path = _installed(tmp_path)
    import hub.composition.notifications as composition
    from hub.infrastructure.notification_repository import NotificationRepository

    monkeypatch.setattr(composition, "load_encryption_key", lambda *_: pytest.fail("notification key read"))
    monkeypatch.setattr(NotificationRepository, "__init__", lambda *_a, **_k: pytest.fail("notification repository"))
    before = _snapshot(path)
    config = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_db=path,
        serve_frontend=False, dev_operator="owner@example.test")
    app = create_app(config)
    assert not config.workbench_notifications_enabled
    assert not config.workbench_notifications_migrations_enabled
    assert not config.workbench_notifications_dispatch_enabled
    assert "notifications" not in app.extensions["fleet"]["services"]
    assert "notification_worker" not in app.extensions["fleet"]["services"]
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT count(*) FROM notification_devices").fetchone() == (0,)
        assert connection.execute("SELECT * FROM notification_schema_meta").fetchall() == [(1, 1, 1)]
    # Root may initialize unrelated platform domains; compare the retained
    # notification declarations/rows through their original dump statements.
    notification_before = tuple(sql for sql in before if "notification_" in sql)
    assert tuple(sql for sql in _snapshot(path) if "notification_" in sql) == notification_before


def test_missing_optional_notification_schema_remains_valid(tmp_path):
    path = tmp_path / "platform.db"
    PlatformRepository(path).init()
    PlatformRepository(path).init()
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE "
            "name LIKE 'notification_%'").fetchall() == []
