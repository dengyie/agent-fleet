"""Optional notification ledger in the existing platform/inbox database."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime

from hub.domain.notifications import (
    NotificationError,
    _REASONS,
    source_event_id,
    source_scope_id,
    validate_device_id,
    validate_notification_id,
)
from hub.domain.workbench_inbox import InboxError, validate_actor, validate_item_id
from hub.infrastructure.notification_codec import (
    decode_preferences,
    decode_receipt,
    parse_json,
)
from hub.infrastructure.workbench_inbox_repository import (
    WorkbenchInboxRepository,
    inspect_inbox_schema,
)


def _integer(name, low=0, high=2**53 - 1):
    return f"CHECK(typeof({name})='integer' AND {name} BETWEEN {low} AND {high})"


def _time(name):
    return f"CHECK(typeof({name}) IN ('integer','real') AND {name}>=0 AND {name}<=253402300799)"


def _digest(name):
    return f"CHECK(typeof({name})='text' AND length({name})=64 AND {name} NOT GLOB '*[^0-9a-f]*')"


DDL = {
    "notification_schema_meta": """CREATE TABLE notification_schema_meta (
        singleton INTEGER NOT NULL PRIMARY KEY CHECK(singleton=1),
        schema_version INTEGER NOT NULL CHECK(schema_version>=1),
        minimum_reader_version INTEGER NOT NULL CHECK(minimum_reader_version>=1))""",
    "notification_devices": f"""CREATE TABLE notification_devices (
        owner_id TEXT NOT NULL, device_id TEXT NOT NULL,
        revision INTEGER NOT NULL {_integer("revision", 1)},
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
        first_cursor INTEGER NOT NULL {_integer("first_cursor", 0, 2**63 - 1)},
        processed_cursor INTEGER NOT NULL {_integer("processed_cursor", 0, 2**63 - 1)},
        subscription_digest TEXT NOT NULL {_digest("subscription_digest")},
        endpoint_digest TEXT NOT NULL {_digest("endpoint_digest")},
        subscription_cipher BLOB CHECK(subscription_cipher IS NULL OR
            (typeof(subscription_cipher)='blob' AND length(subscription_cipher) BETWEEN 28 AND 8192)),
        created_s REAL NOT NULL {_time("created_s")}, updated_s REAL NOT NULL {_time("updated_s")},
        PRIMARY KEY(owner_id,device_id), UNIQUE(device_id),
        CHECK(processed_cursor>=first_cursor), CHECK(enabled=0 OR subscription_cipher IS NOT NULL))""",
    "notification_preferences": f"""CREATE TABLE notification_preferences (
        owner_id TEXT NOT NULL PRIMARY KEY,
        revision INTEGER NOT NULL {_integer("revision", 1)},
        snapshot TEXT NOT NULL CHECK(length(snapshot) BETWEEN 2 AND 32768 AND json_valid(snapshot)),
        updated_s REAL NOT NULL {_time("updated_s")})""",
    "notification_operation_receipts": f"""CREATE TABLE notification_operation_receipts (
        owner_id TEXT NOT NULL, token_digest TEXT NOT NULL {_digest("token_digest")},
        binding_digest TEXT NOT NULL {_digest("binding_digest")},
        kind TEXT NOT NULL CHECK(kind IN ('bind','revoke','preferences')),
        result TEXT NOT NULL CHECK(length(result) BETWEEN 2 AND 8192 AND json_valid(result)),
        created_s REAL NOT NULL {_time("created_s")}, PRIMARY KEY(owner_id,token_digest))""",
    "notification_projection_state": """CREATE TABLE notification_projection_state (
        owner_id TEXT NOT NULL PRIMARY KEY, last_device_id TEXT)""",
    "notification_outbox": f"""CREATE TABLE notification_outbox (
        notification_id TEXT NOT NULL PRIMARY KEY, owner_id TEXT NOT NULL, device_id TEXT NOT NULL,
        device_revision INTEGER NOT NULL {_integer("device_revision", 1)},
        item_id TEXT NOT NULL REFERENCES workbench_inbox_items(item_id),
        source_event_id TEXT NOT NULL {_digest("source_event_id")},
        source_scope_id TEXT NOT NULL {_digest("source_scope_id")},
        notice_class TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('pending','leased','accepted','suppressed','exhausted')),
        attempt INTEGER NOT NULL {_integer("attempt", 0, 8)},
        generation INTEGER NOT NULL {_integer("generation")},
        send_started INTEGER NOT NULL CHECK(send_started IN (0,1)),
        lease_token TEXT, lease_until_s REAL,
        next_attempt_s REAL NOT NULL {_time("next_attempt_s")},
        occurred_s REAL NOT NULL {_time("occurred_s")},
        expires_s REAL NOT NULL {_time("expires_s")},
        created_s REAL NOT NULL {_time("created_s")}, updated_s REAL NOT NULL {_time("updated_s")},
        reason_code TEXT NOT NULL CHECK(length(reason_code)<=128),
        FOREIGN KEY(owner_id,device_id) REFERENCES notification_devices(owner_id,device_id),
        UNIQUE(owner_id,device_id,source_event_id,notice_class),
        CHECK(expires_s>occurred_s AND expires_s<=occurred_s+86400),
        CHECK(send_started=0 OR state='leased'),
        CHECK((state='leased' AND lease_token IS NOT NULL AND lease_until_s IS NOT NULL)
            OR (state<>'leased' AND lease_token IS NULL AND lease_until_s IS NULL)))""",
}
INDEXES = {
    "idx_notification_active_endpoint": """CREATE UNIQUE INDEX idx_notification_active_endpoint
        ON notification_devices(endpoint_digest) WHERE enabled=1""",
    "idx_notification_due": """CREATE INDEX idx_notification_due
        ON notification_outbox(state,next_attempt_s,notification_id)""",
    "idx_notification_owner": """CREATE INDEX idx_notification_owner
        ON notification_outbox(owner_id,device_id,created_s,notification_id)""",
}


def _sql(value):
    parts = re.split(r"('(?:[^']|'')*')", value or "")
    return "".join(
        part if index % 2 else re.sub(r"\s+", "", part).lower()
        for index, part in enumerate(parts)
    ).rstrip(";")


def inspect_schema(connection):
    rows = connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE "
        "instr(lower(name),'notification_')>0 OR instr(lower(tbl_name),'notification_')>0"
    ).fetchall()
    if not rows:
        return False
    WorkbenchInboxRepository._base_schema(connection)
    inspect_inbox_schema(connection)
    explicit = [row for row in rows if not row[1].startswith("sqlite_autoindex_")]
    expected = {**DDL, **INDEXES}
    if {row[1] for row in explicit} != set(expected):
        raise sqlite3.DatabaseError("unsupported notification schema")
    for kind, name, _table, sql in explicit:
        if kind != ("table" if name in DDL else "index") or _sql(sql) != _sql(
            expected[name]
        ):
            raise sqlite3.DatabaseError("unsupported notification declaration")
    versions = connection.execute(
        "SELECT singleton,schema_version,minimum_reader_version "
        "FROM notification_schema_meta LIMIT 2"
    ).fetchall()
    if len(versions) != 1 or tuple(versions[0]) != (1, 1, 1):
        raise sqlite3.DatabaseError("unsupported notification version")
    for name in DDL:
        if any(
            row[5] and row[3] != 1
            for row in connection.execute(f"PRAGMA table_info({name})")
        ):
            raise sqlite3.DatabaseError("nullable notification identity")
    return True


def _rows(connection, table):
    last = 0
    while True:
        rows = connection.execute(
            f"SELECT rowid,* FROM {table} WHERE rowid>? ORDER BY rowid LIMIT 128",
            (last,),
        ).fetchall()
        if not rows:
            return
        for row in rows:
            yield row
        last = rows[-1][0]


def validate_snapshot(connection):
    """Offline bounded scan; no keys, decryption, network or source mutations."""
    if not inspect_schema(connection):
        return False
    prior_factory = connection.row_factory
    try:
        connection.row_factory = sqlite3.Row
        for name in DDL:
            if connection.execute(f"PRAGMA foreign_key_check({name})").fetchone():
                raise ValueError()
        for row in _rows(connection, "notification_devices"):
            validate_actor(row["owner_id"])
            validate_device_id(row["device_id"])
            if row["updated_s"] < row["created_s"] or (
                not row["enabled"] and row["subscription_cipher"] is not None
            ):
                raise ValueError()
        for row in _rows(connection, "notification_preferences"):
            validate_actor(row["owner_id"])
            decode_preferences(row["owner_id"], parse_json(row["snapshot"]))
        for row in _rows(connection, "notification_operation_receipts"):
            validate_actor(row["owner_id"])
            decode_receipt(row["owner_id"], row["kind"], row["result"])
        for row in _rows(connection, "notification_projection_state"):
            validate_actor(row["owner_id"])
            if row["last_device_id"] is not None:
                validate_device_id(row["last_device_id"])
        for row in _rows(connection, "notification_outbox"):
            validate_notification_id(row["notification_id"])
            validate_actor(row["owner_id"])
            validate_device_id(row["device_id"])
            validate_item_id(row["item_id"])
            item = connection.execute(
                "SELECT * FROM workbench_inbox_items WHERE item_id=?", (row["item_id"],)
            ).fetchone()
            if (
                item is None
                or item["owner_id"] != row["owner_id"]
                or row["notice_class"] != item["notice_class"]
                or row["source_event_id"]
                != source_event_id(
                    item["owner_id"],
                    item["source_kind"],
                    item["source_id"],
                    item["occurrence_revision"],
                    item["notice_class"],
                )
                or row["source_scope_id"]
                != source_scope_id(
                    item["owner_id"], item["source_kind"], item["source_id"]
                )
                or row["occurred_s"]
                != datetime.fromisoformat(
                    item["occurred_at"][:-1] + "+00:00"
                ).timestamp()
                or row["updated_s"] < row["created_s"]
                or row["reason_code"]
                not in _REASONS
                | {
                    "",
                    "notification_retry_exhausted",
                    "notification_device_gone",
                    "notification_transport_failed",
                }
            ):
                raise ValueError()
            if row["state"] == "leased":
                if (
                    type(row["lease_token"]) is not str
                    or re.fullmatch(r"[a-f0-9]{32}", row["lease_token"]) is None
                    or type(row["lease_until_s"]) not in (int, float)
                    or not 0 <= row["lease_until_s"] <= 253402300799
                ):
                    raise ValueError()
        return True
    except (ValueError, TypeError, KeyError, InboxError, NotificationError):
        raise sqlite3.DatabaseError("invalid notification snapshot") from None
    finally:
        connection.row_factory = prior_factory


def install(connection):
    if not connection.in_transaction:
        raise sqlite3.DatabaseError("notification transaction required")
    if inspect_schema(connection):
        return False
    for sql in (*DDL.values(), *INDEXES.values()):
        connection.execute(sql)
    connection.execute("INSERT INTO notification_schema_meta VALUES(1,1,1)")
    inspect_schema(connection)
    for name in DDL:
        if connection.execute(f"PRAGMA foreign_key_check({name})").fetchone():
            raise sqlite3.DatabaseError("invalid notification reference")
    return True
