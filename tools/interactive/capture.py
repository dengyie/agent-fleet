"""PTY producer over the existing encrypted RunnerCapture upload/replay path."""
from __future__ import annotations

import codecs
import json
import re
import time
from functools import partial

from tools.runner_source import atomic_private_json
from tools.session.runner_capture import RunnerCapture, session_prefix
from tools.session.sync import post

MAX_TERMINAL_LINE = 16 << 10


class InteractiveCapture:
    def __init__(self, capture):
        self.capture = capture
        self.bridge = capture.bridge
        self.failed = False
        self.pending = False
        self._closed = False
        self._started = False
        self._decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self._text = ''
        self._discard_line = False
        self._discard_tail = ''
        self._private_block = False

    def start(self):
        if not self._started:
            self._started = True
            self.capture.start_upload(before_flush=self.sync_native)

    def prepare_native(self, identity):
        if identity is not None:
            from tools.session.interactive_binding import reserve_binding
            reserve_binding(self.capture, identity)

    def _emit(self, text):
        from tools.session.capture.pty import _strip_control
        cleaned = _strip_control(text)
        begins = re.search(r'-----BEGIN [A-Z ]*PRIVATE KEY-----', cleaned)
        if begins:
            self._private_block = True
            self.bridge.ingest_one('[REDACTED PRIVATE KEY]', source='pty', strict=True)
            return
        if self._private_block:
            if re.search(r'-----END [A-Z ]*PRIVATE KEY-----', cleaned):
                self._private_block = False
            return
        # Empty / control-only PTY frames legitimately produce no event.
        before = self.bridge._persistence_rejections
        self.bridge.ingest_one(text, source='pty', strict=True)
        if self.bridge._persistence_rejections != before:
            raise RuntimeError('capture_failed')

    def emit_terminal(self, data):
        """Keep split UTF-8 and secrets together, with a hard line budget.

        Redaction cannot safely operate on arbitrary fragments of a secret.
        Retain an unfinished logical line; discard an overlong line in full
        until its newline rather than publish a possibly secret suffix.
        """
        if self._closed:
            return False
        try:
            with self.capture.lock:
                text = self._decoder.decode(data) if isinstance(data, bytes) else str(data)
                for part in text.splitlines(keepends=True):
                    complete = part.endswith(('\n', '\r'))
                    if not self._discard_line:
                        if len(self._text) + len(part) > MAX_TERMINAL_LINE:
                            # Even discarded lines may open a multiline key.
                            # Keep a bounded marker tail across terminal reads.
                            self._discard_tail = self._text
                            self._text = ''
                            self._discard_line = True
                            self.failed = True
                            self.bridge.ingest_one({'kind': 'policy_signal', 'payload': {
                                'severity': 'warning', 'policy': 'terminal_capture',
                                'reason': 'source_overflow'}}, strict=True)
                        else:
                            self._text += part
                    if self._discard_line:
                        from tools.session.capture.pty import _strip_control
                        discarded = _strip_control(self._discard_tail + part)
                        if re.search(r'-----BEGIN [A-Z ]*PRIVATE KEY-----', discarded):
                            self._private_block = True
                        self._discard_tail = discarded[-512:]
                    if complete:
                        if not self._discard_line:
                            self._emit(self._text)
                        self._text = ''
                        self._discard_line = False
                        self._discard_tail = ''
            return not self.failed
        except Exception:
            self.failed = True
            return False

    def sync_native(self):
        from tools.session.interactive_binding import sync_bound_capture
        with self.capture.lock:
            try:
                sync_bound_capture(self.capture)
            except Exception:
                self.failed = True
                # Keep uploading already durable PTY/lifecycle events even
                # when one native source needs recovery on the next pass.

    def finish(self, exit_code, reason=None, *, resumable=False):
        if self._closed:
            return
        self.capture.stop_upload()
        # Durable close intent precedes event emission; replay can finish a
        # failed append/checkpoint without claiming a second process exit.
        try:
            with self.capture.lock:
                data = json.loads(self.capture.record.read_text(encoding='utf-8'))
                atomic_private_json(self.capture.record, dict(data, interactive_exit={
                    'exit_code': int(exit_code), 'failed': bool(reason), 'resumable': bool(resumable)}))
        except Exception:
            self.failed = True
        try:
            with self.capture.lock:
                self._text += self._decoder.decode(b'', final=True)
                if self._text and not self._discard_line:
                    self._emit(self._text)
                self._text = ''
                self.sync_native()
        except Exception:
            self.failed = True
        try:
            from tools.session.interactive_binding import recover_close
            with self.capture.lock:
                recover_close(self.capture)
        except Exception:
            self.failed = True
        try:
            deadline = time.monotonic() + 3
            self.capture.flush(should_stop=lambda: time.monotonic() >= deadline)
        except Exception:
            pass  # durable queue is replayed by the existing control client
        self.pending = not self.capture.fully_acked()

    def close(self):
        if self._closed:
            return
        try:
            self.capture.stop_upload()
        finally:
            self.bridge.close()
            self._closed = True


def open_capture(request, *, cfg, session_id, process_group_id, terminal_kind, send=None):
    prefix = session_prefix(cfg.machine)
    if not session_id.startswith(prefix + 'cli_'):
        raise ValueError('invalid_session_id')
    task = {'attempt_id': session_id[len(prefix):], 'agent_type': request.family,
            'task_id': '', 'project': request.project, 'launch_origin': 'agf',
            'terminal_kind': terminal_kind}
    cap = RunnerCapture(cfg, task, send or partial(post, budget_s=3), process_group_id=process_group_id,
                        preserve_source=False)
    # SessionBridge.start historically isolates disk failures. Interactive
    # admission must prove a durable start before it creates a real process.
    initial = cap.bridge.spool.read_after(0, 4, 65536)
    if not {'session_start', 'session_metadata'} <= {row['kind'] for row in initial}:
        cap.bridge.close()
        raise ValueError('capture_unavailable')
    return InteractiveCapture(cap)
