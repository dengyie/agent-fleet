"""Permanent profile execution evidence survives retention and release recovery."""
from contextlib import closing
from dataclasses import replace
import threading
import json
import sqlite3

import pytest

from deploy import auto_release as release
from hub.domain.agent_profiles import NativeProjectRegistration, ProfileDefinition, ProfileError, ProfileLaunch
from hub.infrastructure.agent_profile_repository import AgentProfileRepository, PROFILE_SCHEMA
from hub.infrastructure.platform_retention import DAY_S, PlatformRetention, RetentionPolicy, TASK_CHILD_TABLES
from hub.infrastructure.task_repository import SqliteTaskRepository
from tests.test_auto_deploy import NEW, OLD, Hooks, assert_runtime_preserved, deployment  # noqa: F401


OWNER = "owner@example.test"
NOW = 1000 * DAY_S


def stores(path, backup):
    tasks = SqliteTaskRepository(path)
    tasks.init()
    profiles = AgentProfileRepository(path, clock=lambda: 100)
    profiles.migrate(enabled=True, backup_root=backup)
    return tasks, profiles


@pytest.fixture
def fleet(tmp_path):
    return stores(tmp_path / "fleet.db", tmp_path / "migration-backup")


def definition(index=0):
    registration = NativeProjectRegistration("rproj_" + "a" * 64, OWNER, "b" * 64,
                                             f"machine-{index}", "agent-fleet")
    return ProfileDefinition(f"Profile {index}", registration, "codex")


def launch(tasks, profiles, profile, token):
    request = ProfileLaunch(profile.profile_id, profile.revision, "inspect", token)

    def create_task(*, connection, **values):
        return tasks.create_task(connection=connection, now=100, **values)

    receipt = profiles.launch(OWNER, request, create_task=create_task, validate_profile=lambda _: None)
    return request, receipt


def finish(tasks, machine):
    lease = tasks.lease_task(machine=machine, runner_id="runner", now=100)
    assert lease is not None
    assert tasks.complete_task(attempt_id=lease["attempt_id"], nonce=lease["nonce"], exit_code=0,
                               log_summary="done", diff_stat="", duration_s=1, now=101)["stored"]


def ordinary(tasks, index=0):
    machine = f"ordinary-{index}"
    task, _ = tasks.create_task(machine=machine, agent_type="codex", project="agent-fleet",
                                instruction="ordinary", requested_by=OWNER, now=100)
    finish(tasks, machine)
    return task["task_id"]


def database_dump(path):
    with sqlite3.connect(path) as connection:
        return "\n".join(connection.iterdump())


def test_permanent_launch_receipts_protect_history_without_starving_bounded_cleanup(fleet):
    tasks, profiles = fleet
    protected = []
    for index in range(3):
        profile, _ = profiles.create(OWNER, f"create-{index}", definition(index))
        request, receipt = launch(tasks, profiles, profile, f"launch-{index}")
        finish(tasks, profile.definition.registration.machine_id)
        protected.append((profile, request, receipt))
    disposable = [ordinary(tasks, index) for index in range(3)]
    retention = PlatformRetention(None, RetentionPolicy(batch_size=1, max_batches=2), task_db=tasks.db_path)

    assert retention(now=NOW)["tasks"] == 2
    assert sum(tasks.get_task(task) is None for task in disposable) == 2
    assert retention(now=NOW)["tasks"] == 1
    assert retention(now=NOW) == {}

    with sqlite3.connect(tasks.db_path) as connection:
        for _, _, receipt in protected:
            task_id = receipt["task_id"]
            for table in ("tasks", "leases", "results", "audit", "task_profile_snapshots"):
                assert connection.execute(f"SELECT count(*) FROM {table} WHERE task_id=?", (task_id,)).fetchone()[0] > 0
            assert connection.execute("SELECT count(*) FROM agent_profile_mutations "
                "WHERE operation='launch' AND task_id=?", (task_id,)).fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []

    profile, request, receipt = protected[0]
    profiles.mutate(OWNER, profile.profile_id, "disable", profile.revision,
                    replace(profile.definition, enabled=False))

    def do_not_enqueue(*, connection, **values):
        raise AssertionError("a permanent receipt must never create a replacement execution")

    recovered = profiles.launch(OWNER, request, create_task=do_not_enqueue, validate_profile=lambda _: None)
    assert recovered == {**receipt, "created": False}
    assert profiles.launch_receipt(OWNER, profile.profile_id, request.client_token) == recovered
    assert profiles.snapshot(OWNER, receipt["task_id"]) == receipt["snapshot"]
    assert len(tasks.list_tasks()) == len(protected)


def test_task_retention_still_runs_without_profile_migration(tmp_path):
    tasks = SqliteTaskRepository(tmp_path / "unmigrated.db")
    tasks.init()
    task_id = ordinary(tasks)
    assert PlatformRetention(None, task_db=tasks.db_path)(now=NOW)["tasks"] == 1
    assert tasks.get_task(task_id) is None
    with sqlite3.connect(tasks.db_path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name LIKE '%profile%'").fetchall() == []
        assert connection.execute("SELECT key FROM task_repository_meta WHERE key IN (?,?,?)",
                                  tuple(PROFILE_SCHEMA)).fetchall() == []
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("key", tuple(PROFILE_SCHEMA))
@pytest.mark.parametrize("change", ["future", "partial"])
def test_task_startup_rejects_unsupported_profile_markers_before_base_ddl(fleet, monkeypatch, key, change):
    tasks, _ = fleet
    with sqlite3.connect(tasks.db_path) as connection:
        if change == "future":
            connection.execute("UPDATE task_repository_meta SET value='2' WHERE key=?", (key,))
        else:
            connection.execute("DELETE FROM task_repository_meta WHERE key=?", (key,))
        connection.execute("DROP INDEX idx_audit_task")
    assert_startup_rejected_without_writes(tasks, monkeypatch)


@pytest.mark.parametrize("ddl", ["DROP INDEX idx_agent_profile_receipts_task",
                                 "DROP TRIGGER immutable_task_profile_snapshot_delete"])
def test_task_startup_rejects_partial_profile_objects_without_repair(fleet, monkeypatch, ddl):
    tasks, _ = fleet
    with sqlite3.connect(tasks.db_path) as connection:
        connection.execute(ddl)
    assert_startup_rejected_without_writes(tasks, monkeypatch)


@pytest.mark.parametrize("partial", [
    "INSERT INTO task_repository_meta VALUES('agent_profile_schema','2')",
    "INSERT INTO task_repository_meta VALUES('task_profile_snapshot_schema','1')",
    "CREATE TABLE agent_profiles(owner_id TEXT,profile_id TEXT)",
])
def test_task_startup_does_not_treat_partial_profile_installation_as_unmigrated(tmp_path, monkeypatch, partial):
    tasks = SqliteTaskRepository(tmp_path / "fleet.db")
    tasks.init()
    with sqlite3.connect(tasks.db_path) as connection:
        connection.execute(partial)
    assert_startup_rejected_without_writes(tasks, monkeypatch)


def assert_startup_rejected_without_writes(tasks, monkeypatch):
    before = database_dump(tasks.db_path)
    inode = tasks.db_path.stat().st_ino
    traced = []
    connect = tasks._connect

    def trace_connect():
        connection = connect()
        connection.set_trace_callback(traced.append)
        return connection

    def do_not_quarantine():
        raise AssertionError("an unsupported profile reader must preserve the original database")

    monkeypatch.setattr(tasks, "_connect", trace_connect)
    monkeypatch.setattr(tasks, "_quarantine_corrupt_database", do_not_quarantine)
    with pytest.raises(ProfileError, match="profile_schema_unsupported"):
        tasks.init()
    assert database_dump(tasks.db_path) == before
    assert tasks.db_path.stat().st_ino == inode
    assert not list(tasks.db_path.parent.glob(tasks.db_path.name + ".corrupt-*"))
    assert not any(sql.lstrip().upper().startswith(("CREATE ", "ALTER ", "DROP ", "INSERT ", "UPDATE ", "DELETE "))
                   for sql in traced), traced


@pytest.mark.parametrize("migrated", [False, True])
def test_task_startup_preserves_supported_or_unmigrated_profile_database(tmp_path, migrated):
    tasks = SqliteTaskRepository(tmp_path / "fleet.db")
    tasks.init()
    if migrated:
        profiles = AgentProfileRepository(tasks.db_path)
        profiles.migrate(enabled=True, backup_root=tmp_path / "migration-backup")
        profile, _ = profiles.create(OWNER, "create", definition())
        request, receipt = launch(tasks, profiles, profile, "launch")
    before = database_dump(tasks.db_path)
    tasks.init()
    assert database_dump(tasks.db_path) == before
    if migrated:
        assert profiles.lookup_launch(OWNER, request) == {**receipt, "created": False}


@pytest.mark.parametrize("change", ["future", "partial"])
def test_task_startup_rechecks_profile_schema_inside_writer_transaction(tmp_path, monkeypatch, change):
    tasks, profiles = stores(tmp_path / "fleet.db", tmp_path / "migration-backup")
    profile, _ = profiles.create(OWNER, "create", definition())
    launch(tasks, profiles, profile, "launch")
    inode = tasks.db_path.stat().st_ino
    second_opened = threading.Barrier(2)
    release_second = threading.Event()
    original_connect = tasks._connect
    calls = 0
    traced = []

    def gated_connect():
        nonlocal calls
        calls += 1
        connection = original_connect()
        connection.set_trace_callback(traced.append)
        if calls == 2:
            # The first connection completed preflight and closed. Hold the
            # writer connection before BEGIN while another real writer wins.
            try:
                second_opened.wait(5)
                assert release_second.wait(5)
            except BaseException:
                connection.close()
                raise
        return connection

    def do_not_quarantine():
        raise AssertionError("an unsupported profile reader must preserve the original database")

    monkeypatch.setattr(tasks, "_connect", gated_connect)
    monkeypatch.setattr(tasks, "_quarantine_corrupt_database", do_not_quarantine)
    errors = []

    def initialize():
        try:
            tasks.init()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=initialize)
    worker.start()
    try:
        second_opened.wait(5)
        with closing(sqlite3.connect(tasks.db_path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            if change == "future":
                writer.execute("UPDATE task_repository_meta SET value='2' WHERE key='agent_profile_minimum_reader'")
            else:
                writer.execute("DELETE FROM task_repository_meta WHERE key='agent_profile_minimum_reader'")
            writer.execute("DROP INDEX idx_audit_task")
            writer.commit()
            assert writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
        expected = database_dump(tasks.db_path)
        expected_bytes = tasks.db_path.read_bytes()
    finally:
        release_second.set()
        worker.join(5)

    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], ProfileError)
    assert errors[0].code == "profile_schema_unsupported"
    assert database_dump(tasks.db_path) == expected
    assert tasks.db_path.stat().st_ino == inode
    assert tasks.db_path.read_bytes() == expected_bytes
    assert not list(tasks.db_path.parent.glob(tasks.db_path.name + ".corrupt-*"))
    assert "BEGIN IMMEDIATE" in traced
    assert not any(sql.lstrip().upper().startswith(("CREATE ", "ALTER ", "DROP ", "INSERT ", "UPDATE ", "DELETE "))
                   for sql in traced), traced
    with closing(sqlite3.connect(tasks.db_path)) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='idx_audit_task'").fetchone() is None
        marker = connection.execute("SELECT value FROM task_repository_meta WHERE key='agent_profile_minimum_reader'").fetchone()
        assert marker == (("2",) if change == "future" else None)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_snapshot_is_in_child_inventory_and_receipts_are_permanent_evidence(fleet):
    tasks, _ = fleet
    assert "task_profile_snapshots" in TASK_CHILD_TABLES
    protected_evidence = {"legacy_task_origins", "task_source_receipts", "agent_profile_mutations"}
    with sqlite3.connect(tasks.db_path) as connection:
        references = {
            table for (table,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if any(row[2] == "tasks" for row in connection.execute(f'PRAGMA foreign_key_list("{table}")'))
        }
    assert {"task_profile_snapshots", "agent_profile_mutations"} <= references
    assert references <= set(TASK_CHILD_TABLES) | protected_evidence
    assert "agent_profile_mutations" not in TASK_CHILD_TABLES


def test_launch_receipt_exclusion_uses_existing_task_index_before_limit(fleet):
    tasks, _ = fleet
    with sqlite3.connect(tasks.db_path) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        guard = PlatformRetention._task_evidence_guard(tables)
        query = ("SELECT t.task_id FROM tasks t WHERE t.state='succeeded' AND t.expires_at<?"
                 + guard + " LIMIT ?")
        assert "agent_profile_mutations" in guard
        assert "operation='launch'" in guard
        assert query.index("agent_profile_mutations") < query.index("LIMIT")
        plan = " | ".join(row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + query, ("2000-01-01", 1)))
    assert "SEARCH t USING" in plan
    assert "SEARCH ref USING INDEX idx_agent_profile_receipts_task (task_id=?)" in plan
    assert "SCAN ref" not in plan, plan


@pytest.mark.parametrize("key", tuple(PROFILE_SCHEMA))
@pytest.mark.parametrize("operation", ["advance", "remove"])
def test_deployment_fingerprint_tracks_each_profile_schema_and_reader_marker(fleet, key, operation):
    tasks, _ = fleet
    before = release.database_schema_fingerprint(tasks.db_path)
    with sqlite3.connect(tasks.db_path) as connection:
        if operation == "advance":
            connection.execute("UPDATE task_repository_meta SET value='2' WHERE key=?", (key,))
        else:
            connection.execute("DELETE FROM task_repository_meta WHERE key=?", (key,))
    assert release.database_schema_fingerprint(tasks.db_path) != before


def test_deployment_fingerprint_ignores_business_and_operational_rows(fleet):
    tasks, profiles = fleet
    before = release.database_schema_fingerprint(tasks.db_path)
    profile, _ = profiles.create(OWNER, "create", definition())
    launch(tasks, profiles, profile, "launch")
    profiles.mutate(OWNER, profile.profile_id, "mutate", 1, replace(profile.definition, display_name="Renamed"))
    ordinary(tasks)
    with sqlite3.connect(tasks.db_path) as connection:
        connection.execute("INSERT INTO task_repository_meta VALUES('last_retention_at','86400')")
        connection.execute("UPDATE task_repository_meta SET value='99' WHERE key='provider_account_schema'")
    assert release.database_schema_fingerprint(tasks.db_path) == before


def test_full_fleet_database_backup_keeps_all_receipts_snapshots_and_history(tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    path = live / "state/fleet.db"
    tasks, profiles = stores(path, tmp_path / "migration-backup")
    profile, _ = profiles.create(OWNER, "create", definition())
    profile, _ = profiles.mutate(OWNER, profile.profile_id, "mutate", 1,
                                replace(profile.definition, display_name="Renamed"))
    request, receipt = launch(tasks, profiles, profile, "launch")
    finish(tasks, profile.definition.registration.machine_id)
    ordinary(tasks)
    before = database_dump(path)

    release.backup_databases(live, tmp_path / "backup", ["state/fleet.db"])

    saved = tmp_path / "backup/state/fleet.db"
    assert database_dump(saved) == before
    restored_profiles = AgentProfileRepository(saved)
    assert restored_profiles.lookup_launch(OWNER, request) == {**receipt, "created": False}
    assert restored_profiles.snapshot(OWNER, receipt["task_id"]) == receipt["snapshot"]
    with sqlite3.connect(saved) as connection:
        assert connection.execute("SELECT operation FROM agent_profile_mutations ORDER BY operation").fetchall() == [
            ("create",), ("launch",), ("mutate",)]
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


class ProfileMigratingHooks(Hooks):
    advance_reader = True

    def start(self):
        super().start()
        path = self.live / "state/fleet.db"
        if "commit: " + NEW in (self.live / "RELEASE_ORIGIN").read_text(encoding="utf-8"):
            tasks = SqliteTaskRepository(path)
            task, _ = tasks.create_task(machine="failed-release", agent_type="codex", project="agent-fleet",
                                        instruction="preserve failed release evidence", requested_by=OWNER, now=200)
            self.failed_task_id = task["task_id"]
            if self.advance_reader:
                with sqlite3.connect(path) as connection:
                    connection.execute("UPDATE task_repository_meta SET value='2' "
                                       "WHERE key='agent_profile_minimum_reader'")
        else:
            with sqlite3.connect(path) as connection:
                assert connection.execute("SELECT value FROM task_repository_meta "
                    "WHERE key='agent_profile_minimum_reader'").fetchone() == ("1",)

    def public_verify(self, sha):
        super().public_verify(sha)
        if sha == NEW:
            raise RuntimeError("profile_public_check_failed")


def test_failed_profile_reader_upgrade_restores_full_database_and_preserves_failed_evidence(deployment, tmp_path):  # noqa: F811
    manager, stage, _ = deployment
    path = manager.live / "state/fleet.db"
    tasks, profiles = stores(path, tmp_path / "migration-backup")
    profile, _ = profiles.create(OWNER, "create", definition())
    request, receipt = launch(tasks, profiles, profile, "launch")
    before = database_dump(path)
    manager.config["databases"].append("state/fleet.db")
    hooks = ProfileMigratingHooks(manager.live)
    manager.hooks = hooks

    with pytest.raises(release.DeployError, match="rolled_back"):
        manager.apply(stage, NEW, "100")

    assert database_dump(path) == before
    assert OLD in (manager.live / "RELEASE_ORIGIN").read_text(encoding="utf-8")
    assert_runtime_preserved(manager.live)
    assert hooks.calls[-1] == "publish:old"
    backup = next(root for root in manager.state.iterdir() if root.is_dir())
    result = json.loads((backup / "result.json").read_text(encoding="utf-8"))
    assert result["phase"] == "rolled_back"
    assert result["restored_databases"] == ["state/fleet.db"]
    assert database_dump(backup / "databases/state/fleet.db") == before
    failed = backup / "failed-databases/state/fleet.db"
    with sqlite3.connect(failed) as connection:
        assert connection.execute("SELECT value FROM task_repository_meta "
            "WHERE key='agent_profile_minimum_reader'").fetchone() == ("2",)
        assert connection.execute("SELECT instruction FROM tasks WHERE task_id=?", (hooks.failed_task_id,)).fetchone() == (
            "preserve failed release evidence",)
        assert connection.execute("SELECT task_id FROM task_profile_snapshots").fetchall() == [(receipt["task_id"],)]
        assert connection.execute("SELECT task_id FROM agent_profile_mutations WHERE operation='launch'").fetchall() == [
            (receipt["task_id"],)]
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert AgentProfileRepository(path).lookup_launch(OWNER, request) == {**receipt, "created": False}
    assert not (manager.state / "pending.json").exists()


def test_failed_release_with_unchanged_profile_schema_preserves_new_business_rows(deployment, tmp_path):  # noqa: F811
    manager, stage, _ = deployment
    path = manager.live / "state/fleet.db"
    tasks, profiles = stores(path, tmp_path / "migration-backup")
    profile, _ = profiles.create(OWNER, "create", definition())
    request, receipt = launch(tasks, profiles, profile, "launch")
    manager.config["databases"].append("state/fleet.db")
    hooks = ProfileMigratingHooks(manager.live)
    hooks.advance_reader = False
    manager.hooks = hooks

    with pytest.raises(release.DeployError, match="rolled_back"):
        manager.apply(stage, NEW, "100")

    assert tasks.get_task(hooks.failed_task_id)["instruction"] == "preserve failed release evidence"
    assert profiles.lookup_launch(OWNER, request) == {**receipt, "created": False}
    backup = next(root for root in manager.state.iterdir() if root.is_dir())
    result = json.loads((backup / "result.json").read_text(encoding="utf-8"))
    assert result["phase"] == "rolled_back" and "restored_databases" not in result
    assert not (backup / "failed-databases").exists()
    assert hooks.calls[-1] == "publish:old"
