"""Real SQLite tests for profile CAS, migration receipts and launch atomicity."""
import hashlib
import json
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from hub.domain.agent_profiles import AgentProfile, NativeProjectRegistration, ProfileDefinition, ProfileError, ProfileLaunch
from hub.infrastructure.agent_profile_repository import AgentProfileRepository
from hub.infrastructure.task_repository import SqliteTaskRepository


OWNER = "owner@example.test"
OTHER = "other@example.test"
STAMP = "2026-12-02T01:02:03.000000Z"


@pytest.fixture
def base(tmp_path):
    path = tmp_path / "fleet.db"
    task_repo = SqliteTaskRepository(path)
    task_repo.init()
    return path, task_repo


@pytest.fixture
def repo(base, tmp_path):
    value = AgentProfileRepository(base[0], clock=lambda: 1796173323)
    assert value.migrate(enabled=True, backup_root=tmp_path / "backup")
    return value


def definition(owner=OWNER, name="Review", **changes):
    target = NativeProjectRegistration("rproj_" + "a" * 64, owner, "b" * 64, "mac-local", "agent-fleet")
    return replace(ProfileDefinition(name, target, "codex"), **changes)


def dump(path):
    with sqlite3.connect(path) as conn:
        return "\n".join(conn.iterdump())


def count(path, table):
    with sqlite3.connect(path) as conn:
        return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def insert_task(*, connection, machine, agent_type, project, instruction, requested_by,
                client_token, provider_account_id=None):
    task_id = "t-" + uuid.uuid4().hex[:12]
    connection.execute(
        "INSERT INTO tasks(task_id,client_token,machine,agent_type,project,instruction,requested_by,state,"
        "attempt_id,created_at,expires_at,provider_account_id) VALUES(?,?,?,?,?,?,?,'queued',?,?,?,?)",
        (task_id, client_token, machine, agent_type, project, instruction, requested_by,
         uuid.uuid4().hex, STAMP, "2099-01-01T00:00:00Z", provider_account_id))
    connection.execute("INSERT INTO audit(ts,actor,action,task_id) VALUES(?,?,?,?)",
                       (STAMP, requested_by, "create_task", task_id))
    return dict(connection.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()), True


def launch_request(profile, token="launch-1", instruction="inspect"):
    return ProfileLaunch(profile.profile_id, profile.revision, instruction, token)


def test_construction_and_disabled_migration_do_no_io(tmp_path):
    path = tmp_path / "absent.db"
    value = AgentProfileRepository(path)
    assert value.migrate() is False
    assert list(tmp_path.iterdir()) == []


def test_disabled_migration_does_not_touch_existing_schema(base):
    path, _ = base
    before = dump(path)
    assert AgentProfileRepository(path).migrate(enabled=False) is False
    assert dump(path) == before


def test_migration_backs_up_full_database_before_profile_schema(base, tmp_path):
    path, task_repo = base
    old, _ = task_repo.create_task(machine="mac-local", agent_type="codex", project="agent-fleet",
                                  instruction="keep", requested_by=OWNER)
    before = dump(path)
    value = AgentProfileRepository(path)
    backup = tmp_path / "prebackup"
    assert value.migrate(enabled=True, backup_root=backup) is True
    assert dump(backup / "fleet.db") == before
    manifest = json.loads((backup / "manifest.json").read_text())
    assert manifest["sha256"] == hashlib.sha256((backup / "fleet.db").read_bytes()).hexdigest()
    assert manifest["integrity_check"] == "ok" and manifest["foreign_key_check"] == []
    assert task_repo.get_task(old["task_id"])["instruction"] == "keep"
    assert value.migrate(enabled=True, backup_root=tmp_path / "unused") is False
    assert not (tmp_path / "unused").exists()


@pytest.mark.parametrize("mutation", [
    "INSERT INTO task_repository_meta VALUES('agent_profile_schema','9')",
    "INSERT INTO task_repository_meta VALUES('task_profile_snapshot_schema','1')",
    "CREATE TABLE agent_profiles(owner_id TEXT,profile_id TEXT)",
])
def test_unknown_or_partial_schema_refused_without_mutation(base, tmp_path, mutation):
    path, _ = base
    with sqlite3.connect(path) as conn:
        conn.execute(mutation)
    before = dump(path)
    with pytest.raises(ProfileError, match="profile_schema_unsupported"):
        AgentProfileRepository(path).migrate(enabled=True, backup_root=tmp_path / "bad-backup")
    assert dump(path) == before
    assert not (tmp_path / "bad-backup").exists()


def test_migration_requires_unique_explicit_backup(base, tmp_path):
    path, _ = base
    before = dump(path)
    value = AgentProfileRepository(path)
    with pytest.raises(ProfileError, match="profile_backup_required"):
        value.migrate(enabled=True)
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(ProfileError, match="profile_backup_unavailable"):
        value.migrate(enabled=True, backup_root=existing)
    assert dump(path) == before


def test_migration_never_quarantines_corrupt_or_creates_missing_database(tmp_path):
    path = tmp_path / "corrupt.db"
    path.write_bytes(b"unique corrupt evidence")
    with pytest.raises(ProfileError, match="profile_store_unavailable"):
        AgentProfileRepository(path).migrate(enabled=True, backup_root=tmp_path / "backup-corrupt")
    assert path.read_bytes() == b"unique corrupt evidence"
    with pytest.raises(ProfileError, match="profile_store_unavailable"):
        AgentProfileRepository(tmp_path / "missing.db").migrate(enabled=True, backup_root=tmp_path / "backup-missing")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["corrupt.db"]


def test_interrupted_ddl_rolls_back_and_keeps_verified_prebackup(base, tmp_path, monkeypatch):
    path, _ = base
    before = dump(path)
    repository = AgentProfileRepository(path)
    original_connect = repository._connect

    def failing_connect(*, read_only=False):
        connection = original_connect(read_only=read_only)
        if not read_only:
            connection.set_authorizer(lambda action, name, *_:
                sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_CREATE_INDEX and name == "idx_agent_profiles_owner_created"
                else sqlite3.SQLITE_OK)
        return connection

    monkeypatch.setattr(repository, "_connect", failing_connect)
    backup = tmp_path / "interrupted-backup"
    with pytest.raises(ProfileError, match="profile_store_unavailable"):
        repository.migrate(enabled=True, backup_root=backup)
    assert dump(path) == before == dump(backup / "fleet.db")
    assert json.loads((backup / "manifest.json").read_text())["integrity_check"] == "ok"


@pytest.mark.parametrize("suffix", ["(created_at,owner_id,profile_id)", "(owner_id,created_at DESC,profile_id)",
                                   "(owner_id,created_at,profile_id) WHERE enabled=1"])
def test_malformed_existing_index_is_not_silently_repaired(repo, tmp_path, suffix):
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("DROP INDEX idx_agent_profiles_owner_created")
        connection.execute("CREATE INDEX idx_agent_profiles_owner_created ON agent_profiles" + suffix)
    before = dump(repo.db_path)
    with pytest.raises(ProfileError, match="profile_schema_unsupported"):
        repo.migrate(enabled=True, backup_root=tmp_path / "not-created")
    with pytest.raises(ProfileError, match="profile_schema_unsupported"):
        repo.list(OWNER)
    assert dump(repo.db_path) == before
    assert not (tmp_path / "not-created").exists()


def test_schema_comparison_preserves_case_sensitive_check_literals(repo):
    with sqlite3.connect(repo.db_path) as connection:
        sql = connection.execute("SELECT sql FROM sqlite_master WHERE name='agent_profile_mutations'").fetchone()[0]
        connection.execute("DROP TABLE agent_profile_mutations")
        connection.execute(sql.replace("'create'", "'CREATE'"))
        connection.execute("CREATE INDEX idx_agent_profile_receipts_task ON agent_profile_mutations(task_id)")
    before = dump(repo.db_path)
    with pytest.raises(ProfileError, match="profile_schema_unsupported"):
        repo.list(OWNER)
    assert dump(repo.db_path) == before


def test_missing_schema_read_fails_without_auto_migration(base):
    path, _ = base
    before = dump(path)
    with pytest.raises(ProfileError, match="profile_schema_required"):
        AgentProfileRepository(path).list(OWNER)
    assert dump(path) == before


def test_create_mutate_restart_receipts_preserve_original_result(repo):
    first, created = repo.create(OWNER, "create-1", definition())
    assert created and first.revision == 1 and first.owner_id == OWNER
    same, created = repo.create(OWNER, "create-1", definition())
    assert not created and same == first
    updated, changed = repo.mutate(OWNER, first.profile_id, "mutate-1", 1, definition(name="Renamed"))
    assert changed and updated.revision == 2
    third, _ = repo.mutate(OWNER, first.profile_id, "mutate-2", 2, definition(name="Latest"))
    original, changed = repo.mutate(OWNER, first.profile_id, "mutate-1", 1, definition(name="Renamed"))
    assert not changed and original == updated
    restarted = AgentProfileRepository(repo.db_path)
    assert restarted.get(OWNER, first.profile_id) == third
    assert restarted.create(OWNER, "create-1", definition()) == (first, False)
    assert restarted.list(OWNER) == (third,)


def test_application_digest_recovers_mutation_before_live_target_resolution(repo):
    create_digest, mutation_digest = '1' * 64, '2' * 64
    first, _ = repo.create(OWNER, 'create-app', definition(), submission_digest=create_digest)
    updated, _ = repo.mutate(OWNER, first.profile_id, 'mutate-app', 1,
        definition(name='Renamed'), submission_digest=mutation_digest)
    repo.mutate(OWNER, first.profile_id, 'later', 2, definition(name='Latest'))
    assert repo.lookup_profile_mutation(OWNER, 'create', 'create-app', create_digest) == first
    assert repo.lookup_profile_mutation(OWNER, 'mutate', 'mutate-app', mutation_digest) == updated
    assert repo.lookup_profile_mutation(OTHER, 'mutate', 'mutate-app', mutation_digest) is None
    assert repo.lookup_profile_mutation(OWNER, 'mutate', 'missing', mutation_digest) is None
    with pytest.raises(ProfileError, match='profile_submission_conflict'):
        repo.lookup_profile_mutation(OWNER, 'mutate', 'mutate-app', '3' * 64)


@pytest.mark.parametrize('digest', ['', 'a' * 63, 'A' * 64, True, 1, {}])
def test_application_submission_digest_is_strict(repo, digest):
    before = dump(repo.db_path)
    with pytest.raises(ProfileError, match='invalid_profile_submission_digest'):
        repo.create(OWNER, 'bad-digest', definition(), submission_digest=digest)
    with pytest.raises(ProfileError, match='invalid_profile_submission_digest'):
        repo.lookup_profile_mutation(OWNER, 'create', 'bad-digest', digest)
    assert dump(repo.db_path) == before


def test_application_mutation_lookup_rejects_launch_namespace(repo):
    with pytest.raises(ProfileError, match='invalid_profile_operation'):
        repo.lookup_profile_mutation(OWNER, 'launch', 't', 'a' * 64)


def test_revision_exhaustion_never_persists_an_unsafe_public_number(repo):
    profile, _ = repo.create(OWNER, 'maximum', definition())
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('UPDATE agent_profiles SET revision=? WHERE profile_id=?',
            (2**53 - 1, profile.profile_id))
    before = dump(repo.db_path)
    with pytest.raises(ProfileError, match='profile_revision_exhausted'):
        repo.mutate(OWNER, profile.profile_id, 'overflow', 2**53 - 1, definition(name='new'))
    assert dump(repo.db_path) == before


def test_migration_hashes_full_backup_with_bounded_reads(base, tmp_path, monkeypatch):
    from pathlib import Path
    read_bytes = Path.read_bytes
    def prohibit_database_read_bytes(path):
        if path.name == 'fleet.db':
            raise AssertionError('whole database must not be allocated in memory')
        return read_bytes(path)
    monkeypatch.setattr(Path, 'read_bytes', prohibit_database_read_bytes)
    assert AgentProfileRepository(base[0]).migrate(enabled=True, backup_root=tmp_path / 'streaming-backup')


def test_owner_name_token_and_revision_boundaries(repo):
    profile, _ = repo.create(OWNER, "create-1", definition())
    other, _ = repo.create(OTHER, "create-1", definition(OTHER))
    assert other.profile_id != profile.profile_id
    for action in (lambda: repo.get(OTHER, profile.profile_id),
                   lambda: repo.mutate(OTHER, profile.profile_id, "m", 1, definition(OTHER))):
        with pytest.raises(ProfileError, match="profile_not_found"):
            action()
    with pytest.raises(ProfileError, match="profile_submission_conflict"):
        repo.create(OWNER, "create-1", definition(name="Different"))
    with pytest.raises(ProfileError, match="profile_name_conflict"):
        repo.create(OWNER, "create-2", definition())
    with pytest.raises(ProfileError, match="profile_revision_conflict"):
        repo.mutate(OWNER, profile.profile_id, "stale", 2, definition(name="Changed"))
    assert count(repo.db_path, "agent_profile_mutations") == 2


def test_concurrent_mutations_increment_once(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    barrier = threading.Barrier(2)

    def change(index):
        barrier.wait(timeout=5)
        try:
            result, _ = repo.mutate(OWNER, profile.profile_id, f"m-{index}", 1, definition(name=f"Changed-{index}"))
            return result.revision
        except ProfileError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(change, (1, 2)))
    assert sorted(map(str, results)) == ["2", "profile_revision_conflict"]
    assert repo.get(OWNER, profile.profile_id).revision == 2


def test_launch_is_one_native_task_snapshot_receipt_and_frozen_after_mutation(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    guards = []
    result = repo.launch(OWNER, launch_request(profile), create_task=insert_task, validate_profile=guards.append)
    assert result["created"] is True and guards == [profile]
    assert result["snapshot"]["execution_mode"] == "native_only"
    assert result["snapshot"]["profile_revision"] == 1
    assert result["snapshot"]["model_profile_id"] is None
    repo.mutate(OWNER, profile.profile_id, "m", 1, definition(name="After", enabled=False))
    replay = repo.launch(OWNER, launch_request(profile), create_task=lambda: pytest.fail("no callback on replay"),
                         validate_profile=lambda _: pytest.fail("no live admission on replay"))
    assert replay == {**result, "created": False}
    assert repo.snapshot(OWNER, result["task_id"]) == result["snapshot"]
    assert AgentProfileRepository(repo.db_path).lookup_launch(OWNER, launch_request(profile)) == replay
    assert count(repo.db_path, "tasks") == count(repo.db_path, "task_profile_snapshots") == 1
    assert count(repo.db_path, "agent_profile_mutations") == 3
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("stage", ["task", "snapshot", "receipt"])
def test_each_launch_insert_failure_rolls_back_entire_unit(repo, stage):
    profile, _ = repo.create(OWNER, "c", definition())
    before = dump(repo.db_path)

    def callback(*, connection, **values):
        result = insert_task(connection=connection, **values)
        if stage == "task":
            raise RuntimeError("after-task")
        target = "task_profile_snapshots" if stage == "snapshot" else "agent_profile_mutations"
        connection.execute(f"CREATE TEMP TRIGGER fail_profile_insert BEFORE INSERT ON main.{target} "
                           "BEGIN SELECT RAISE(ABORT,'injected'); END")
        return result

    with pytest.raises((RuntimeError, ProfileError)):
        repo.launch(OWNER, launch_request(profile), create_task=callback, validate_profile=lambda _: None)
    assert dump(repo.db_path) == before


def test_legacy_nonparticipating_callback_is_never_called(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    calls = []

    def legacy(**values):
        calls.append(values)

    with pytest.raises(ProfileError, match="profile_task_atomicity_unavailable"):
        repo.launch(OWNER, launch_request(profile), create_task=legacy, validate_profile=lambda _: None)
    assert calls == [] and count(repo.db_path, "tasks") == 0


@pytest.mark.parametrize("attempt", ["commit", "rollback", "script", "close", "sql-commit", "sql-rollback", "autocommit"])
def test_callback_cannot_take_ownership_of_transaction(repo, attempt):
    profile, _ = repo.create(OWNER, "c", definition())
    before = dump(repo.db_path)

    def callback(*, connection, **values):
        result = insert_task(connection=connection, **values)
        {"commit": connection.commit, "rollback": connection.rollback,
         "script": lambda: connection.executescript("SELECT 1;"), "close": connection.close,
         "sql-commit": lambda: connection.execute("COMMIT"),
         "sql-rollback": lambda: connection.execute("ROLLBACK"),
         "autocommit": lambda: setattr(connection, "isolation_level", None)}[attempt]()
        return result

    with pytest.raises(ProfileError, match="profile_task_atomicity_unavailable"):
        repo.launch(OWNER, launch_request(profile), create_task=callback, validate_profile=lambda _: None)
    assert dump(repo.db_path) == before


def test_callback_savepoint_participation_is_supported(repo):
    profile, _ = repo.create(OWNER, "c", definition())

    def callback(*, connection, **values):
        connection.execute("SAVEPOINT task_create")
        result = insert_task(connection=connection, **values)
        connection.execute("RELEASE task_create")
        return result

    result = repo.launch(OWNER, launch_request(profile), create_task=callback, validate_profile=lambda _: None)
    assert result["created"] and count(repo.db_path, "tasks") == 1


def test_callback_cannot_swallow_transaction_ownership_violation(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    before = dump(repo.db_path)

    def callback(*, connection, **values):
        result = insert_task(connection=connection, **values)
        try:
            connection.execute("COMMIT")
        except sqlite3.DatabaseError:
            pass
        return result

    with pytest.raises(ProfileError, match="profile_task_atomicity_unavailable"):
        repo.launch(OWNER, launch_request(profile), create_task=callback, validate_profile=lambda _: None)
    assert dump(repo.db_path) == before


@pytest.mark.parametrize("change", [{"machine": "wrong"}, {"requested_by": OTHER}, {"provider_account_id": "pa_" + "d" * 32}])
def test_task_binding_mismatch_rolls_back(repo, change):
    profile, _ = repo.create(OWNER, "c", definition())

    def callback(*, connection, **values):
        return insert_task(connection=connection, **{**values, **change})

    with pytest.raises(ProfileError, match="profile_task_binding_invalid"):
        repo.launch(OWNER, launch_request(profile), create_task=callback, validate_profile=lambda _: None)
    assert count(repo.db_path, "tasks") == 0


def test_launch_cas_disabled_model_and_guard_fail_before_task(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    with pytest.raises(ProfileError, match="profile_revision_conflict"):
        repo.launch(OWNER, replace(launch_request(profile), expected_profile_revision=2),
                    create_task=insert_task, validate_profile=lambda _: None)

    def denied(_):
        raise ProfileError("forbidden", 403)

    with pytest.raises(ProfileError, match="forbidden"):
        repo.launch(OWNER, launch_request(profile), create_task=insert_task, validate_profile=denied)
    disabled, _ = repo.mutate(OWNER, profile.profile_id, "m", 1, definition(enabled=False))
    with pytest.raises(ProfileError, match="profile_disabled"):
        repo.launch(OWNER, launch_request(disabled), create_task=insert_task, validate_profile=lambda _: None)
    future, _ = repo.mutate(OWNER, profile.profile_id, "m2", 2, definition(model_profile_id="mp_future"))
    with pytest.raises(ProfileError, match="profile_model_unsupported"):
        repo.launch(OWNER, launch_request(future), create_task=insert_task, validate_profile=lambda _: None)
    assert count(repo.db_path, "tasks") == 0


def test_launch_replay_conflicts_and_cross_owner_receipt_does_not_leak(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    result = repo.launch(OWNER, launch_request(profile), create_task=insert_task, validate_profile=lambda _: None)
    with pytest.raises(ProfileError, match="profile_submission_conflict"):
        repo.lookup_launch(OWNER, launch_request(profile, instruction="different"))
    assert repo.lookup_launch(OTHER, launch_request(profile)) is None
    with pytest.raises(ProfileError, match="profile_snapshot_not_found"):
        repo.snapshot(OTHER, result["task_id"])
    with pytest.raises(ProfileError, match="profile_not_found"):
        repo.launch(OTHER, launch_request(profile), create_task=insert_task, validate_profile=lambda _: None)
    assert count(repo.db_path, "tasks") == 1


def test_token_only_recovery_reads_original_operation_without_live_admission(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    result = repo.launch(OWNER, launch_request(profile), create_task=insert_task, validate_profile=lambda _: None)
    repo.mutate(OWNER, profile.profile_id, "disabled", 1, definition(enabled=False))
    assert repo.launch_receipt(OWNER, profile.profile_id, "launch-1") == {**result, "created": False}
    assert repo.launch_receipt(OTHER, profile.profile_id, "launch-1") is None
    assert repo.launch_receipt(OWNER, profile.profile_id, "missing") is None
    different, _ = repo.create(OWNER, "c-other", definition(name="Other profile"))
    assert repo.launch_receipt(OWNER, different.profile_id, "launch-1") is None
    assert count(repo.db_path, "tasks") == 1


def test_recovery_detects_task_input_changed_and_never_resubmits(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    repo.launch(OWNER, launch_request(profile), create_task=insert_task, validate_profile=lambda _: None)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE tasks SET instruction='tampered'")
    with pytest.raises(ProfileError, match="profile_launch_unavailable"):
        repo.launch_receipt(OWNER, profile.profile_id, "launch-1")
    assert count(repo.db_path, "tasks") == 1


def test_concurrent_launch_is_one_task_and_one_receipt(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    barrier = threading.Barrier(2)

    def start(_):
        barrier.wait(timeout=5)
        return repo.launch(OWNER, launch_request(profile), create_task=insert_task, validate_profile=lambda _: None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(start, (1, 2)))
    assert {result["created"] for result in results} == {True, False}
    assert len({result["task_id"] for result in results}) == 1
    assert count(repo.db_path, "tasks") == count(repo.db_path, "task_profile_snapshots") == 1
    assert count(repo.db_path, "agent_profile_mutations") == 2


def test_snapshot_sql_content_is_immutable(repo):
    profile, _ = repo.create(OWNER, "c", definition())
    result = repo.launch(OWNER, launch_request(profile), create_task=insert_task, validate_profile=lambda _: None)
    for sql in ("UPDATE task_profile_snapshots SET snapshot_json='{}'", "DELETE FROM task_profile_snapshots"):
        with sqlite3.connect(repo.db_path) as conn, pytest.raises(sqlite3.IntegrityError, match="immutable_profile_snapshot"):
            conn.execute(sql)
    assert repo.snapshot(OWNER, result["task_id"]) == result["snapshot"]


def test_profile_cap_and_bounded_indexed_list(repo):
    for index in range(100):
        repo.create(OWNER, f"c-{index}", definition(name=f"Profile-{index:03}"))
    assert len(repo.list(OWNER)) == 100
    assert len(repo.list(OWNER, limit=7)) == 7
    with pytest.raises(ProfileError, match="profile_limit"):
        repo.create(OWNER, "overflow", definition(name="Overflow"))
    with sqlite3.connect(repo.db_path) as conn:
        plan = " ".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN SELECT * FROM agent_profiles "
            "WHERE owner_id=? ORDER BY created_at,profile_id LIMIT ?", (OWNER, 100)))
    assert "idx_agent_profiles_owner_created" in plan
