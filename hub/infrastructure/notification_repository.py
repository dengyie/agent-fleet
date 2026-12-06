"""Durable notification ledger; source authority remains Workbench inbox."""

from __future__ import annotations

import hashlib
import math
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidTag

from fleet_core.session.crypto import AeadBox
from hub.domain.notifications import (
    MAX_BATCH,
    MAX_DEVICES,
    MAX_EVENT_AGE_S,
    MAX_REVISION,
    NotificationError,
    NotificationFacts,
    NotificationPreferences,
    assess_notification,
    next_attempt_s,
    notification_payload,
    source_event_id,
    source_scope_id,
    validate_device_id,
)
from hub.domain.workbench_inbox import InboxError, validate_actor
from hub.infrastructure import notification_schema as schema
from hub.infrastructure.notification_codec import (
    canonical_json,
    decode_preferences,
    decode_receipt,
    parse_json,
    parse_subscription,
    preferences_snapshot,
    validate_preferences,
    validate_push_origin,
)
from hub.platform.artifact_lock import artifact_snapshot_barrier


@dataclass(frozen=True, repr=False)
class NotificationSend:
    """Ephemeral last-mile transport material; never serialize or log this DTO."""

    notification_id: str
    subscription: dict
    payload: dict
    ttl: int


class NotificationRepository:
    def __init__(self, db_path, *, key=None, clock=time.time, allowed_push_origins=()):
        self.db_path = Path(db_path)
        self._box = AeadBox(key) if type(key) is bytes and len(key) == 32 else None
        self._clock = clock
        if (
            type(allowed_push_origins) not in (list, tuple)
            or len(allowed_push_origins) > 32
        ):
            raise NotificationError("invalid_notification_push_origin")
        self.allowed_push_origins = tuple(
            validate_push_origin(value) for value in allowed_push_origins
        )

    def _now(self):
        try:
            value = self._clock()
            if (
                type(value) not in (int, float)
                or not math.isfinite(value)
                or not 0 <= value <= 253402300799
            ):
                raise ValueError()
            return float(value)
        except (TypeError, ValueError, OverflowError):
            raise NotificationError("notification_clock_unavailable", 503) from None

    def _connect(self, *, read_only=False):
        if self.db_path.is_symlink() or not self.db_path.is_file():
            raise NotificationError("notification_store_unavailable", 503)
        try:
            conn = sqlite3.connect(
                self.db_path.resolve().as_uri()
                + ("?mode=ro" if read_only else "?mode=rw"),
                uri=True,
                isolation_level=None,
                timeout=10,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            if read_only:
                conn.execute("PRAGMA query_only=ON")
            return conn
        except sqlite3.Error:
            raise NotificationError("notification_store_unavailable", 503) from None

    @contextmanager
    def _transaction(self, *, write=False, initialized=True):
        conn = None
        try:
            conn = self._connect(read_only=not write)
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if initialized and not schema.inspect_schema(conn):
                raise NotificationError("notification_store_unavailable", 503)
            yield conn
            conn.commit()
        except NotificationError:
            raise
        except (sqlite3.Error, OSError, TypeError, ValueError, InboxError):
            raise NotificationError("notification_store_unavailable", 503) from None
        finally:
            if conn is not None:
                if conn.in_transaction:
                    conn.rollback()
                conn.close()

    def migrate(self, *, enabled=False, artifact_root=None, backup_root=None):
        if enabled is False:
            return False
        if enabled is not True:
            raise NotificationError("invalid_notification_migration_gate")
        with self._transaction(initialized=False) as conn:
            self._base_schema(conn)
            if schema.inspect_schema(conn):
                return False
        if artifact_root is None or backup_root is None:
            raise NotificationError("notification_backup_required", 503)
        from hub.infrastructure.platform_backup import PlatformBackupService

        # Artifact publication always precedes the DB writer fence. A backup
        # reader sees the committed pre-DDL state while this writer closes the
        # gap between that snapshot and the schema install.
        with artifact_snapshot_barrier(Path(artifact_root)):
            with self._transaction(write=True, initialized=False) as conn:
                self._base_schema(conn)
                if schema.inspect_schema(conn):
                    return False
                try:
                    PlatformBackupService()._create_backup_under_barrier(
                        self.db_path, Path(artifact_root), Path(backup_root)
                    )
                except Exception:
                    raise NotificationError("notification_backup_failed", 503) from None
                return schema.install(conn)

    @staticmethod
    def _base_schema(conn):
        from hub.infrastructure.workbench_inbox_repository import (
            WorkbenchInboxRepository,
            inspect_inbox_schema,
        )

        WorkbenchInboxRepository._base_schema(conn)
        inspect_inbox_schema(conn)

    @staticmethod
    def _strict_token(value):
        if (
            type(value) is not str
            or not 1 <= len(value) <= 128
            or value != value.strip()
            or any(
                ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF
                for char in value
            )
        ):
            raise NotificationError("invalid_notification_token")
        return value

    @staticmethod
    def _revision(value, *, zero=False):
        if (
            type(value) is not str
            or not value.isascii()
            or not value.isdigit()
            or len(value) > 16
            or str(int(value)) != value
            or (not zero and value == "0")
            or int(value) >= 2**53
        ):
            raise NotificationError("invalid_notification_revision")
        return value

    def _require_box(self):
        if self._box is None:
            raise NotificationError("notification_key_unavailable", 503)

    @staticmethod
    def _digest(value):
        return hashlib.sha256(value).hexdigest()

    def _subscription(self, value):
        return parse_subscription(value, allowed_origins=self.allowed_push_origins)

    @staticmethod
    def _json(value):
        return canonical_json(value)

    @staticmethod
    def _next_revision(current):
        if not 0 <= current < MAX_REVISION:
            raise NotificationError("notification_revision_exhausted", 409)
        return current + 1

    @staticmethod
    def _aad(owner, device, revision):
        return canonical_json(
            ["notification-subscription", 1, owner, device, revision]
        ).encode("ascii")

    def _operation(self, conn, owner, token, kind, binding):
        row = conn.execute(
            "SELECT * FROM notification_operation_receipts WHERE owner_id=? AND token_digest=?",
            (owner, self._digest(token.encode())),
        ).fetchone()
        if row is None:
            return None
        if row["binding_digest"] != binding or row["kind"] != kind:
            raise NotificationError("notification_idempotency_conflict", 409)
        return decode_receipt(owner, kind, row["result"]) | {"replayed": True}

    def _record_operation(self, conn, owner, token, kind, binding, result, now):
        conn.execute(
            "INSERT INTO notification_operation_receipts VALUES(?,?,?,?,?,?)",
            (
                owner,
                self._digest(token.encode()),
                binding,
                kind,
                self._json(result),
                now,
            ),
        )
        return result | {"replayed": False}

    @staticmethod
    def _public_device(row):
        return {
            "device_id": row["device_id"],
            "revision": str(row["revision"]),
            "enabled": bool(row["enabled"]),
            "created_s": row["created_s"],
            "updated_s": row["updated_s"],
        }

    def devices(self, owner):
        self._owner(owner)
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT device_id,revision,enabled,created_s,updated_s FROM notification_devices "
                "WHERE owner_id=? ORDER BY device_id LIMIT 16",
                (owner,),
            ).fetchall()
            return {"devices": [self._public_device(row) for row in rows]}

    def _device(self, conn, owner, device):
        row = conn.execute(
            "SELECT * FROM notification_devices WHERE owner_id=? AND device_id=?",
            (owner, device),
        ).fetchone()
        if row is None:
            raise NotificationError("notification_not_found", 404)
        return row

    def bind_device(
        self, owner, device_id, *, client_token, expected_revision, subscription
    ):
        self._owner(owner)
        validate_device_id(device_id)
        self._require_box()
        self._strict_token(client_token)
        if expected_revision is not None:
            self._revision(expected_revision, zero=True)
        sub = self._subscription(subscription)
        now = self._now()
        digest = self._digest(self._json(sub).encode())
        endpoint_digest = self._digest(sub["endpoint"].encode())
        binding = self._digest(
            f"{owner}\0{device_id}\0{expected_revision}\0{digest}".encode()
        )
        with self._transaction(write=True) as conn:
            replay = self._operation(conn, owner, client_token, "bind", binding)
            if replay is not None:
                return replay
            row = conn.execute(
                "SELECT * FROM notification_devices WHERE owner_id=? AND device_id=?",
                (owner, device_id),
            ).fetchone()
            current = "0" if row is None else str(row["revision"])
            if (expected_revision is None and row is not None) or (
                expected_revision is not None and expected_revision != current
            ):
                raise NotificationError("notification_changed", 409)
            if (
                row is None
                and conn.execute(
                    "SELECT count(*) FROM notification_devices WHERE owner_id=?",
                    (owner,),
                ).fetchone()[0]
                >= MAX_DEVICES
            ):
                raise NotificationError("notification_device_limit", 429)
            if conn.execute(
                "SELECT 1 FROM notification_devices WHERE endpoint_digest=? AND enabled=1 AND (owner_id<>? OR device_id<>?)",
                (endpoint_digest, owner, device_id),
            ).fetchone():
                raise NotificationError("notification_subscription_conflict", 409)
            first = conn.execute(
                "SELECT coalesce(max(inbox_cursor),0) FROM workbench_inbox_items WHERE owner_id=?",
                (owner,),
            ).fetchone()[0]
            revision = self._next_revision(int(current))
            cipher = self._box.encrypt(
                self._json(sub).encode(), self._aad(owner, device_id, revision)
            )
            if row is None:
                conn.execute(
                    "INSERT INTO notification_devices VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        owner,
                        device_id,
                        revision,
                        1,
                        first,
                        first,
                        digest,
                        endpoint_digest,
                        cipher,
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    "UPDATE notification_devices SET revision=?,enabled=1,subscription_digest=?,endpoint_digest=?,subscription_cipher=?,"
                    "first_cursor=?,processed_cursor=?,updated_s=? WHERE owner_id=? AND device_id=?",
                    (
                        revision,
                        digest,
                        endpoint_digest,
                        cipher,
                        row["first_cursor"] if row["enabled"] else first,
                        row["processed_cursor"] if row["enabled"] else first,
                        now,
                        owner,
                        device_id,
                    ),
                )
            result = {
                "device": {
                    "device_id": device_id,
                    "revision": str(revision),
                    "enabled": True,
                    "created_s": now if row is None else row["created_s"],
                    "updated_s": now,
                }
            }
            return self._record_operation(
                conn, owner, client_token, "bind", binding, result, now
            )

    def revoke_device(self, owner, device_id, *, client_token, expected_revision):
        self._owner(owner)
        validate_device_id(device_id)
        self._strict_token(client_token)
        self._revision(expected_revision)
        now = self._now()
        binding = self._digest(f"{owner}\0{device_id}\0{expected_revision}".encode())
        with self._transaction(write=True) as conn:
            replay = self._operation(conn, owner, client_token, "revoke", binding)
            if replay is not None:
                return replay
            row = self._device(conn, owner, device_id)
            if str(row["revision"]) != expected_revision:
                raise NotificationError("notification_changed", 409)
            revision = self._next_revision(row["revision"])
            conn.execute(
                "UPDATE notification_devices SET revision=?,enabled=0,subscription_cipher=NULL,updated_s=? WHERE owner_id=? AND device_id=?",
                (revision, now, owner, device_id),
            )
            result = {
                "device": {
                    "device_id": device_id,
                    "revision": str(revision),
                    "enabled": False,
                    "created_s": row["created_s"],
                    "updated_s": now,
                }
            }
            return self._record_operation(
                conn, owner, client_token, "revoke", binding, result, now
            )

    def preferences(self, owner):
        self._owner(owner)
        with self._transaction() as conn:
            revision, preferences = self._preferences(conn, owner)
            return {
                "owner_id": owner,
                "revision": str(revision),
                **preferences_snapshot(preferences),
            }

    @staticmethod
    def _preferences(conn, owner):
        row = conn.execute(
            "SELECT revision,snapshot FROM notification_preferences WHERE owner_id=?",
            (owner,),
        ).fetchone()
        if row is None:
            return 0, NotificationPreferences(owner)
        return row["revision"], decode_preferences(owner, parse_json(row["snapshot"]))

    def save_preferences(self, owner, *, client_token, expected_revision, preferences):
        self._owner(owner)
        self._strict_token(client_token)
        self._revision(expected_revision, zero=True)
        if (
            type(preferences) is not NotificationPreferences
            or preferences.owner_id != owner
        ):
            raise NotificationError()
        validate_preferences(preferences)
        now = self._now()
        snapshot = preferences_snapshot(preferences)
        binding = self._digest(
            self._json(
                {"snapshot": snapshot, "expected_revision": expected_revision}
            ).encode()
        )
        with self._transaction(write=True) as conn:
            replay = self._operation(conn, owner, client_token, "preferences", binding)
            if replay is not None:
                return replay
            current_revision, previous = self._preferences(conn, owner)
            current = str(current_revision)
            if current != expected_revision:
                raise NotificationError("notification_changed", 409)
            revision = self._next_revision(current_revision)
            conn.execute(
                "INSERT INTO notification_preferences VALUES(?,?,?,?) ON CONFLICT(owner_id) DO UPDATE SET revision=excluded.revision,snapshot=excluded.snapshot,updated_s=excluded.updated_s",
                (owner, revision, self._json(snapshot), now),
            )
            if preferences.enabled and not previous.enabled:
                watermark = conn.execute(
                    "SELECT coalesce(max(inbox_cursor),0) FROM workbench_inbox_items WHERE owner_id=?",
                    (owner,),
                ).fetchone()[0]
                conn.execute(
                    "UPDATE notification_devices SET first_cursor=?,processed_cursor=? WHERE owner_id=?",
                    (watermark, watermark, owner),
                )
            if not preferences.enabled:
                # Closing a preference lifetime cannot revive queued history
                # when it is opened again. In-flight provider responses remain
                # metadata and cannot alter source objects.
                conn.execute(
                    "UPDATE notification_outbox SET state='suppressed',send_started=0,lease_token=NULL,lease_until_s=NULL,"
                    "reason_code='notification_disabled',updated_s=? WHERE owner_id=? AND state IN ('pending','leased')",
                    (now, owner),
                )
            result = {
                "preferences": {
                    "owner_id": owner,
                    "revision": str(revision),
                    **snapshot,
                }
            }
            return self._record_operation(
                conn, owner, client_token, "preferences", binding, result, now
            )

    def lookup_operation(self, owner, client_token):
        self._owner(owner)
        self._strict_token(client_token)
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT kind,result FROM notification_operation_receipts WHERE owner_id=? AND token_digest=?",
                (owner, self._digest(client_token.encode())),
            ).fetchone()
            if row is None:
                raise NotificationError("notification_not_found", 404)
            return decode_receipt(owner, row["kind"], row["result"]) | {
                "replayed": True
            }

    @staticmethod
    def _owner(value):
        try:
            validate_actor(value)
        except InboxError:
            raise NotificationError("invalid_notification_owner") from None

    @staticmethod
    def _occurred(item):
        try:
            return datetime.fromisoformat(
                item["occurred_at"][:-1] + "+00:00"
            ).timestamp()
        except (ValueError, TypeError, OverflowError):
            raise NotificationError("notification_record_invalid", 503) from None

    def _insert_notice(self, conn, owner, device, item, now):
        occurrence = (
            item["source_kind"],
            item["source_id"],
            item["occurrence_revision"],
            item["notice_class"],
        )
        event = source_event_id(owner, *occurrence)
        scope = source_scope_id(owner, item["source_kind"], item["source_id"])
        notification = "ntf_" + secrets.token_hex(16)
        occurred = self._occurred(item)
        expires = occurred + MAX_EVENT_AGE_S
        inserted = conn.execute(
            "INSERT OR IGNORE INTO notification_outbox VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                notification,
                owner,
                device["device_id"],
                device["revision"],
                item["item_id"],
                event,
                scope,
                item["notice_class"],
                "pending",
                0,
                0,
                0,
                None,
                None,
                now,
                occurred,
                expires,
                now,
                now,
                "",
            ),
        )
        return inserted.rowcount

    def project(self, owner, *, limit=MAX_BATCH):
        self._owner(owner)
        if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
            raise NotificationError("invalid_notification_limit")
        now = self._now()
        with self._transaction(write=True) as conn:
            _revision, preferences = self._preferences(conn, owner)
            if not preferences.enabled:
                return 0
            devices = conn.execute(
                "SELECT * FROM notification_devices WHERE owner_id=? AND enabled=1 ORDER BY device_id LIMIT 16",
                (owner,),
            ).fetchall()
            cursor = conn.execute(
                "SELECT last_device_id FROM notification_projection_state WHERE owner_id=?",
                (owner,),
            ).fetchone()
            last = cursor[0] if cursor else ""
            devices = sorted(
                devices, key=lambda row: (row["device_id"] <= last, row["device_id"])
            )
            count = 0
            remaining = limit
            for position, device in enumerate(devices):
                quota = max(1, remaining // (len(devices) - position))
                rows = conn.execute(
                    "SELECT * FROM workbench_inbox_items WHERE owner_id=? AND inbox_cursor>? ORDER BY inbox_cursor LIMIT ?",
                    (owner, device["processed_cursor"], quota),
                ).fetchall()
                for row in rows:
                    if (
                        row["read_at"] is None
                        and row["resolved_at"] is None
                        and self._occurred(row) + MAX_EVENT_AGE_S > now
                    ):
                        # A bounded original-source page may be partial. Queue
                        # its known occurrence before advancing the cursor;
                        # prepare_send still requires exact fresh authority.
                        count += self._insert_notice(conn, owner, device, row, now)
                remaining -= len(rows)
                if rows:
                    conn.execute(
                        "UPDATE notification_devices SET processed_cursor=? WHERE owner_id=? AND device_id=?",
                        (rows[-1]["inbox_cursor"], owner, device["device_id"]),
                    )
                conn.execute(
                    "INSERT INTO notification_projection_state VALUES(?,?) ON CONFLICT(owner_id) DO UPDATE SET last_device_id=excluded.last_device_id",
                    (owner, device["device_id"]),
                )
                if remaining <= 0:
                    break
            return count

    def claim(self, *, limit=MAX_BATCH):
        if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
            raise NotificationError("invalid_notification_limit")
        now = self._now()
        out = []
        with self._transaction(write=True) as conn:
            rows = conn.execute(
                "SELECT * FROM notification_outbox WHERE (state='pending' AND next_attempt_s<=? OR state='leased' AND lease_until_s<=?) ORDER BY next_attempt_s,notification_id LIMIT ?",
                (now, now, limit),
            ).fetchall()
            for row in rows:
                if (
                    row["attempt"] >= 8
                    or row["expires_s"] <= now
                    or row["generation"] >= MAX_REVISION
                ):
                    conn.execute(
                        "UPDATE notification_outbox SET state='exhausted',send_started=0,lease_token=NULL,lease_until_s=NULL,reason_code='notification_expired',updated_s=? WHERE notification_id=?",
                        (now, row["notification_id"]),
                    )
                    continue
                token = secrets.token_hex(16)
                generation = self._next_revision(row["generation"])
                lease = min(now + 30, 253402300799)
                conn.execute(
                    "UPDATE notification_outbox SET state='leased',send_started=0,generation=?,lease_token=?,lease_until_s=?,updated_s=? WHERE notification_id=?",
                    (generation, token, lease, now, row["notification_id"]),
                )
                out.append(
                    dict(row)
                    | {
                        "send_started": 0,
                        "generation": generation,
                        "lease_token": token,
                        "lease_until_s": lease,
                    }
                )
        return tuple(out)

    @staticmethod
    def _claimed_row(conn, claim, now):
        if type(claim) is not dict or type(claim.get("generation")) is not int:
            return None
        row = conn.execute(
            "SELECT * FROM notification_outbox WHERE notification_id=?",
            (claim.get("notification_id"),),
        ).fetchone()
        if (
            row is None
            or row["state"] != "leased"
            or row["lease_token"] != claim.get("lease_token")
            or row["generation"] != claim["generation"]
            or (row["lease_until_s"] or 0) <= now
        ):
            return None
        return row

    def read_claim(self, claim):
        """Trusted metadata for original-source authorization, without secrets."""
        now = self._now()
        with self._transaction() as conn:
            row = self._claimed_row(conn, claim, now)
            if row is None:
                return None
            return {
                name: row[name]
                for name in (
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
                )
            }

    @staticmethod
    def _settle(conn, row, *, state, reason, now, due=None):
        conn.execute(
            "UPDATE notification_outbox SET state=?,send_started=0,lease_token=NULL,lease_until_s=NULL,"
            "reason_code=?,updated_s=?,next_attempt_s=? WHERE notification_id=?",
            (
                state,
                reason,
                now,
                row["next_attempt_s"] if due is None else due,
                row["notification_id"],
            ),
        )

    def prepare_send(
        self, claim, *, actor_authorized, source_authorized, source_current
    ):
        """Consume one current lease after the worker's original-source checks.

        The caller supplies only original authority verdicts. This final writer
        rereads local read/resolution, preference and binding fences and records
        a transport attempt before returning decrypted ephemeral material.
        Repeating this method on one lease never authorizes a second send.
        """
        if any(
            type(value) is not bool
            for value in (actor_authorized, source_authorized, source_current)
        ):
            raise NotificationError()
        now = self._now()
        with self._transaction(write=True) as conn:
            row = self._claimed_row(conn, claim, now)
            if row is None or row["send_started"]:
                return None
            device = self._device(conn, row["owner_id"], row["device_id"])
            item = conn.execute(
                "SELECT * FROM workbench_inbox_items WHERE owner_id=? AND item_id=?",
                (row["owner_id"], row["item_id"]),
            ).fetchone()
            if item is None:
                self._settle(
                    conn,
                    row,
                    state="suppressed",
                    reason="notification_forbidden",
                    now=now,
                )
                return None
            event = source_event_id(
                item["owner_id"],
                item["source_kind"],
                item["source_id"],
                item["occurrence_revision"],
                item["notice_class"],
            )
            scope = source_scope_id(
                item["owner_id"], item["source_kind"], item["source_id"]
            )
            if (
                event != row["source_event_id"]
                or scope != row["source_scope_id"]
                or item["notice_class"] != row["notice_class"]
                or self._occurred(item) != row["occurred_s"]
            ):
                raise NotificationError("notification_record_invalid", 503)
            _revision, preferences = self._preferences(conn, row["owner_id"])
            local = datetime.fromtimestamp(now, timezone.utc).astimezone(
                ZoneInfo(preferences.timezone)
            )
            facts = NotificationFacts(
                row["notification_id"],
                row["owner_id"],
                row["device_id"],
                str(row["device_revision"]),
                row["item_id"],
                event,
                scope,
                row["notice_class"],
                row["occurred_s"],
                actor_authorized,
                source_authorized,
                source_current and item["source_status"] == "ok",
                item["resolved_at"] is None,
                item["read_at"] is None,
                bool(device["enabled"])
                and device["revision"] == row["device_revision"],
                local.hour * 60 + local.minute,
            )
            decision = assess_notification(facts, preferences, now=now)
            if decision.action != "send":
                self._settle(
                    conn,
                    row,
                    state="pending" if decision.action == "defer" else "suppressed",
                    reason=decision.reason_code,
                    due=decision.not_before_s,
                    now=now,
                )
                return None
            if row["attempt"] >= 8:
                self._settle(
                    conn,
                    row,
                    state="exhausted",
                    reason="notification_retry_exhausted",
                    now=now,
                )
                return None
            self._require_box()
            try:
                raw = self._box.decrypt(
                    bytes(device["subscription_cipher"]),
                    self._aad(row["owner_id"], row["device_id"], device["revision"]),
                )
                if self._digest(raw) != device["subscription_digest"]:
                    raise ValueError()
                subscription = self._subscription(parse_json(raw))
                if (
                    self._digest(subscription["endpoint"].encode())
                    != device["endpoint_digest"]
                    or self._json(subscription).encode() != raw
                ):
                    raise ValueError()
            except (InvalidTag, ValueError, TypeError, UnicodeError):
                raise NotificationError(
                    "notification_subscription_unavailable", 503
                ) from None
            conn.execute(
                "UPDATE notification_outbox SET send_started=1,attempt=attempt+1,updated_s=? WHERE notification_id=?",
                (now, row["notification_id"]),
            )
            return NotificationSend(
                row["notification_id"],
                subscription,
                notification_payload(
                    row["notification_id"],
                    row["item_id"],
                    row["notice_class"],
                    preview=preferences.preview,
                ),
                max(1, min(MAX_EVENT_AGE_S, int(row["expires_s"] - now))),
            )

    def finish(self, claim, outcome):
        if type(claim) is not dict or outcome not in ("accepted", "gone", "failed"):
            return False
        now = self._now()
        with self._transaction(write=True) as conn:
            row = self._claimed_row(conn, claim, now)
            if row is None or (
                outcome in ("accepted", "gone") and not row["send_started"]
            ):
                return False
            if outcome == "accepted":
                state, reason = "accepted", ""
            elif outcome == "gone":
                state, reason = "suppressed", "notification_device_gone"
            else:
                attempt = row["attempt"] + int(not row["send_started"])
                if not row["send_started"]:
                    conn.execute(
                        "UPDATE notification_outbox SET attempt=? WHERE notification_id=?",
                        (min(8, attempt), row["notification_id"]),
                    )
                due = next_attempt_s(
                    row["notification_id"],
                    max(1, attempt),
                    now=now,
                    expires_s=row["expires_s"],
                )
                if due is None:
                    state, reason = "exhausted", "notification_retry_exhausted"
                else:
                    self._settle(
                        conn,
                        row,
                        state="pending",
                        reason="notification_transport_failed",
                        now=now,
                        due=due,
                    )
                    return True
            self._settle(conn, row, state=state, reason=reason, now=now)
            if outcome == "gone":
                # The last binding revision cannot wrap; disabling and
                # erasing its ciphertext still closes that lifetime forever.
                revision = min(MAX_REVISION, row["device_revision"] + 1)
                conn.execute(
                    "UPDATE notification_devices SET revision=?,enabled=0,subscription_cipher=NULL,updated_s=? WHERE owner_id=? AND device_id=? AND revision=?",
                    (
                        revision,
                        now,
                        row["owner_id"],
                        row["device_id"],
                        row["device_revision"],
                    ),
                )
            return True
