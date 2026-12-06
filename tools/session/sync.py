"""Incrementally sync native JSONL conversations using the runner credential.

Run independently of task execution: python -m tools.session.sync --config ...
--source codex=/root/.codex/sessions --source claude_code=/root/.claude/projects.
"""
import argparse
import copy
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlencode

from agent_profiles import PROFILES
from tools.runner_config import load_config
from tools.runner_source import (MAX_RECORD_BYTES,
                                 atomic_private_json as _atomic_private_json)
from tools.session.capture.native_jsonl import tailer
from tools.session.runner_capture import RunnerCapture, replay_pending, session_prefix
from tools.transport import Transport

log = logging.getLogger(__name__)

#: Native JSONL lines above this size are skipped (logged), never synced.
MAX_LINE_BYTES = 16 << 20


def native_identity(family, path):
    path = Path(path).resolve()
    # Codex archive is a move from sessions/YYYY/MM/DD to archived_sessions.
    # Canonicalize only its exact dated native filename back to the old active
    # path, preserving every already-published identity and byte checkpoint.
    if family == 'codex' and path.parent.name == 'archived_sessions':
        dated = re.match(r'^rollout-(\d{4})-(\d{2})-(\d{2})T', path.name)
        if dated:
            path = path.parent.parent / 'sessions' / Path(*dated.groups()) / path.name
    return 'native_' + hashlib.sha256((family + '\0' + str(path)).encode()).hexdigest()[:32]


def default_sources():
    """Existing native conversation stores on this node, including history."""
    home = Path.home()
    gemini = Path(os.environ.get('GEMINI_HOME') or home / '.gemini').expanduser()
    overrides = {
        'codex': [Path(os.environ.get('CODEX_HOME') or home / '.codex') / name
                  for name in ('sessions', 'archived_sessions')],
        'claude_code': [Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude') / 'projects'],
        'pi': [Path(os.environ.get('PI_CODING_AGENT_DIR') or home / '.pi/agent') / 'sessions'],
        'zcode': [Path(os.environ.get('ZCODE_DATA_BASE_DIR') or home) / '.zcode/cli/rollout'],
        # Both installed native CLI namespaces have the same verified storage
        # schema. Never select one by OS/version or scan all of .gemini.
        'agy': [gemini / name / 'conversations' for name in ('antigravity-cli', 'antigravity')],
        'hermes': [Path(os.environ.get('HERMES_HOME') or home / '.hermes')],
    }
    result, seen = [], set()
    for family, profile in PROFILES.items():
        paths = overrides.get(family, [Path(profile.native_session_root).expanduser()]
                              if profile.native_session_root else [])
        for path in paths:
            path = path.expanduser()
            key = family, path.resolve()
            if path.is_dir() and key not in seen:
                result.append((family, path))
                seen.add(key)
    return result


def native_paths(family, root):
    # Agy stores one SQLite/protobuf database per conversation. Do not recurse
    # into its caches, browser profiles, credentials or vendored repositories.
    if family == 'hermes':
        from tools.session.hermes_archive import session_paths
        return session_paths(root)
    return root.glob('*.db') if family == 'agy' else root.rglob('*.jsonl')


class NativeArchiveSync:
    """Independent incremental archive worker; slow uploads never block control polling."""

    def __init__(self, cfg, *, interval=15, sources=default_sources, send=None):
        self.cfg = copy.copy(cfg)
        self.cfg.transport = copy.copy(cfg.transport) if cfg.transport is not None else None
        self.interval = interval
        self.sources = sources
        self.send = send or post
        self.stopping = threading.Event()
        self.thread = None
        self.completed = OrderedDict()
        self._archive_paths = None
        self._desktop_visits = {}
        self._desktop_visit = 0
        self._registered_agy = None
        if sources is default_sources:
            from tools.interactive.agy_sync import RegisteredAgySync
            self._registered_agy = RegisteredAgySync(self.cfg, send=send,
                stopping=self.stopping)

    def start(self):
        self.thread = threading.Thread(target=self._run, name='native-session-sync', daemon=True)
        self.thread.start()

    def close(self):
        self.stopping.set()
        if self.thread is not None:
            # An in-flight upload has its own finite transport timeout. No new
            # file is started after stop; the daemon cannot pin process exit.
            self.thread.join(timeout=1)

    def scan_once(self):
        # Account archives require their owner/origin scope on every source
        # read and POST.  Keep them out of the generic unscoped archive path.
        if self._registered_agy is not None:
            self._registered_agy.scan_once()
        desktop = None
        bindings = {}
        if self.cfg.managed_enabled:
            from tools.supervisor.desktop_control import DesktopControl
            desktop = DesktopControl(self.cfg)
            bindings = desktop.bindings()
        sources = list(self.sources())
        if self._registered_agy is not None:
            # Even a disabled/mismatched account registration must not fall
            # back to ambient discovery (for example inherited GEMINI_HOME).
            protected = (Path(self.cfg.supervisor_manifest_dir) / 'provider-accounts').resolve() \
                if self.cfg.supervisor_manifest_dir is not None else None
            sources = [(family, root) for family, root in sources
                       if family != 'agy' or protected is None
                       or not root.resolve().is_relative_to(protected)]
        # The desktop Host knows sessions even when no CLI rollout exists.
        # Bind and query those before scanning potentially large CLI archives.
        if desktop is not None:
            zroot = next((root for family, root in sources if family == 'zcode'),
                         Path(PROFILES['zcode'].native_session_root).expanduser())
            self._desktop_visits = {key: value for key, value in self._desktop_visits.items()
                                    if key in bindings}
            def priority(item):
                native_id, row = item
                previous = self._desktop_visits.get(native_id)
                fingerprint = (row.get('updatedAt'), row.get('status'))
                changed = 2 if previous and previous[0] != fingerprint else int(previous is None)
                return (changed, -previous[1] if previous else 0,
                        str(row.get('updatedAt') or ''))
            deadline = time.monotonic() + self.interval
            visited = False
            for native_id, row in sorted(bindings.items(), key=priority, reverse=True):
                if self.stopping.is_set():
                    return
                if visited and time.monotonic() >= deadline:
                    break
                path = zroot / ('model-io-' + native_id + '.jsonl')
                sid = session_prefix(self.cfg.machine) + native_identity('zcode', path)
                checkpoint = self.cfg.cache_dir / 'conversations' / (sid + '.desktop-cursor')
                if not path.exists() or checkpoint.exists():
                    visited = True
                    self._desktop_visit += 1
                    self._desktop_visits[native_id] = (
                        (row.get('updatedAt'), row.get('status')), self._desktop_visit)
                    try:
                        sync_desktop(self.cfg, desktop, row, path, self.send,
                                     budget_s=1, should_stop=self.stopping.is_set)
                    except Exception:
                        log.warning('Desktop session sync pending: session=%s', sid)
        # Keep traversal progress across bounded scan slices. A large or slow
        # history must not postpone the next desktop refresh until every file
        # on this machine has uploaded. One in-flight upload may finish first.
        if self._archive_paths is None:
            self._archive_paths = ((family, root, path)
                for family, root in sorted(sources,
                    key=lambda source: {'agy': 0, 'zcode': 1}.get(source[0], 2))
                for path in native_paths(family, root))
        deadline = time.monotonic() + self.interval
        visited = False
        while True:
            if visited and time.monotonic() >= deadline:
                return
            item = next(self._archive_paths, None)
            if item is None:
                self._archive_paths = None
                return
            family, root, path = item
            visited = True
            if self.stopping.is_set():
                return
            try:
                source = path.parent if family == 'hermes' else path
                if source.is_symlink() or not source.resolve().is_relative_to(root.resolve()):
                    continue
                stat = source.stat()
                native_id = path.stem.removeprefix('model-io-')
                bound = family == 'zcode' and native_id in bindings
                fingerprint = (stat.st_ino, stat.st_size, stat.st_mtime_ns, bound)
                if family in {'agy', 'hermes'}:
                    try:
                        info = Path(str(source) + '-wal').stat()
                        fingerprint += (info.st_size, info.st_mtime_ns)
                    except FileNotFoundError:
                        fingerprint += (None, None)
                from tools.session.native_metadata import metadata_store_path
                metadata_store = metadata_store_path(family, path)
                if metadata_store is not None:
                    # Titles may change in SQLite without touching model I/O.
                    for database in (metadata_store, Path(str(metadata_store) + '-wal')):
                        try:
                            info = database.stat()
                            fingerprint += (info.st_size, info.st_mtime_ns)
                        except FileNotFoundError:
                            fingerprint += (None, None)
                if self.completed.get((family, path)) == fingerprint:
                    continue
                if family in {'agy', 'hermes'}:
                    if family == 'agy':
                        from tools.session.agy_archive import sync_agy as sync_sqlite
                    else:
                        from tools.session.hermes_archive import sync_hermes as sync_sqlite
                    if sync_sqlite(self.cfg, path, self.send, should_stop=self.stopping.is_set):
                        self.completed[(family, path)] = fingerprint
                        self.completed.move_to_end((family, path))
                        if len(self.completed) > 4096:
                            self.completed.popitem(last=False)
                    continue
                from tools.session.interactive_binding import binding_for
                agf_binding = binding_for(self.cfg, family, path)
                identity = agf_binding['attempt_id'] if agf_binding else native_identity(family, path)
                if (self.cfg.cache_dir / 'conversations' / (session_prefix(self.cfg.machine) + identity + '.desktop-cursor')).exists():
                    continue  # one source owns this session's message stream
                group = desktop.register(session_prefix(self.cfg.machine)+identity,
                    native_id, identity) if bound else None
                sync_file(self.cfg, family, path, self.send, desktop_group=group)
                # Only skip future scans when the complete file was read
                # and acknowledged. Large files continue next pass; pending
                # uploads and partial lines are never marked complete.
                checkpoint = self.cfg.cache_dir / 'conversations' / (session_prefix(self.cfg.machine) + identity + '.cursor')
                from tools.session.native_history_index import pending as history_index_pending
                record = checkpoint.with_suffix('.json')
                if json.loads(checkpoint.read_text())['offset'] == stat.st_size and not history_index_pending(record):
                    self.completed[(family, path)] = fingerprint
                    self.completed.move_to_end((family, path))
                    if len(self.completed) > 4096:
                        self.completed.popitem(last=False)
            except Exception:
                log.warning('Native session sync failed: family=%s code=sync_failed', family)

    def _run(self):
        try:
            while not self.stopping.is_set():
                try:
                    self.scan_once()
                except Exception:
                    log.warning('Native session discovery failed: code=source_unavailable')
                self.stopping.wait(self.interval)
        finally:
            if self._registered_agy is not None:
                self._registered_agy.close()


def post(cfg, path, body, *, budget_s=None):
    if cfg.transport is None:
        cfg.transport = Transport()
    return cfg.transport.post_json(cfg.hub + path, body, {
        'Content-Type': 'application/json', 'User-Agent': 'agent-fleet-session-sync/1',
        'X-Runner-Credential': cfg.machine + ':' + cfg.credential},
        timeout=60 if path in {'/api/session-events', '/api/runner-session-events'} else 15,
        **({'deadline': time.monotonic() + budget_s} if budget_s is not None else {}))


def _write_desktop_checkpoint(path, state):
    _atomic_private_json(path, state)


def _read_desktop_checkpoint(path):
    try:
        with path.open('rb') as stream:
            raw = stream.read(MAX_RECORD_BYTES + 1)
    except FileNotFoundError:
        state = {'cursor': None, 'seen': []}
        _write_desktop_checkpoint(path, state)
        return state
    try:
        if len(raw) > MAX_RECORD_BYTES:
            raise ValueError
        state = json.loads(raw.decode('utf-8'))
        if (not isinstance(state, dict) or not {'cursor', 'seen'} <= state.keys()
                or (state['cursor'] is not None and not isinstance(state['cursor'], str))
                or not isinstance(state['seen'], list)
                or any(not isinstance(mid, str) or not mid for mid in state['seen'])
                or type(state.get('native_cursor', 0)) is not int
                or not 0 <= state.get('native_cursor', 0) <= (1 << 63) - 1):
            raise ValueError
    except (ValueError, UnicodeError, RecursionError):
        # Old clients could truncate this file. Retain it rather than rewind:
        # pre-stable-ID history cannot safely deduplicate a complete replay.
        log.warning('Desktop session sync deferred: code=desktop_checkpoint_invalid')
        raise ValueError('desktop_checkpoint_invalid') from None
    return state


def sync_desktop(cfg, desktop, row, native_path, send=post, *, budget_s=1, should_stop=lambda: False):
    """Bounded official message pagination for sessions without a CLI rollout.

    Keep the last page cursor and its message IDs so new messages are picked up
    on subsequent scans without replaying prior pages. The original native ID
    determines the Fleet identity whether or not a rollout is later created.
    """
    native_id = row['session']['sessionId']
    identity = native_identity('zcode', native_path)
    sid = session_prefix(cfg.machine) + identity
    group = desktop.register(sid, native_id, identity)
    capture = RunnerCapture(cfg, {'attempt_id':identity,'agent_type':'zcode','task_id':''},
                            send, process_group_id=group)
    checkpoint = capture.root / (sid + '.desktop-cursor')
    deadline = time.monotonic() + budget_s
    complete = False
    progressed = False
    try:
        state = _read_desktop_checkpoint(checkpoint)
        metadata = {'desktop_bridge': True}
        native_session = row.get('session') if isinstance(row, dict) else None
        if isinstance(native_session, dict):
            for source, target, maximum in (
                    ('title', 'title', 160), ('model', 'model', 160),
                    ('provider', 'provider', 96)):
                value = native_session.get(source)
                if isinstance(value, str) and value.strip():
                    metadata[target] = value.strip()[:maximum]
        metadata_key = {key: value for key, value in metadata.items()
                        if key != 'desktop_bridge'}
        if (state.get('metadata') != metadata_key
                or state.get('desktop_bridge') is not True):
            if not capture.bridge.ingest_one(
                    {'kind':'session_metadata','payload':metadata}, strict=True):
                raise RuntimeError('event_not_persisted')
            state['metadata'] = metadata_key
            state['desktop_bridge'] = True
            _write_desktop_checkpoint(checkpoint, state)
        cursors = {state['cursor']}
        while row.get('status') == 'idle' and not should_stop():
            query = {'session_id':native_id}
            if state['cursor']:
                query['cursor'] = state['cursor']
            page = desktop.client.request('/messages?' + urlencode(query))
            yielded = False
            for message in page.get('messages', []):
                mid, role, text = message.get('id'), message.get('role'), message.get('text')
                if not mid or mid in state['seen']:
                    continue
                if should_stop() or (progressed and time.monotonic() >= deadline):
                    yielded = True
                    break
                # ZCode can expose an empty assistant placeholder while its
                # session list still says idle. Only acknowledge actual text;
                # the same message ID must remain readable once populated.
                if role not in {'user', 'assistant'} or not isinstance(text, str) or not text:
                    continue
                event = {'kind':role+'_message', 'payload':{'text':text,'is_complete':True}}
                # A spool frame can survive a failed source-checkpoint write.
                # Bind retries to the vendor message identity, never text alone.
                body = json.dumps([native_id, mid, event], ensure_ascii=False,
                                  sort_keys=True, separators=(',', ':'))
                event['event_id'] = 'evt_' + hashlib.sha256(body.encode('utf-8')).hexdigest()[:40]
                if not capture.bridge.ingest_one(event, strict=True):
                    raise RuntimeError('event_not_persisted')
                state['seen'].append(mid)
                _write_desktop_checkpoint(checkpoint, state)
                progressed = True
            if yielded:
                break  # Keep this page and its accepted prefix across scan slices.
            cursor = page.get('nextCursor')
            if cursor and cursor not in cursors:
                state.update(cursor=cursor, seen=[])
                _write_desktop_checkpoint(checkpoint, state)
                cursors.add(cursor)
            else:
                complete = True
                break
            if time.monotonic() >= deadline:
                break
        if row.get('status') == 'idle' and not should_stop():
            _sync_zcode_native_tool_events(capture, state, checkpoint, native_id)
        capture.flush()
        return complete
    finally:
        capture.bridge.close()


def _sync_zcode_native_tool_events(capture, state, checkpoint, native_id):
    """Capture bounded tool evidence from one exact idle ZCode desktop session."""
    from tools.session.native_storage import database_path, read_events

    cursor = state.get('native_cursor', 0)
    if type(cursor) is not int or cursor < 0:
        raise ValueError('native_cursor_invalid')
    try:
        events, next_cursor = read_events(
            'zcode', database_path('zcode', os.environ), native_id, cursor, limit=256)
    except (OSError, ValueError, TypeError, sqlite3.Error):
        log.warning('Native desktop tool capture deferred: family=zcode code=source_unavailable')
        return
    for event in events:
        if event.get('kind') not in {'tool_call', 'tool_result'}:
            continue
        # strict raises on failed persistence. False alone means this native
        # shape produced no normalized event; replaying it cannot repair it.
        if not capture.bridge.ingest_one(event, strict=True):
            log.debug('Native desktop tool record skipped: family=zcode kind=%s', event.get('kind'))
    if next_cursor != cursor:
        state['native_cursor'] = next_cursor
        _write_desktop_checkpoint(checkpoint, state)


def sync_file(cfg, family, path, send=post, *, desktop_group=None):
    if family == 'agy':
        from tools.session.agy_archive import sync_agy
        return sync_agy(cfg, path, send)
    if family == 'hermes':
        from tools.session.hermes_archive import sync_hermes
        return sync_hermes(cfg, path, send)
    path = Path(path).resolve()
    from tools.session.interactive_binding import binding_for, sync_bound_capture
    binding = binding_for(cfg, family, path)
    if binding is not None:
        capture = RunnerCapture(cfg, binding, send, replay=True, preserve_source=False)
        try:
            count = sync_bound_capture(capture)
            capture.flush()
            if not capture.fully_acked():
                raise RuntimeError('conversation_upload_pending')
            return count
        finally:
            capture.bridge.close()
    identity = native_identity(family, path)
    capture = RunnerCapture(cfg, {'attempt_id': identity, 'agent_type': family, 'task_id': ''},
                            send, process_group_id=desktop_group)
    checkpoint = capture.root / (capture.session_id + '.cursor')
    reader = tailer(str(path), checkpoint_path=str(checkpoint), max_line_bytes=MAX_LINE_BYTES)
    try:
        from tools.session.native_history import register_source, references
        try:
            history_source = register_source(capture, family, path)
        except (OSError, ValueError):
            history_source = None
            log.warning('Native history registration deferred: code=source_unavailable')
        if family == 'zcode':
            capture.bridge.ingest_one({'kind':'session_metadata', 'payload':{'desktop_bridge':bool(desktop_group)}})
        start = reader.offset
        entries = reader.read_entries()
        if reader.last_error == 'nlj_oversized_line':
            # The tailer already consumed the oversized line's bytes and kept
            # the rows around it: checkpoint past it instead of raising
            # forever on the same offset (a permanent sync stall).
            log.warning('Native conversation line over %d bytes skipped: family=%s file=%s',
                        MAX_LINE_BYTES, family, path.name)
        elif reader.last_error:
            raise RuntimeError(reader.last_error)
        end = reader.offset
        # 逐行推进 checkpoint：配额/写入失败在中途抛出时，已入 spool 的前缀
        # 已落盘为 checkpoint，下次从失败行续传，不会以新 sequence 重复上送。
        reader.offset = start
        for (row, row_end), (row_start, row_length) in zip(entries, reader.entry_ranges):
            capture.bridge.native_history_refs = (references(row, family, history_source, row_start, row_length)
                                                  if history_source else {})
            try:
                capture.line(json.dumps(row, ensure_ascii=False), strict=True)
            finally:
                capture.bridge.native_history_refs = {}
            reader.offset = row_end
            reader.checkpoint_to(str(checkpoint))
        # 尾部被跳过的空行/坏行也一并确认
        reader.offset = end
        reader.checkpoint_to(str(checkpoint))
        # The current native store/tail must project after any older rows
        # imported in this pass; an old title/model cannot overwrite it.
        capture.refresh_metadata(native_path=path, family=family, force=bool(entries), strict=True)
        capture.flush()
        status = capture.bridge.spool.status()
        if (capture.bridge.uploader.last_error
                or status['ack_sequence'] < status['next_sequence'] - 1):
            raise RuntimeError("conversation_upload_pending")
        try:
            from tools.session.native_history_index import backfill
            backfill(capture, family, path, history_source, send)
        except (OSError, ValueError, sqlite3.Error):
            # Optional legacy indexing never prevents current-turn uploads or
            # advances their source/ack checkpoints.
            log.warning('Native history indexing deferred: code=index_unavailable')
        return len(entries)
    finally:
        capture.bridge.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='同步 VPS 原生 JSONL 会话到 Hub')
    parser.add_argument('--config', required=True)
    parser.add_argument('--source', action='append', required=True, metavar='FAMILY=DIRECTORY')
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--interval', type=float, default=3)
    args = parser.parse_args(argv)
    if args.interval <= 0:
        parser.error('--interval 必须大于 0')
    sources = []
    for source in args.source:
        family, sep, directory = source.partition('=')
        if not sep or not family or not Path(directory).expanduser().is_dir():
            parser.error('--source 必须指向存在的 FAMILY=DIRECTORY')
        sources.append((family, Path(directory).expanduser()))
    cfg = load_config(args.config)
    logging.basicConfig(level=logging.INFO)
    try:
        while True:
            replay_pending(cfg, post)
            failed = False
            for family, root in sources:
                for path in sorted(native_paths(family, root)):
                    try:
                        sync_file(cfg, family, path)
                    except Exception:
                        failed = True
                        log.exception('Native conversation sync failed: family=%s file=%s', family, path.name)
            if args.once:
                return 1 if failed else 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
