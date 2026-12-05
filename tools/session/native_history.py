"""Read exact registered native JSONL ranges; never run or resume an Agent."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

from fleet_core.session.native_history import (KINDS, MAX_REPLY_BYTES, MAX_SOURCE_BYTES,
    ERRORS, digest, payload_digest, read_payload)
from session_schema import is_valid_session_id
from tools.runner_source import MAX_RECORD_BYTES, atomic_private_json


class _ProjectionSink:
    def __init__(self):
        self.events = []

    def append(self, event):
        if event['kind'] in KINDS:
            self.events.append({'kind': event['kind'], 'payload': event.get('payload', {})})
        return SimpleNamespace(accepted=True, capture_blocked=False, gap_sequence=None)

    def close(self):
        pass


def project_record(raw, family):
    # The SAME bridge shaping, field limits and redaction as live capture.
    # Stateless-only matches are eligible; stateful deltas remain in the Hub.
    from tools.session.bridge import SessionBridge
    sink = _ProjectionSink()
    with SessionBridge({'agent': family, 'structured_stream': True}, {
            'session_id': 'history_projection', 'machine_id': 'history_node',
            'agent_family': family, 'spool': sink, 'preserve_source': True}) as bridge:
        bridge.ingest_one(raw, strict=True)
    return sink.events


def register_source(capture, family, path):
    if not (capture.cfg.supervisor_enabled and capture.cfg.supervisor_credential
            and capture.cfg.supervisor_public_key):
        return None
    path = Path(path)
    if family not in {'codex', 'claude_code', 'pi', 'zcode'} or path.is_symlink():
        return None
    resolved = path.resolve(strict=True)
    if not resolved.is_file() or resolved.suffix != '.jsonl':
        return None
    # The registration stays in the existing private recovery index. Only its
    # opaque digest leaves the node; clients never supply a filename.
    source = {'family': family, 'path': str(resolved)}
    source['source_id'] = digest([family, capture.session_id])
    data = json.loads(capture.record.read_text(encoding='utf-8'))
    if data.get('native_history') != source:
        data['native_history'] = source
        atomic_private_json(capture.record, data)
    return source


def references(raw, family, source, offset, length):
    base = {'version': 1, 'source_id': source['source_id'], 'offset': offset,
            'length': length, 'record_hash': digest(raw)}
    return {payload_digest(event['kind'], event['payload']): dict(base, projection=index,
            payload_hash=payload_digest(event['kind'], event['payload']))
            for index, event in enumerate(project_record(raw, family))}


class NativeHistoryReader:
    def __init__(self, cfg):
        self.cfg = cfg

    def _source(self, session_id):
        from tools.session.runner_capture import session_prefix
        if not is_valid_session_id(session_id) or not session_id.startswith(session_prefix(self.cfg.machine)):
            raise ValueError('native_history_unsupported')
        record = Path(self.cfg.cache_dir) / 'conversations' / (session_id + '.json')
        if record.is_symlink():
            raise ValueError('native_history_unavailable')
        try:
            with record.open('rb') as stream:
                raw = stream.read(MAX_RECORD_BYTES + 1)
            if len(raw) > MAX_RECORD_BYTES:
                raise ValueError
            source = json.loads(raw)['native_history']
            if (set(source) != {'family', 'path', 'source_id'}
                    or source['family'] not in {'codex', 'claude_code', 'pi', 'zcode'}
                    or digest([source['family'], session_id]) != source['source_id']):
                raise ValueError
            path = Path(source['path'])
            if path.is_symlink() or path.resolve() != path or path.suffix != '.jsonl':
                raise ValueError
            return source, path
        except FileNotFoundError:
            raise ValueError('native_source_missing') from None
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            raise ValueError('native_history_unsupported') from None

    def read(self, session_id, items):
        items = read_payload({'items': items})['items']
        try:
            source, path = self._source(session_id)
        except ValueError as exc:
            return [{'event_id': item['event_id'], 'error': str(exc)} for item in items]
        result, cache, consumed, reply_bytes = [], {}, 0, 0
        for item in items:
            ref = item['ref']
            error, projection = None, None
            key = (ref['offset'], ref['length'], ref['record_hash'])
            try:
                if ref['source_id'] != source['source_id']:
                    raise ValueError('native_source_changed')
                if key not in cache:
                    if consumed + ref['length'] > MAX_SOURCE_BYTES:
                        raise ValueError('native_history_budget')
                    # Resolve again immediately before opening; no symlink or
                    # changed parent may redirect the registered native file.
                    if path.is_symlink() or path.resolve() != path:
                        raise ValueError('native_source_changed')
                    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0))
                    with os.fdopen(fd, 'rb') as stream:
                        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                            raise ValueError('native_source_changed')
                        stream.seek(ref['offset'])
                        raw = stream.read(ref['length'])
                    consumed += len(raw)
                    if len(raw) != ref['length'] or not raw.endswith(b'\n'):
                        raise ValueError('native_source_changed')
                    value = json.loads(raw)
                    if digest(value) != ref['record_hash']:
                        raise ValueError('native_source_changed')
                    cache[key] = project_record(value, source['family'])
                candidates = cache[key]
                if ref['projection'] >= len(candidates):
                    raise ValueError('native_source_changed')
                projection = candidates[ref['projection']]
                if payload_digest(projection['kind'], projection['payload']) != ref['payload_hash']:
                    raise ValueError('native_source_changed')
                size = len(json.dumps(projection, ensure_ascii=True).encode())
                if reply_bytes + size > MAX_REPLY_BYTES - 8192:
                    raise ValueError('native_history_budget')
                reply_bytes += size
            except FileNotFoundError:
                error = 'native_source_missing'
            except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
                error = 'native_history_unavailable'
            except ValueError as exc:
                error = str(exc) if str(exc) in ERRORS else 'native_history_unavailable'
            result.append({'event_id': item['event_id'], 'error': error} if error else
                          {'event_id': item['event_id'], **projection})
        return result

    def execute(self, command, transport, headers):
        items = read_payload(command['payload'])['items']
        result = self.read(command['target']['session_id'], items)
        status, _ = transport('/api/supervisor/native-history/report', {
            'command_id': command['command_id'], 'items': result}, headers)
        return ('succeeded', 'history_reported') if status == 200 else ('failed', 'history_report_failed')
