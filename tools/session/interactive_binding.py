"""Exact agf transcript routing in the existing private recovery index.

A small deterministic redirect avoids scanning all recovery records for every
native file. It contains only the Fleet session identifier. The target index,
native header and Supervisor manifest are revalidated before each use.
"""
from __future__ import annotations

import json
import re
import hashlib
from pathlib import Path

from tools.runner_source import atomic_private_json


def _read(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(32769)
    if len(raw) > 32768:
        raise ValueError('native_binding_invalid')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('native_binding_invalid')
    return value


def _pointer(cfg, family, path):
    from tools.session.sync import native_identity
    return Path(cfg.cache_dir) / 'conversations' / (native_identity(family, path) + '.agf-binding')


def reserve_binding(capture, identity):
    """Reserve an exact expected transcript before the provider is spawned."""
    data = _read(capture.record)
    pointer = _pointer(capture.cfg, data['agent_type'], identity['native_file_path'])
    if pointer.exists() and _read(pointer).get('session_id') != capture.session_id:
        raise ValueError('native_binding_conflict')
    atomic_private_json(capture.record, dict(data, native_binding=identity))
    atomic_private_json(pointer, {'version': 1, 'session_id': capture.session_id})


def binding_for(cfg, family, path):
    """None means unbound; corrupt/stale binding raises (never forks history)."""
    from tools.session.runner_capture import session_prefix
    pointer = _pointer(cfg, family, path)
    try:
        reference = _read(pointer)
    except FileNotFoundError:
        return None
    prefix = session_prefix(cfg.machine)
    sid = reference.get('session_id')
    if (reference.get('version') != 1 or not isinstance(sid, str)
            or not re.fullmatch(re.escape(prefix) + r'cli_[a-f0-9]{32}', sid)):
        raise ValueError('native_binding_invalid')
    data = _read(pointer.parent / (sid + '.json'))
    identity = data.get('native_binding')
    if (data.get('launch_origin') != 'agf' or data.get('agent_type') != family
            or data.get('attempt_id') != sid[len(prefix):] or not isinstance(identity, dict)
            or identity.get('family') != family
            or Path(identity.get('native_file_path', '')).resolve() != Path(path).resolve()):
        raise ValueError('native_binding_invalid')
    return data


def sync_bound_capture(capture):
    """Import a bounded native slice under the same spool lock and cursor."""
    from tools.interactive.native_identity import verify_identity
    from tools.session.capture.native_jsonl import tailer
    data = _read(capture.record)
    identity = data.get('native_binding')
    if identity is None:
        return 0
    verified = verify_identity(identity, family=data['agent_type'], cwd=identity.get('cwd', ''))
    if verified is None:
        return 0  # expected file may not yet exist during startup
    if not data.get('native_binding_verified'):
        if not capture.bridge.ingest_one({'kind': 'session_metadata', 'payload': {
                'native_identity_state': 'verified'}}, strict=True):
            raise RuntimeError('native_binding_pending')
        atomic_private_json(capture.record, dict(data, native_binding_verified=True))
    path = verified['native_file_path']
    checkpoint = capture.root / (capture.session_id + '.cursor')
    from tools.session.sync import MAX_LINE_BYTES, native_identity
    offset = 0
    if checkpoint.exists():
        state = _read(checkpoint)
        offset = state.get('offset')
        if type(offset) is not int or not 0 <= offset < (1 << 63):
            raise ValueError('native_checkpoint_invalid')
    reader = tailer(path, max_line_bytes=MAX_LINE_BYTES)
    reader.offset = offset
    if Path(path).stat().st_size < reader.offset:
        raise ValueError('native_history_changed')
    start = reader.offset
    entries = reader.read_entries()
    if reader.last_error and reader.last_error != 'nlj_oversized_line':
        raise RuntimeError('native_capture_pending')
    end, reader.offset = reader.offset, start
    # Full native records (including detailed tools/thinking exposed by the
    # native client) use the existing source-record redactor and normalizer.
    for row, row_end in entries:
        capture.bridge.ingest_native_record(row, native_identity(data['agent_type'], path) + ':' + str(row_end))
        reader.offset = row_end
        atomic_private_json(checkpoint, reader.checkpoint())
    reader.offset = end
    atomic_private_json(checkpoint, reader.checkpoint())
    capture.refresh_metadata(native_path=path, family=data['agent_type'], force=bool(entries), strict=True)
    return len(entries)


def recover_close(capture):
    """Publish an observed terminal exit after a failed durable close write."""
    data = _read(capture.record)
    close = data.get('interactive_exit')
    if close is None or data.get('interactive_exit_recorded') is True:
        return
    if (not isinstance(close, dict) or type(close.get('exit_code')) is not int
            or not -(1 << 31) <= close['exit_code'] < (1 << 32)
            or type(close.get('failed')) is not bool or type(close.get('resumable')) is not bool):
        raise ValueError('interactive_exit_invalid')
    code, resumable = close['exit_code'], close['resumable']
    rows = [
        ('session_metadata', {'native_resume': resumable, 'model_takeover': resumable}),
        ('process_exit', {'exit_code': code}),
        ('session_close', {'reason': 'completed' if code == 0 and not close['failed'] else 'failed',
                           'exit_code': code}),
    ]
    for kind, payload in rows:
        event_id = 'evt_' + hashlib.sha256((capture.session_id + '\0interactive_exit\0' + kind).encode()).hexdigest()[:40]
        if not capture.bridge.ingest_one({'kind': kind, 'payload': payload, 'event_id': event_id}, strict=True):
            raise RuntimeError('interactive_exit_pending')
    atomic_private_json(capture.record, dict(data, closed=True, resumable=resumable,
        model_takeover_version=1, interactive_exit_recorded=True))
