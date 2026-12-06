"""Durable notification writes are bounded and preserve original inbox state."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from test_workbench_inbox import OWNER, occurrence
from test_workbench_inbox_repository import reconcile

from hub.domain.notifications import NotificationError, NotificationPreferences
from hub.infrastructure.notification_repository import NotificationRepository
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository

DEVICE = "nd_" + "1" * 32
OTHER_DEVICE = "nd_" + "2" * 32
NOW = 1796173200.0


def subscription(suffix="one"):
    import base64

    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    raw = (
        ec.derive_private_key(1, ec.SECP256R1())
        .public_key()
        .public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    )
    encode = lambda value: base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")
    return {
        "endpoint": "https://push.example.test/send/" + suffix,
        "keys": {"p256dh": encode(raw), "auth": encode(b"a" * 16)},
    }


@pytest.fixture
def setup(tmp_path):
    path, artifacts = tmp_path / "platform.db", tmp_path / "artifacts"
    PlatformRepository(path).init()
    artifacts.mkdir()
    inbox = WorkbenchInboxRepository(path, clock=lambda: NOW)
    inbox.migrate(
        enabled=True, artifact_root=artifacts, backup_root=tmp_path / "inbox-backup"
    )
    clock = [NOW]
    repo = NotificationRepository(
        path,
        key=b"n" * 32,
        clock=lambda: clock[0],
        allowed_push_origins=("https://push.example.test",),
    )
    repo.migrate(
        enabled=True,
        artifact_root=artifacts,
        backup_root=tmp_path / "notification-backup",
    )
    return repo, inbox, clock


def bind(repo, device_id=DEVICE, token="bind-one", revision=None, suffix="one"):
    return repo.bind_device(
        OWNER,
        device_id,
        client_token=token,
        expected_revision=revision,
        subscription=subscription(suffix),
    )


def enable(repo):
    return repo.save_preferences(
        OWNER,
        client_token="enable",
        expected_revision="0",
        preferences=NotificationPreferences(OWNER, enabled=True),
    )


def test_off_constructor_and_reads_never_create_any_store(tmp_path):
    path = tmp_path / "missing" / "platform.db"
    repo = NotificationRepository(path, key=None)
    assert repo.migrate(enabled=False) is False
    with pytest.raises(NotificationError):
        repo.devices(OWNER)
    assert not path.parent.exists()


def test_migration_backup_preserves_prior_store_and_is_idempotent(setup, tmp_path):
    repo, inbox, _ = setup
    backup = tmp_path / "notification-backup" / "platform.db"
    with sqlite3.connect(backup) as connection:
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='workbench_inbox_items'"
        ).fetchone()
        assert not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='notification_devices'"
        ).fetchone()
    with sqlite3.connect(repo.db_path) as connection:
        assert (
            connection.execute(
                "SELECT value FROM meta WHERE key='schema_version'"
            ).fetchone()[0]
            == "3"
        )
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert (
        repo.migrate(
            enabled=True,
            artifact_root=tmp_path / "artifacts",
            backup_root=tmp_path / "unused",
        )
        is False
    )
    assert not (tmp_path / "unused").exists()
    assert inbox.page(OWNER)["items"] == ()


@pytest.mark.parametrize(
    "damage",
    [
        "DROP INDEX idx_notification_due",
        "DROP TABLE notification_operation_receipts",
        "UPDATE notification_schema_meta SET minimum_reader_version=2",
        "ALTER TABLE notification_devices ADD COLUMN plaintext TEXT",
        "CREATE TRIGGER hostile_notice AFTER INSERT ON notification_outbox BEGIN SELECT 1; END",
    ],
)
def test_partial_future_or_weakened_schema_is_not_repaired(setup, tmp_path, damage):
    repo, _, _ = setup
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute(damage)
    before = repo.db_path.read_bytes()
    with pytest.raises(NotificationError):
        repo.devices(OWNER)
    with pytest.raises(NotificationError):
        repo.migrate(
            enabled=True,
            artifact_root=tmp_path / "artifacts",
            backup_root=tmp_path / "bad",
        )
    assert repo.db_path.read_bytes() == before and not (tmp_path / "bad").exists()


def test_device_binding_is_encrypted_owner_scoped_cas_and_token_idempotent(setup):
    repo, _, _ = setup
    first = bind(repo)
    assert first["device"]["revision"] == "1" and first["device"]["enabled"] is True
    assert bind(repo)["replayed"] is True
    assert repo.devices("other")["devices"] == []
    assert repo.lookup_operation(OWNER, "bind-one")["device"] == first["device"]
    assert "endpoint" not in repr(first) and "p256dh" not in repr(repo.devices(OWNER))
    with pytest.raises(NotificationError, match="notification_idempotency_conflict"):
        bind(repo, suffix="other")
    with pytest.raises(NotificationError, match="notification_changed"):
        bind(repo, token="wrong-cas", revision="2")
    second = bind(repo, token="rotation", revision="1", suffix="two")
    assert second["device"]["revision"] == "2"
    with sqlite3.connect(repo.db_path) as connection:
        rows = repr(connection.execute("SELECT * FROM notification_devices").fetchall())
    assert (
        "push.example.test" not in rows and subscription()["keys"]["auth"] not in rows
    )
    with pytest.raises(NotificationError, match="notification_not_found"):
        repo.lookup_operation("other", "bind-one")


def test_binding_requires_configured_origin_exact_keys_and_real_curve_point(setup):
    repo, _, _ = setup
    for value in (
        {**subscription(), "endpoint": "http://push.example.test/send/x"},
        {**subscription(), "endpoint": "https://push.example.test@evil.test/x"},
        {**subscription(), "endpoint": "https://127.0.0.1/x"},
        {**subscription(), "endpoint": "https://push.example.test:444/x"},
        {**subscription(), "endpoint": "https://push.example.test/x#private"},
        {**subscription(), "token": "secret"},
        {**subscription(), "keys": {"p256dh": "A" * 87, "auth": "YQ"}},
    ):
        with pytest.raises(NotificationError):
            repo.bind_device(
                OWNER,
                DEVICE,
                client_token="bad",
                expected_revision=None,
                subscription=value,
            )
    assert repo.devices(OWNER)["devices"] == []


def test_preferences_are_explicit_cas_and_immutable_receipts(setup):
    repo, _, _ = setup
    assert repo.preferences(OWNER)["revision"] == "0"
    saved = enable(repo)
    assert saved["preferences"]["revision"] == "1"
    assert enable(repo)["replayed"] is True
    with pytest.raises(NotificationError, match="notification_changed"):
        repo.save_preferences(
            OWNER,
            client_token="late",
            expected_revision="0",
            preferences=NotificationPreferences(OWNER),
        )
    assert repo.preferences("other")["enabled"] is False


def test_projection_advances_original_inbox_cursor_atomically_and_does_not_replay_history(
    setup,
):
    repo, inbox, _ = setup
    reconcile(inbox, occurrence(source_id="before-subscribe"))
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence(source_id="after-subscribe"))
    assert repo.project(OWNER) == 1
    assert repo.project(OWNER) == 0
    claims = repo.claim(limit=32)
    assert (
        len(claims) == 1
        and claims[0]["device_revision"] == 1
        and claims[0]["attempt"] == 0
    )
    assert "before-subscribe" not in repr(claims)
    assert len(inbox.page(OWNER)["items"]) == 2
    with sqlite3.connect(repo.db_path) as connection:
        assert (
            connection.execute("SELECT count(*) FROM notification_outbox").fetchone()[0]
            == 1
        )


def test_projection_insert_cursor_failure_rolls_back_together(setup, monkeypatch):
    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    original = repo._insert_notice

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise sqlite3.OperationalError("PRIVATE_ENDPOINT")

    monkeypatch.setattr(repo, "_insert_notice", fail)
    with pytest.raises(NotificationError) as error:
        repo.project(OWNER)
    assert "PRIVATE" not in str(error.value)
    with sqlite3.connect(repo.db_path) as connection:
        assert (
            connection.execute("SELECT count(*) FROM notification_outbox").fetchone()[0]
            == 0
        )
    monkeypatch.setattr(repo, "_insert_notice", original)
    assert repo.project(OWNER) == 1


def test_partial_inbox_occurrence_is_queued_for_exact_source_revalidation(setup):
    repo, inbox, clock = setup
    bind(repo)
    enable(repo)
    item = occurrence()
    reconcile(inbox, item, status="partial")
    assert repo.project(OWNER) == 1
    claim = repo.claim(limit=1)[0]
    assert (
        repo.prepare_send(
            claim,
            actor_authorized=True,
            source_authorized=True,
            source_current=True,
        )
        is None
    )
    with sqlite3.connect(repo.db_path) as connection:
        due, attempt = connection.execute(
            "SELECT next_attempt_s,attempt FROM notification_outbox"
        ).fetchone()
    assert attempt == 0
    reconcile(inbox, item, status="ok")
    clock[0] = due
    fresh_claim = repo.claim(limit=1)[0]
    assert (
        repo.prepare_send(
            fresh_claim,
            actor_authorized=True,
            source_authorized=True,
            source_current=True,
        )
        is not None
    )
    assert repo.project(OWNER) == 0


def test_two_connections_only_claim_one_delivery_and_stale_completion_cannot_win(setup):
    repo, inbox, clock = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: repo.claim(limit=1), range(8)))
    claims = [claim for batch in results for claim in batch]
    assert len(claims) == 1
    first = claims[0]
    assert (
        repo.prepare_send(
            first,
            actor_authorized=True,
            source_authorized=True,
            source_current=True,
        )
        is not None
    )
    clock[0] += 31
    second = repo.claim(limit=1)[0]
    assert second["generation"] > first["generation"] and second["attempt"] == 1
    assert (
        repo.prepare_send(
            second,
            actor_authorized=True,
            source_authorized=True,
            source_current=True,
        )
        is not None
    )
    with sqlite3.connect(repo.db_path) as connection:
        assert connection.execute(
            "SELECT attempt FROM notification_outbox"
        ).fetchone() == (2,)
    assert repo.finish(first, "accepted") is False
    assert repo.finish(second, "accepted") is True
    assert repo.claim(limit=32) == ()


def test_gone_applies_only_to_exact_device_revision_and_keeps_old_receipt(setup):
    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    claim = repo.claim(limit=1)[0]
    assert (
        repo.prepare_send(
            claim,
            actor_authorized=True,
            source_authorized=True,
            source_current=True,
        )
        is not None
    )
    bind(repo, token="new-binding", revision="1", suffix="two")
    assert repo.finish(claim, "gone") is True
    assert repo.devices(OWNER)["devices"][0]["enabled"] is True
    assert repo.devices(OWNER)["devices"][0]["revision"] == "2"
    assert repo.lookup_operation(OWNER, "bind-one")["device"]["revision"] == "1"


def test_read_resolved_disabled_and_expired_items_do_not_get_claimed(setup):
    repo, inbox, clock = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    item = inbox.page(OWNER)["items"][0]
    inbox.mark_read(OWNER, item.item_id, "read")
    assert repo.project(OWNER) == 0
    reconcile(inbox, occurrence(source_id="old", occurred_at="2000-01-01T00:00:00Z"))
    assert repo.project(OWNER) == 0
    reconcile(inbox, occurrence(source_id="new"))
    assert repo.project(OWNER) == 1
    clock[0] += 86401
    assert repo.claim(limit=32) == ()


def test_bounded_projection_and_claim_reject_bool_and_do_not_starve_other_devices(
    setup,
):
    repo, inbox, _ = setup
    bind(repo)
    bind(repo, OTHER_DEVICE, "bind-two", suffix="two")
    enable(repo)
    for start in range(0, 70, 32):
        reconcile(
            inbox,
            *(
                replace(occurrence(), source_id=f"run-{i}")
                for i in range(start, min(start + 32, 70))
            ),
        )
    for _ in range(6):
        assert repo.project(OWNER, limit=32) <= 32
    with sqlite3.connect(repo.db_path) as connection:
        counts = connection.execute(
            "SELECT device_id,count(*) FROM notification_outbox GROUP BY device_id"
        ).fetchall()
    assert sorted(count for _, count in counts) == [70, 70]
    assert len(repo.claim(limit=32)) == 32
    for value in (True, 0, 33):
        with pytest.raises(NotificationError):
            repo.project(OWNER, limit=value)
        with pytest.raises(NotificationError):
            repo.claim(limit=value)


def test_read_api_uses_read_only_connections_without_key_or_maintenance(setup):
    repo, _, _ = setup
    bind(repo)
    readonly = NotificationRepository(repo.db_path, key=None)
    before = Path(repo.db_path).read_bytes()
    assert readonly.devices(OWNER)["devices"][0]["device_id"] == DEVICE
    assert readonly.lookup_operation(OWNER, "bind-one")["device"]["revision"] == "1"
    assert Path(repo.db_path).read_bytes() == before
    with pytest.raises(NotificationError):
        bind(readonly, OTHER_DEVICE, token="no-key", suffix="two")


def test_revocation_advances_binding_revision_and_old_cas_cannot_reenable(setup):
    repo, _, _ = setup
    bind(repo)
    revoked = repo.revoke_device(
        OWNER, DEVICE, client_token="revoke", expected_revision="1"
    )
    assert revoked["device"]["revision"] == "2"
    assert (
        repo.revoke_device(OWNER, DEVICE, client_token="revoke", expected_revision="1")[
            "replayed"
        ]
        is True
    )
    with pytest.raises(NotificationError, match="notification_changed"):
        bind(repo, token="old-cas", revision="1")


def test_reenable_device_and_preferences_start_at_current_watermark(setup):
    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    repo.revoke_device(OWNER, DEVICE, client_token="off", expected_revision="1")
    reconcile(inbox, occurrence(source_id="while-device-disabled"))
    bind(repo, token="on", revision="2")
    assert repo.project(OWNER) == 0
    repo.save_preferences(
        OWNER,
        client_token="off-pref",
        expected_revision="1",
        preferences=NotificationPreferences(OWNER),
    )
    reconcile(inbox, occurrence(source_id="while-preferences-disabled"))
    repo.save_preferences(
        OWNER,
        client_token="on-pref",
        expected_revision="2",
        preferences=NotificationPreferences(OWNER, enabled=True),
    )
    assert repo.project(OWNER) == 0
    reconcile(inbox, occurrence(source_id="after-reenable"))
    assert repo.project(OWNER) == 1


def test_noncanonical_base64_and_unconfigured_origin_are_rejected(setup):
    repo, _, _ = setup
    value = subscription()
    # The low four bits are padding; a permissive decoder accepts both spellings.
    value["keys"]["auth"] = value["keys"]["auth"][:-1] + "R"
    with pytest.raises(NotificationError, match="invalid_notification_subscription"):
        repo.bind_device(
            OWNER,
            DEVICE,
            client_token="alternate-encoding",
            expected_revision=None,
            subscription=value,
        )
    with pytest.raises(NotificationError, match="invalid_notification_push_origin"):
        NotificationRepository(
            repo.db_path, allowed_push_origins=("https://127.0.0.1",)
        )


def test_preferences_require_real_timezone_and_corrupt_receipt_never_leaks(setup):
    repo, _, _ = setup
    with pytest.raises(NotificationError, match="invalid_notification_timezone"):
        repo.save_preferences(
            OWNER,
            client_token="zone",
            expected_revision="0",
            preferences=NotificationPreferences(OWNER, timezone="Imaginary/Missing"),
        )
    bind(repo)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute(
            "UPDATE notification_operation_receipts SET result=?",
            ('{"endpoint":"PRIVATE_SUBSCRIPTION"}',),
        )
    with pytest.raises(NotificationError, match="notification_record_invalid") as error:
        repo.lookup_operation(OWNER, "bind-one")
    assert "PRIVATE" not in str(error.value)


def test_revision_exhaustion_has_stable_error_and_never_wraps(setup):
    repo, _, _ = setup
    bind(repo)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE notification_devices SET revision=?", (2**53 - 1,))
    with pytest.raises(NotificationError, match="notification_revision_exhausted"):
        repo.revoke_device(
            OWNER,
            DEVICE,
            client_token="overflow",
            expected_revision=str(2**53 - 1),
        )


def test_preparation_decrypts_only_current_claim_and_rechecks_read_marker(setup):
    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    claim = repo.claim(limit=1)[0]
    item = inbox.page(OWNER)["items"][0]
    inbox.mark_read(OWNER, item.item_id, "read-before-send")
    assert (
        repo.prepare_send(
            claim,
            actor_authorized=True,
            source_authorized=True,
            source_current=True,
        )
        is None
    )
    assert repo.claim(limit=1) == ()


def test_preparation_fences_rebind_and_authenticates_ciphertext(setup):
    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    old = repo.claim(limit=1)[0]
    bind(repo, token="rotate", revision="1", suffix="two")
    assert (
        repo.prepare_send(
            old,
            actor_authorized=True,
            source_authorized=True,
            source_current=True,
        )
        is None
    )
    reconcile(inbox, occurrence(source_id="after-rotate"))
    repo.project(OWNER)
    claim = repo.claim(limit=1)[0]
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute(
            "UPDATE notification_devices SET subscription_cipher=?", (b"z" * 64,)
        )
    with pytest.raises(
        NotificationError, match="notification_subscription_unavailable"
    ):
        repo.prepare_send(
            claim,
            actor_authorized=True,
            source_authorized=True,
            source_current=True,
        )


def test_preparation_is_once_per_lease_and_suppression_does_not_spend_send_budget(
    setup,
):
    repo, inbox, clock = setup
    bind(repo)
    repo.save_preferences(
        OWNER,
        client_token="quiet",
        expected_revision="0",
        preferences=NotificationPreferences(
            OWNER,
            enabled=True,
            quiet_enabled=True,
            quiet_start_minute=0,
            quiet_end_minute=120,
        ),
    )
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    for _ in range(9):
        claim = repo.claim(limit=1)[0]
        assert (
            repo.prepare_send(
                claim,
                actor_authorized=True,
                source_authorized=True,
                source_current=True,
            )
            is None
        )
        clock[0] += 61
    with sqlite3.connect(repo.db_path) as connection:
        assert connection.execute(
            "SELECT attempt FROM notification_outbox"
        ).fetchone() == (0,)
    repo.save_preferences(
        OWNER,
        client_token="unquiet",
        expected_revision="1",
        preferences=NotificationPreferences(OWNER, enabled=True),
    )
    claim = repo.claim(limit=1)[0]
    send = repo.prepare_send(
        claim,
        actor_authorized=True,
        source_authorized=True,
        source_current=True,
    )
    assert (
        send.subscription == subscription()
        and send.payload["notification_id"] == claim["notification_id"]
    )
    assert "push.example.test" not in repr(send)
    assert (
        repo.prepare_send(
            claim,
            actor_authorized=True,
            source_authorized=True,
            source_current=True,
        )
        is None
    )


def test_expired_lease_cannot_finalize_at_exact_deadline(setup):
    repo, inbox, clock = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    claim = repo.claim(limit=1)[0]
    clock[0] = claim["lease_until_s"]
    assert repo.finish(claim, "accepted") is False


def test_backup_rejects_notification_data_drift_even_with_routes_off(setup, tmp_path):
    from hub.infrastructure.platform_backup import BackupError, PlatformBackupService

    repo, _, _ = setup
    bind(repo)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE notification_devices SET owner_id=''")
    with pytest.raises(BackupError):
        PlatformBackupService().create_backup(
            repo.db_path,
            tmp_path / "artifacts",
            tmp_path / "invalid-backup",
        )
    assert not (tmp_path / "invalid-backup").exists()


def test_migration_holds_writer_during_snapshot_and_rolls_back_ddl(
    tmp_path, monkeypatch
):
    from hub.infrastructure import notification_schema
    from hub.infrastructure.platform_backup import PlatformBackupService

    path, artifacts = tmp_path / "platform.db", tmp_path / "artifacts"
    PlatformRepository(path).init()
    artifacts.mkdir()
    WorkbenchInboxRepository(path).migrate(
        enabled=True,
        artifact_root=artifacts,
        backup_root=tmp_path / "inbox",
    )
    repo = NotificationRepository(path)
    original = PlatformBackupService._create_backup_under_barrier

    def capture(self, db, source, target):
        with sqlite3.connect(db, timeout=0) as other:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("UPDATE meta SET value=value WHERE key='schema_version'")
        return original(self, db, source, target)

    def fail(connection):
        connection.execute(notification_schema.DDL["notification_schema_meta"])
        raise sqlite3.OperationalError("PRIVATE_PATH")

    monkeypatch.setattr(PlatformBackupService, "_create_backup_under_barrier", capture)
    monkeypatch.setattr(notification_schema, "install", fail)
    with pytest.raises(NotificationError):
        repo.migrate(
            enabled=True, artifact_root=artifacts, backup_root=tmp_path / "before-fault"
        )
    assert (tmp_path / "before-fault" / "platform.db").is_file()
    with sqlite3.connect(path) as connection:
        assert not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name LIKE 'notification_%'"
        ).fetchall()


def test_corrupt_subscription_preparation_failure_eventually_exhausts(setup):
    repo, inbox, clock = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(
            "UPDATE notification_devices SET subscription_cipher=?", (b"z" * 64,)
        )
    for attempt in range(1, 9):
        claim = repo.claim(limit=1)[0]
        with pytest.raises(NotificationError):
            repo.prepare_send(
                claim,
                actor_authorized=True,
                source_authorized=True,
                source_current=True,
            )
        assert repo.finish(claim, "failed") is True
        with sqlite3.connect(repo.db_path) as conn:
            saved = conn.execute(
                "SELECT attempt,next_attempt_s,state FROM notification_outbox"
            ).fetchone()
        assert saved[0] == attempt
        clock[0] = saved[1] + 1
    assert saved[2] == "exhausted" and repo.claim(limit=1) == ()


def test_exhausted_claim_generation_cannot_block_other_notifications(setup):
    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence(source_id="first"))
    reconcile(inbox, occurrence(source_id="second"))
    repo.project(OWNER)
    with sqlite3.connect(repo.db_path) as conn:
        first = conn.execute(
            "SELECT notification_id FROM notification_outbox ORDER BY notification_id LIMIT 1"
        ).fetchone()[0]
        conn.execute(
            "UPDATE notification_outbox SET generation=? WHERE notification_id=?",
            (2**53 - 1, first),
        )
    claims = repo.claim(limit=32)
    assert len(claims) == 1 and claims[0]["notification_id"] != first
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute(
            "SELECT state FROM notification_outbox WHERE notification_id=?", (first,)
        ).fetchone() == ("exhausted",)


def test_gone_revokes_even_last_representable_device_revision(setup):
    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    revision = 2**53 - 1
    raw = repo._json(subscription()).encode()
    cipher = repo._box.encrypt(raw, repo._aad(OWNER, DEVICE, revision))
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(
            "UPDATE notification_devices SET revision=?,subscription_cipher=?",
            (revision, cipher),
        )
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    claim = repo.claim(limit=1)[0]
    assert repo.prepare_send(
        claim, actor_authorized=True, source_authorized=True, source_current=True
    )
    assert repo.finish(claim, "gone") is True
    assert repo.devices(OWNER)["devices"][0]["enabled"] is False
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute(
            "SELECT subscription_cipher FROM notification_devices"
        ).fetchone() == (None,)


def test_snapshot_rejects_occurrence_and_reason_code_drift(setup):
    from hub.infrastructure.notification_schema import validate_snapshot

    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE notification_outbox SET occurred_s=occurred_s+1")
        with pytest.raises(
            sqlite3.DatabaseError, match="invalid notification snapshot"
        ):
            validate_snapshot(conn)
        conn.execute(
            "UPDATE notification_outbox SET occurred_s=occurred_s-1,reason_code=?",
            ("PRIVATE_SUBSCRIPTION",),
        )
        with pytest.raises(
            sqlite3.DatabaseError, match="invalid notification snapshot"
        ):
            validate_snapshot(conn)


def test_read_claim_uses_leased_metadata_instead_of_untrusted_claim_fields(setup):
    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    claim = repo.claim(limit=1)[0]
    original = repo.read_claim(claim)
    forged = claim | {
        "owner_id": "other",
        "device_id": OTHER_DEVICE,
        "item_id": "wbi_" + "0" * 32,
        "source_event_id": "foreign",
        "source_scope_id": "foreign",
        "notice_class": "foreign",
        "device_revision": 500,
        "occurred_s": 0,
        "expires_s": 1,
    }
    assert repo.read_claim(forged) == original
    assert original["owner_id"] == OWNER and original["device_id"] == DEVICE
    assert set(original) == {
        "notification_id",
        "owner_id",
        "device_id",
        "device_revision",
        "item_id",
        "source_event_id",
        "source_scope_id",
        "notice_class",
        "occurred_s",
        "expires_s",
    }
    assert not {"subscription", "lease_token", "subscription_cipher"} & set(original)


def test_read_claim_requires_current_generation_token_and_unexpired_lease(setup):
    repo, inbox, clock = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    claim = repo.claim(limit=1)[0]
    for forged in (
        claim | {"lease_token": "0" * 32},
        claim | {"generation": True},
        claim | {"generation": claim["generation"] + 1},
        claim | {"notification_id": "missing"},
    ):
        assert repo.read_claim(forged) is None
    clock[0] = claim["lease_until_s"]
    assert repo.read_claim(claim) is None
    current = repo.claim(limit=1)[0]
    assert repo.read_claim(claim) is None
    assert repo.read_claim(current) is not None


def test_read_claim_is_query_only_and_does_not_refresh_delivery_lease(
    setup, monkeypatch
):
    repo, inbox, _ = setup
    bind(repo)
    enable(repo)
    reconcile(inbox, occurrence())
    repo.project(OWNER)
    claim = repo.claim(limit=1)[0]
    before = repo.db_path.read_bytes()
    original = repo._connect
    observed = []

    def connect(*, read_only=False):
        connection = original(read_only=read_only)
        observed.append(
            (read_only, connection.execute("PRAGMA query_only").fetchone()[0])
        )
        return connection

    monkeypatch.setattr(repo, "_connect", connect)
    assert repo.read_claim(claim) is not None
    assert observed == [(True, 1)]
    assert repo.db_path.read_bytes() == before
