"""Encrypted, verified cold pages for Hub transcripts.

The archive index is deliberately small and separate from the transcript DB.
The Hub ingestion cursor remains the sole public identity; cold reads are
merged into the ordinary bounded transcript query.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import stat
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from fleet_core.sqlite import connect as sqlite_connect

_MAGIC = b"AFTR1"
_PAGE_EVENTS = 64
_MAX_PLAIN = 8 * 1024 * 1024
_MAX_CIPHER = _MAX_PLAIN + 1024 * 1024
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")


class ArchiveError(RuntimeError):
    """Stable, content-free archive error."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class ObjectStore(Protocol):
    def put(self, path: str, data: bytes) -> None: ...
    def get(self, path: str) -> bytes: ...


class MangoDriveStore:
    """MangoDrive OpenList API transport; credentials never enter errors."""

    def __init__(self, base_url: str, username: str, password: str,
                 base_path: str, *, timeout: float = 30.0):
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in {"https", "http"} or not parsed.netloc or parsed.query or parsed.fragment:
            raise ArchiveError("archive_config_invalid")
        if not username or not password or not base_path.startswith("/") or ".." in base_path.split("/"):
            raise ArchiveError("archive_config_invalid")
        self.base_url = base_url.rstrip("/")
        self._base = parsed
        self._raw_hosts = {parsed.hostname.lower()} if parsed.hostname else set()
        self.username = username
        self.password = password
        self.base_path = base_path.rstrip("/")
        self.timeout = max(1.0, min(float(timeout), 60.0))
        self._token: str | None = None
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _request(self, method: str, path: str, *, body: bytes | None = None,
                 headers: dict | None = None, json_body: dict | None = None) -> bytes:
        request_headers = {"User-Agent": "Mozilla/5.0 (MangoDrive-consumer)",
                           "Accept": "application/json"}
        if headers:
            request_headers.update(headers)
        data = body
        if json_body is not None:
            data = json.dumps(json_body, separators=(",", ":")).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        try:
            request = urllib.request.Request(self.base_url + path, data=data,
                                             headers=request_headers, method=method)
            with self._opener.open(request, timeout=self.timeout) as response:
                result = response.read(_MAX_CIPHER + 1)
                if len(result) > _MAX_CIPHER:
                    raise ArchiveError("archive_response_too_large")
                return result
        except ArchiveError:
            raise
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            raise ArchiveError("archive_transport_failed") from exc

    def _login(self) -> str:
        raw = self._request("POST", "/api/auth/login", json_body={
            "username": self.username, "password": self.password})
        try:
            value = json.loads(raw)
            token = value.get("data", {}).get("token") if value.get("code") == 200 else None
        except (ValueError, TypeError, AttributeError):
            token = None
        if not isinstance(token, str) or not token or len(token) > 4096:
            raise ArchiveError("archive_auth_failed")
        return token

    def _auth(self) -> str:
        if self._token is None:
            self._token = self._login()
        return self._token

    def _put_once(self, path: str, data: bytes) -> None:
        encoded = urllib.parse.quote(path, safe="")
        raw = self._request("PUT", "/api/fs/put", body=data, headers={
            "Authorization": self._auth(), "File-Path": encoded,
            "As-Task": "false", "Content-Type": "application/octet-stream"})
        self._check_api_result(raw, allow_auth_expired=True)

    @staticmethod
    def _check_api_result(raw: bytes, *, allow_auth_expired: bool = False) -> dict:
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            raise ArchiveError("archive_api_failed") from None
        if not isinstance(value, dict):
            raise ArchiveError("archive_api_failed")
        if allow_auth_expired and value.get("code") == 401:
            raise _ExpiredMangoToken()
        if value.get("code") != 200:
            raise ArchiveError("archive_api_failed")
        return value

    def put(self, path: str, data: bytes) -> None:
        if len(data) > _MAX_CIPHER:
            raise ArchiveError("archive_object_too_large")
        for attempt in range(2):
            try:
                self._put_once(f"{self.base_path}/{path}", data)
                return
            except _ExpiredMangoToken:
                if attempt:
                    raise
                # Only the documented JSON auth-expired result is retryable.
                self._token = None

    def get(self, path: str) -> bytes:
        full_path = f"{self.base_path}/{path}"
        for attempt in range(2):
            raw = self._request("POST", "/api/fs/get", headers={
                "Authorization": self._auth()}, json_body={"path": full_path})
            try:
                value = json.loads(raw)
                code = value.get("code")
                url = value.get("data", {}).get("raw_url")
            except (ValueError, TypeError, AttributeError):
                raise ArchiveError("archive_api_failed") from None
            if code == 401 and attempt == 0:
                self._token = None
                continue
            if code != 200 or not isinstance(url, str):
                raise ArchiveError("archive_api_failed")
            parsed = urllib.parse.urlsplit(url)
            if (parsed.scheme not in {"https", "http"} or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None
                    or parsed.hostname.lower() not in self._raw_hosts
                    or (parsed.scheme != self._base.scheme
                        and not (self._base.scheme == "https" and parsed.scheme == "https"))):
                raise ArchiveError("archive_api_failed")
            # Do not forward MangoDrive authorization to its signed object URL.
            try:
                request = urllib.request.Request(url, headers={
                    "User-Agent": "Mozilla/5.0 (MangoDrive-consumer)"})
                with self._opener.open(request, timeout=self.timeout) as response:
                    data = response.read(_MAX_CIPHER + 1)
            except (OSError, urllib.error.URLError, TimeoutError) as exc:
                raise ArchiveError("archive_transport_failed") from exc
            if len(data) > _MAX_CIPHER:
                raise ArchiveError("archive_response_too_large")
            return data
        raise ArchiveError("archive_auth_failed")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Do not let API or object endpoints redirect credentials or SSRF reads."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _ExpiredMangoToken(ArchiveError):
    def __init__(self):
        super().__init__("archive_auth_expired")


class TranscriptArchiveIndex:
    """Versioned receipt index; corrupt/unknown versions are never rewritten."""

    VERSION = 1

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _connect(self):
        return sqlite_connect(self.path, timeout=10)

    def init(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        try:
            if stat.S_IMODE(self.path.stat().st_mode) & 0o077:
                raise ArchiveError("archive_index_permissions")
        except OSError:
            raise ArchiveError("archive_index_permissions") from None
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if tables and "archive_meta" not in tables:
                raise ArchiveError("archive_index_corrupt")
            if "archive_meta" in tables:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(archive_meta)")}
                if cols != {"key", "value"}:
                    raise ArchiveError("archive_index_corrupt")
                row = conn.execute("SELECT value FROM archive_meta WHERE key='schema_version'").fetchone()
                if row is None or row[0] != str(self.VERSION):
                    raise ArchiveError("archive_index_version")
            conn.execute("CREATE TABLE IF NOT EXISTS archive_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS archive_pages("
                         "session_id TEXT NOT NULL,start_cursor INTEGER NOT NULL,end_cursor INTEGER NOT NULL,"
                         "event_count INTEGER NOT NULL,object_path TEXT NOT NULL UNIQUE,sha256 TEXT NOT NULL,"
                         "key_id TEXT NOT NULL,PRIMARY KEY(session_id,start_cursor,end_cursor))")
            meta_cols = conn.execute("PRAGMA table_info(archive_meta)").fetchall()
            page_cols = conn.execute("PRAGMA table_info(archive_pages)").fetchall()
            if ([r[1] for r in meta_cols] != ["key", "value"]
                    or [r[2].upper() for r in meta_cols] != ["TEXT", "TEXT"]
                    or [r[5] for r in meta_cols] != [1, 0]
                    or [r[1] for r in page_cols] != ["session_id", "start_cursor", "end_cursor",
                                                       "event_count", "object_path", "sha256", "key_id"]
                    or [r[2].upper() for r in page_cols] != ["TEXT", "INTEGER", "INTEGER", "INTEGER",
                                                              "TEXT", "TEXT", "TEXT"]
                    or [r[3] for r in page_cols] != [1] * 7
                    or [r[5] for r in page_cols] != [1, 2, 3, 0, 0, 0, 0]):
                raise ArchiveError("archive_index_corrupt")
            unique_paths = [r for r in conn.execute("PRAGMA index_list(archive_pages)")
                            if r[2] and [c[2] for c in conn.execute(
                                f"PRAGMA index_info('{r[1]}')")] == ["object_path"]]
            if not unique_paths:
                raise ArchiveError("archive_index_corrupt")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archive_page_range ON archive_pages(session_id,start_cursor,end_cursor)")
            conn.execute("INSERT OR IGNORE INTO archive_meta(key,value) VALUES('schema_version',?)",
                         (str(self.VERSION),))
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    def add_page(self, page: dict) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM archive_pages WHERE session_id=? AND NOT "
                            "(end_cursor<? OR start_cursor>?) LIMIT 1",
                            (page["session_id"], page["start_cursor"], page["end_cursor"])).fetchone():
                raise ArchiveError("archive_index_conflict")
            conn.execute("INSERT OR IGNORE INTO archive_pages VALUES(?,?,?,?,?,?,?)", (
                page["session_id"], page["start_cursor"], page["end_cursor"],
                page["event_count"], page["object_path"], page["sha256"], page["key_id"]))
            saved = conn.execute("SELECT sha256 FROM archive_pages WHERE session_id=? AND start_cursor=? AND end_cursor=?",
                                 (page["session_id"], page["start_cursor"], page["end_cursor"])).fetchone()
            if saved is None or saved[0] != page["sha256"]:
                raise ArchiveError("archive_index_conflict")
            conn.commit()
        except ArchiveError:
            if conn.in_transaction:
                conn.rollback()
            raise
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.rollback()
            raise ArchiveError("archive_index_unavailable") from exc
        finally:
            conn.close()

    def pages(self, session_id: str, *, after_cursor: int = 0,
              before_cursor: int | None = None, tail: bool = False,
              count: int = 20) -> list[dict]:
        conn = self._connect()
        try:
            if tail:
                rows = conn.execute("SELECT * FROM archive_pages WHERE session_id=? ORDER BY end_cursor DESC LIMIT ?",
                                    (session_id, count)).fetchall()
            elif before_cursor is not None:
                rows = conn.execute("SELECT * FROM archive_pages WHERE session_id=? AND start_cursor<? ORDER BY start_cursor DESC LIMIT ?",
                                    (session_id, before_cursor, count)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM archive_pages WHERE session_id=? AND end_cursor>? ORDER BY start_cursor LIMIT ?",
                                    (session_id, after_cursor, count)).fetchall()
            return [dict(r) for r in (reversed(rows) if tail or before_cursor is not None else rows)]
        except sqlite3.Error as exc:
            raise ArchiveError("archive_index_unavailable") from exc
        finally:
            conn.close()

    def page_covering(self, session_id: str, cursor: int) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM archive_pages WHERE session_id=? "
                               "AND start_cursor<=? AND end_cursor>=? "
                               "ORDER BY start_cursor LIMIT 1",
                               (session_id, cursor, cursor)).fetchone()
            return dict(row) if row is not None else None
        except sqlite3.Error as exc:
            raise ArchiveError("archive_index_unavailable") from exc
        finally:
            conn.close()

    def page_exact(self, session_id: str, start: int, end: int) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM archive_pages WHERE session_id=? "
                               "AND start_cursor=? AND end_cursor=?",
                               (session_id, start, end)).fetchone()
            return dict(row) if row is not None else None
        except sqlite3.Error as exc:
            raise ArchiveError("archive_index_unavailable") from exc
        finally:
            conn.close()

    def pages_for_events(self, session_id: str, *, after_cursor: int = 0,
                         before_cursor: int | None = None, tail: bool = False,
                         event_limit: int = 1000) -> list[dict]:
        """Select only enough bounded object pages to cover the requested events."""
        if tail and before_cursor is not None:
            raise ArchiveError("archive_cursor_invalid")
        conn = self._connect()
        try:
            pages: list[dict] = []
            count = 0
            backward = tail or before_cursor is not None
            boundary = before_cursor if before_cursor is not None else None
            if not backward:
                boundary = after_cursor
            while count < event_limit and len(pages) <= event_limit:
                if backward:
                    if boundary is None:
                        row = conn.execute("SELECT * FROM archive_pages WHERE session_id=? "
                            "ORDER BY end_cursor DESC LIMIT 1", (session_id,)).fetchone()
                    else:
                        row = conn.execute("SELECT * FROM archive_pages WHERE session_id=? "
                            "AND start_cursor<? ORDER BY end_cursor DESC LIMIT 1", (session_id, boundary)).fetchone()
                else:
                    row = conn.execute("SELECT * FROM archive_pages WHERE session_id=? "
                        "AND end_cursor>? ORDER BY start_cursor LIMIT 1", (session_id, boundary)).fetchone()
                if row is None:
                    break
                page = dict(row)
                pages.append(page)
                # A cursor can fall inside the first object. Its full count
                # cannot represent the number of events past that boundary.
                partial = (len(pages) == 1 and boundary is not None
                           and page["start_cursor"] <= boundary <= page["end_cursor"])
                count += 1 if partial else int(page["event_count"])
                boundary = page["start_cursor"] if backward else page["end_cursor"]
            return list(reversed(pages)) if backward else pages
        except sqlite3.Error as exc:
            raise ArchiveError("archive_index_unavailable") from exc
        finally:
            conn.close()


class TranscriptArchive:
    """Bounded cursor-page archive writer and transparent read adapter."""

    def __init__(self, index: TranscriptArchiveIndex, store: ObjectStore,
                 key: bytes, key_id: str):
        if not isinstance(key, bytes) or len(key) != 32 or not _SAFE_ID.fullmatch(key_id or ""):
            raise ArchiveError("archive_key_invalid")
        self.index, self.store, self.key, self.key_id = index, store, key, key_id

    @staticmethod
    def _aad(session_id: str, start: int, end: int, key_id: str) -> bytes:
        return f"agent-fleet-transcript-v1\0{session_id}\0{start}\0{end}\0{key_id}".encode()

    def _seal(self, session_id: str, start: int, end: int, events: list[dict]) -> bytes:
        payload = json.dumps({"version": 1, "session_id": session_id,
                              "events": events}, ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8")
        compressed = gzip.compress(payload, mtime=0)
        if len(payload) > _MAX_PLAIN or len(compressed) > _MAX_PLAIN:
            raise ArchiveError("archive_page_too_large")
        nonce = os.urandom(12)
        header = json.dumps({"key_id": self.key_id, "session_id": session_id,
                             "start_cursor": start, "end_cursor": end},
                            separators=(",", ":")).encode("ascii")
        cipher = AESGCM(self.key).encrypt(nonce, compressed,
                                         self._aad(session_id, start, end, self.key_id))
        result = _MAGIC + len(header).to_bytes(2, "big") + header + nonce + cipher
        if len(result) > _MAX_CIPHER:
            raise ArchiveError("archive_page_too_large")
        return result

    def _open(self, data: bytes, page: dict) -> list[dict]:
        if (not isinstance(data, bytes) or len(data) > _MAX_CIPHER
                or len(data) < len(_MAGIC) + 2 + 12 + 16 or not data.startswith(_MAGIC)):
            raise ArchiveError("archive_object_invalid")
        try:
            size = int.from_bytes(data[5:7], "big")
            if size <= 0 or 7 + size + 12 + 16 > len(data) or size > 4096:
                raise ArchiveError("archive_object_corrupt")
            header = json.loads(data[7:7 + size])
            if (header != {"key_id": page["key_id"], "session_id": page["session_id"],
                          "start_cursor": page["start_cursor"], "end_cursor": page["end_cursor"]}
                    or page["key_id"] != self.key_id):
                raise ArchiveError("archive_key_mismatch")
            nonce = data[7 + size:19 + size]
            compressed = AESGCM(self.key).decrypt(
                nonce, data[19 + size:], self._aad(page["session_id"],
                                                    page["start_cursor"],
                                                    page["end_cursor"], page["key_id"]))
            decoder = gzip.GzipFile(fileobj=io.BytesIO(compressed))
            plain = decoder.read(_MAX_PLAIN + 1)
            if len(plain) > _MAX_PLAIN:
                raise ArchiveError("archive_page_too_large")
            value = json.loads(plain)
        except ArchiveError:
            raise
        except (InvalidTag, ValueError, TypeError, KeyError, IndexError, OSError, json.JSONDecodeError):
            raise ArchiveError("archive_object_corrupt") from None
        events = value.get("events") if isinstance(value, dict) else None
        if (value.get("version") != 1 or value.get("session_id") != page["session_id"]
                or not isinstance(events, list) or len(events) != page["event_count"]
                or (events and (events[0].get("cursor") != page["start_cursor"]
                                or events[-1].get("cursor") != page["end_cursor"]))):
            raise ArchiveError("archive_object_corrupt")
        previous = 0
        for item in events:
            if not isinstance(item, dict) or type(item.get("cursor")) is not int:
                raise ArchiveError("archive_object_corrupt")
            if item["cursor"] <= previous:
                raise ArchiveError("archive_object_corrupt")
            event = item.get("event")
            if not isinstance(event, dict) or event.get("session_id") != page["session_id"]:
                raise ArchiveError("archive_object_corrupt")
            previous = item["cursor"]
        return events

    def archive_session(self, repository, session_id: str, *, cutoff: float,
                        page_size: int = _PAGE_EVENTS) -> dict:
        if not _SAFE_ID.fullmatch(session_id or ""):
            raise ArchiveError("archive_session_invalid")
        page_size = max(1, min(int(page_size), _PAGE_EVENTS))
        summary = repository.archive_session_summary(session_id, cutoff=cutoff)
        if summary is None:
            raise ArchiveError("archive_session_ineligible")
        count, watermark = summary["event_count"], summary["max_cursor"]
        cursor = 0
        archived = 0
        while cursor < watermark:
            rows = repository.export_redacted_page(session_id, after_cursor=cursor, limit=page_size)
            if not rows:
                raise ArchiveError("archive_source_changed")
            first = rows[0]
            payload = first.get("event") if isinstance(first, dict) else None
            if isinstance(payload, dict) and "_archive_stub_v1" in payload:
                page = self.index.page_covering(session_id, first["cursor"])
                if page is None:
                    raise ArchiveError("archive_source_changed")
                encrypted = self.store.get(page["object_path"])
                if hashlib.sha256(encrypted).hexdigest() != page["sha256"]:
                    raise ArchiveError("archive_readback_mismatch")
                events = self._open(encrypted, page)
            else:
                start, end = rows[0]["cursor"], rows[-1]["cursor"]
                events = [{"cursor": row["cursor"], "event": row["event"]} for row in rows]
                page = self.index.page_exact(session_id, start, end)
                if page is None:
                    encrypted = self._seal(session_id, start, end, events)
                    digest = hashlib.sha256(encrypted).hexdigest()
                    # Random AEAD nonces make concurrent attempts distinct.
                    # A losing writer must never overwrite the indexed object.
                    obj_path = f"v1/{session_id}/{start}-{end}-{digest}.aftr"
                    self.store.put(obj_path, encrypted)
                    check = self.store.get(obj_path)
                    if hashlib.sha256(check).hexdigest() != digest:
                        raise ArchiveError("archive_readback_mismatch")
                    page = {"session_id": session_id, "start_cursor": start,
                            "end_cursor": end, "event_count": len(events),
                            "object_path": obj_path, "sha256": digest, "key_id": self.key_id}
                    self.index.add_page(page)
                else:
                    encrypted = self.store.get(page["object_path"])
                    if hashlib.sha256(encrypted).hexdigest() != page["sha256"]:
                        raise ArchiveError("archive_readback_mismatch")
                    if self._open(encrypted, page) != events:
                        raise ArchiveError("archive_source_changed")
            # Reduce live page payloads only after remote verification and
            # preserve the Hub cursor, row identity, and ACK/duplicate receipt.
            repository.compact_archived_page(page, events)
            cursor, archived = page["end_cursor"], archived + len(events)
        current = repository.archive_session_summary(session_id, cutoff=cutoff)
        if current != {"event_count": count, "max_cursor": watermark} or archived != count:
            raise ArchiveError("archive_source_changed")
        complete = getattr(repository, "mark_archive_complete", None)
        if not callable(complete):
            raise ArchiveError("archive_repository_unsupported")
        complete(session_id, count, watermark)
        return {"session_id": session_id, "event_count": count,
                "max_cursor": watermark, "verified_pages": (archived + page_size - 1) // page_size}

    def read_events(self, session_id: str, *, limit: int, after_cursor: int = 0,
                    before_cursor: int | None = None, tail: bool = False) -> list[dict]:
        if (type(limit) is not int or not 1 <= limit <= 1001
                or type(after_cursor) is not int or after_cursor < 0
                or (before_cursor is not None and
                    (type(before_cursor) is not int or before_cursor < 0))):
            raise ArchiveError("archive_cursor_invalid")
        refs = self.index.pages_for_events(session_id, after_cursor=after_cursor,
                                           before_cursor=before_cursor, tail=tail,
                                           event_limit=limit)
        output = []
        for ref in refs:
            blob = self.store.get(ref["object_path"])
            if hashlib.sha256(blob).hexdigest() != ref["sha256"]:
                raise ArchiveError("archive_readback_mismatch")
            output.extend(self._open(blob, ref))
        output.sort(key=lambda event: event["cursor"])
        if tail:
            output = output[-limit:]
        elif before_cursor is not None:
            output = [r for r in output if r["cursor"] < before_cursor][-limit:]
        else:
            output = [r for r in output if r["cursor"] > after_cursor][:limit]
        return output

    def read_events_by_cursors(self, session_id: str, cursors: list[int]) -> dict[int, dict]:
        if not isinstance(cursors, list) or len(cursors) > 1000 or any(type(c) is not int or c < 1 for c in cursors):
            raise ArchiveError("archive_cursor_invalid")
        wanted = set(cursors)
        if not wanted:
            return {}
        refs_by_path: dict[str, dict] = {}
        for cursor in wanted:
            ref = self.index.page_covering(session_id, cursor)
            if ref is not None:
                refs_by_path[ref["object_path"]] = ref
        found: dict[int, dict] = {}
        for ref in refs_by_path.values():
            blob = self.store.get(ref["object_path"])
            if hashlib.sha256(blob).hexdigest() != ref["sha256"]:
                raise ArchiveError("archive_readback_mismatch")
            for item in self._open(blob, ref):
                if item.get("cursor") in wanted:
                    event = item.get("event")
                    if isinstance(event, dict):
                        found[int(item["cursor"])] = event
        return found
