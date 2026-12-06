"""Capture signed runner follow-ups in the original session stream."""
from __future__ import annotations

import json
import logging
import math
import os
import secrets
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from tools.session.runner_capture import RunnerCapture
from tools.session.sync import post


# These Supervisor outcomes either precede create() or follow verified child
# cleanup. An unfamiliar outcome must retain the same fence as an exception.
_SAFE_APPEND_REJECTIONS = frozenset({'unsupported_action', 'native_session_unbound',
    'session_busy', 'model_config_unavailable', 'resume_unverified', 'control_failed',
    'terminated', 'adoption_revoked', 'pid_reused', 'exe_changed', 'no_permission', 'command_expired'})


class ContinuationCapture:
    def __init__(self, cfg, supervisor):
        self.cfg = cfg
        self.supervisor = supervisor
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.RLock()
        self._recovery_lock = threading.RLock()
        self._closed = threading.Event()
        self._starting = set()
        from tools.supervisor.continuation_result_upload import ContinuationResultUpload
        self.results = ContinuationResultUpload(cfg, post)
        self._replay_worker = None
        self._active_commands = set()
        self.node_boot_id = 'boot_' + secrets.token_hex(16)
        self._observation_sequence = 0
        self._queue_scan = None
        self._queue_writers = {}

    @property
    def active(self):
        with self._lock:
            return bool(self._starting) or any(thread.is_alive() for thread in self._threads.values())

    def queue_observations(self):
        """Bounded fresh local samples; retained transcripts cannot invent idle."""
        from fleet_core.prompt_queue_node import validate_queue_observations
        from tools.session.runner_capture import session_prefix
        from tools.supervisor.queue_evidence import load_identity, prove_binding, writer_lock
        from fleet_core.locking import LockBusy
        rows = []
        root = Path(self.cfg.cache_dir) / 'conversations'
        if not root.exists():
            return rows
        with self._lock:
            if self._queue_scan is None:
                self._queue_scan = os.scandir(root)
            for _ in range(32):
                try:
                    path = root / next(self._queue_scan).name
                except StopIteration:
                    self._queue_scan.close()
                    self._queue_scan = None
                    break
                if not path.name.startswith(session_prefix(self.cfg.machine)) or path.suffix != '.json':
                    continue
                try:
                    from tools.runner_source import private_read
                    task = json.loads(private_read(path, 131072))
                    frozen = task.get('queue_binding')
                    if task.get('queue_protocol_version') != 1 or not isinstance(frozen, dict):
                        continue
                    manifest = self.supervisor.get(path.stem)
                    identity = load_identity(self.cfg, path.stem)
                    current = prove_binding(self.cfg, task, manifest, identity)
                    supported = current == frozen
                    state = 'unsupported'
                    end = task.get('queue_end')
                    if supported and manifest.state == 'terminated' and manifest.reason == 'completed':
                        if (task.get('closed') is True and isinstance(end, dict)
                                and end.get('process_group_id') == manifest.process_group_id
                                and end.get('native_binding_revision') == frozen['native_binding_revision']):
                            probe = writer_lock(self.cfg, identity)
                            try:
                                probe.acquire(timeout=0)
                            except LockBusy:
                                state = 'busy'
                            else:
                                probe.release()
                                state = 'idle'
                    elif supported and manifest.state == 'running':
                        handle = self.supervisor._handle_of(path.stem)
                        if handle is not None and self.supervisor._ops.group_alive(handle):
                            state = 'busy'
                    self._observation_sequence += 1
                    rows.append({k: frozen[k] for k in ('version', 'machine_id', 'session_id',
                        'attempt_id', 'provider_account_id', 'workspace_registration_identity', 'native_binding_revision')})
                    rows[-1].update(process_group_id=manifest.process_group_id,
                        queued_followup_v1=state != 'unsupported',
                        native_identity_state='verified' if state != 'unsupported' else 'unbound',
                        state=state, end_observed=state == 'idle', node_boot_id=self.node_boot_id,
                        observation_sequence=self._observation_sequence)
                except Exception:
                    # Missing/corrupt local proof does not renew Hub freshness.
                    continue
        return validate_queue_observations(rows)

    def replay_results(self):
        # Called from the existing control-client poll loop. Network retries
        # run independently so a pending upload cannot delay control admission.
        with self._lock:
            if not self._closed.is_set() and (self._replay_worker is None or not self._replay_worker.is_alive()):
                self._replay_worker = threading.Thread(target=self._replay_results,
                    name='continuation-result-upload', daemon=True)
                self._replay_worker.start()

    def close(self) -> None:
        """Called after dispatch drains; retain unfinished uploads for restart."""
        with self._lock:
            self._closed.set()
            workers = list(self._threads.values())
            if self._replay_worker is not None:
                workers.append(self._replay_worker)
        for worker in workers:
            worker.join()
        self.results.close()

    def _replay_results(self):
        try:
            self._recover_results()
            self.results.replay(stop=self._closed.is_set)
        except Exception:
            logging.getLogger(__name__).warning('Continuation result recovery pending')

    def _draft(self, command_id, session_id, task, baseline, manifest, *, phase):
        value = {'version': 1, 'command_id': command_id, 'session_id': session_id,
            'task_id': task['task_id'], 'attempt_id': task['attempt_id'], 'project': task.get('project'),
            'process_group_id': manifest.process_group_id, 'phase': phase, 'started_at': time.time(),
            'before_tree': baseline[2] if isinstance(baseline, tuple) else None,
            'collection_reason': baseline.get('reason', 'result_unavailable') if isinstance(baseline, dict)
                else '' if baseline is not None else 'result_unavailable'}
        if isinstance(task.get('_queue_context'), dict):
            value['queue_context'] = task['_queue_context']
        return value

    def _recover_results(self, *, session_id=None):
        """Resolve saved drafts without launching, waiting for or signalling Agents."""
        for draft in self.results.drafts(session_id=session_id):
            if self._closed.is_set():
                return
            with self._recovery_lock:
                cid = draft.get('command_id')
                with self._lock:
                    busy = cid in self._active_commands or (session_id is None and draft.get('session_id') in self._starting)
                if busy:
                    continue
                if self.results.retained(cid):
                    self.results.finish_draft(cid)
                    continue
                identifiers = ('command_id', 'session_id', 'task_id', 'attempt_id', 'process_group_id')
                if (draft.get('version') != 1 or any(not isinstance(draft.get(key), str)
                        or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', draft[key]) is None for key in identifiers)
                        or draft.get('phase') not in {'prepared', 'dispatched', 'ended'}
                        or type(draft.get('started_at')) not in (int, float)
                        or not 0 <= draft['started_at'] <= 2**53
                        or not math.isfinite(draft['started_at'])):
                    logging.getLogger(__name__).warning('Continuation result draft invalid')
                    self.results.reject_draft(cid)
                    continue
                if draft['phase'] != 'ended' and draft.get('queue_context'):
                    # Another controller may be capturing this same child. A
                    # second process cannot convert its live draft into an
                    # immutable unknown result before that owner finishes.
                    try:
                        from fleet_core.locking import LockBusy
                        from tools.supervisor.queue_evidence import load_identity, writer_lock
                        probe = writer_lock(self.cfg, load_identity(self.cfg, draft['session_id']))
                        try:
                            probe.acquire(timeout=0)
                        except LockBusy:
                            continue
                        else:
                            probe.release()
                    except Exception:
                        continue  # Unverifiable writer ownership is not an end.
                if draft['phase'] == 'ended':
                    # The authoritative end journal is written after the child
                    # group was reaped, before optional workspace collection.
                    # Recovery uploads its saved bounded result without a new
                    # Agent invocation or collecting changes made later.
                    try:
                        from fleet_core.continuation_result import validate_result
                        ended = validate_result(draft.get('end_result'))
                        completion = ended.get('completion')
                        if (not isinstance(completion, dict)
                                or any(ended[k] != draft[k] for k in ('command_id', 'session_id', 'task_id'))
                                or completion['attempt_id'] != draft['attempt_id']
                                or completion['process_group_id'] != draft['process_group_id']):
                            raise ValueError('invalid_result_draft')
                        self.results.save(ended)
                        self.results.finish_draft(cid)
                    except (ValueError, TypeError, KeyError):
                        self.results.reject_draft(cid)
                    continue
                baseline = {'reason': 'result_unavailable'}
                task = {'task_id': draft['task_id'], 'attempt_id': draft['attempt_id'], 'project': draft.get('project')}
                try:
                    manifest = self.supervisor.get(draft['session_id'])
                    # "prepared" may have crashed before spawn; an unchanged
                    # startup terminal manifest cannot prove turn completion.
                    if (draft['phase'] == 'dispatched' and manifest.state == 'terminated'
                            and manifest.attempt_id == draft['attempt_id']
                            and manifest.process_group_id == draft['process_group_id']):
                        project = self._bound_project(draft['session_id'], task)
                        tree = draft.get('before_tree')
                        if project is not None and isinstance(tree, str) and re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', tree):
                            baseline = (Path(project), draft['task_id'], tree)
                        else:
                            baseline = {'reason': draft.get('collection_reason') or 'result_unavailable'}
                except Exception:
                    # Unknown incarnation/liveness has an explicit unknown
                    # result and no workspace collection; never resume again.
                    baseline = None
                # A terminal manifest does not retain the exit status. Do not
                # turn "completed" into a fabricated successful run. A failed
                # durable write leaves the draft intact for the next pass.
                self._store_result(draft['session_id'], task, cid, baseline,
                    time.monotonic() - min(365 * 86400, max(0, time.time() - draft['started_at'])), None,
                    request_replay=False)
                self.results.finish_draft(cid)

    def send(self, session_id, text, command_id=None, *, require_queue=False, capacity_lease=None, start_deadline=None):
        handed_off = False
        with self._lock:
            if self._closed.is_set():
                if capacity_lease is not None:
                    capacity_lease.release()
                return 'capture_unavailable'
            if session_id in self._queue_writers:
                if capacity_lease is not None:
                    capacity_lease.release()
                return 'session_busy'
            self._threads = {sid: t for sid, t in self._threads.items() if t.is_alive()}
            if session_id in self._starting or session_id in self._threads:
                if capacity_lease is not None:
                    capacity_lease.release()
                return 'session_busy'
            self._starting.add(session_id)
        try:
            result = self._send(session_id, text, command_id, require_queue=require_queue, capacity_lease=capacity_lease, start_deadline=start_deadline)
            handed_off = result == 'appended'
            return result
        finally:
            with self._lock:
                self._starting.discard(session_id)
            if capacity_lease is not None and not handed_off:
                capacity_lease.release()

    def _send(self, session_id, text, command_id, *, require_queue=False, capacity_lease=None, start_deadline=None):
        manifest = self.supervisor.get(session_id)
        entry = self.supervisor._entries.get(session_id) if capacity_lease is not None else None
        expected_epoch = entry.control_epoch if entry is not None else None
        interactive = getattr(manifest, 'capability_manifest', {}).get('launch_origin') == 'agf'
        if not interactive:
            # Preserve ordinary task recovery even when a new turn will
            # subsequently fail readiness or process-state admission.
            self._recover_results(session_id=session_id)
        if manifest.state != 'terminated' or manifest.reason != 'completed':
            return 'session_busy' if manifest.state == 'running' else 'unsupported_action'
        if not self.supervisor.continuation_ready(session_id):
            return 'native_session_unbound'
        record = self.cfg.cache_dir / 'conversations' / (session_id + '.json')
        spawned = False
        may_have_spawned = False
        append_entry = None
        prior_handle = None
        try:
            task = json.loads(record.read_text(encoding='utf-8'))
            queue_binding = task.get('queue_binding')
            if require_queue or queue_binding is not None:
                from tools.supervisor.queue_evidence import load_identity, prove_binding, writer_lock
                from fleet_core.locking import LockBusy
                identity = load_identity(self.cfg, session_id)
                binding = prove_binding(self.cfg, task, manifest, identity)
                end = task.get('queue_end')
                if (task.get('queue_protocol_version') != 1 or not isinstance(queue_binding, dict)
                        or binding != queue_binding or not command_id or task.get('closed') is not True
                        or not isinstance(end, dict)
                        or end.get('process_group_id') != manifest.process_group_id
                        or end.get('native_binding_revision') != queue_binding.get('native_binding_revision')):
                    return 'native_session_unbound'
                writer = writer_lock(self.cfg, identity)
                try:
                    writer.acquire(timeout=0)
                except LockBusy:
                    return 'session_busy'
                self._queue_writers[session_id] = writer
                task['_queue_context'] = {'version': 1, 'machine_id': manifest.machine_id,
                    'attempt_id': manifest.attempt_id, 'process_group_id': manifest.process_group_id,
                    'native_binding_revision': binding['native_binding_revision'],
                    'node_boot_id': self.node_boot_id}
            if task.get('pruned') or not task.get('resumable'):
                self._release_queue_writer(session_id)
                return 'capture_unavailable'
            taskless_interactive = (task.get('task_id') == ''
                and task.get('launch_origin') == 'agf'
                and interactive)
            if taskless_interactive:
                # Local terminals have no task workspace/result binding.
                # Signed command receipts remain owned by ControlClient;
                # this optional task result journal must not invent one.
                command_id = None
            else:
                if (not isinstance(task.get('task_id'), str)
                        or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', task['task_id']) is None):
                    self._release_queue_writer(session_id)
                    return 'capture_unavailable'
                # Finalize orphaned earlier task results before another
                # turn can invalidate that task workspace's baseline.
                if interactive:
                    self._recover_results(session_id=session_id)
            capture = RunnerCapture(self.cfg, task, post,
                process_group_id=manifest.process_group_id, replay=True)
        except Exception:
            self._release_queue_writer(session_id)
            return 'capture_unavailable'
        try:
            baseline = self._baseline(session_id, task) if command_id else None
            draft = None
            if command_id:
                with self._lock:
                    self._active_commands.add(command_id)
                draft = self._draft(command_id, session_id, task, baseline, manifest, phase='prepared')
                self.results.save_draft(draft)
            if task.get('_queue_context'):
                # The native resume preflight independently rechecks the
                # frozen identity while the cooperative native lock is held.
                entry = self.supervisor._entries[session_id]
                entry._queue_preflight = (self.cfg, task, self._queue_writers[session_id])
            try:
                append_entry = getattr(self.supervisor, '_entries', {}).get(session_id)
                prior_handle = getattr(append_entry, 'handle', None)
                # create() and manifest persistence both happen inside
                # append. An exception need not mean the child is absent.
                may_have_spawned = True
                options = {'capacity_lease': capacity_lease, 'expected_control_epoch': expected_epoch,
                           'start_deadline': start_deadline} if capacity_lease is not None else {}
                outcome = self.supervisor.append_user_turn(session_id, text, **options)
            finally:
                entry = getattr(self.supervisor, '_entries', {}).get(session_id)
                if entry is not None and hasattr(entry, '_queue_preflight'):
                    del entry._queue_preflight
            if outcome != 'appended':
                may_have_spawned = outcome not in _SAFE_APPEND_REJECTIONS
                if command_id:
                    if not may_have_spawned:
                        self.results.finish_draft(command_id)
                    with self._lock:
                        self._active_commands.discard(command_id)
                capture.bridge.close()
                # Unknown child cleanup retains both the original command
                # draft and cooperative writer; neither is a completed turn.
                if not may_have_spawned:
                    self._release_queue_writer(session_id)
                return outcome
            spawned = True
            if draft is not None:
                draft['phase'] = 'dispatched'
                draft['process_group_id'] = self.supervisor.get(session_id).process_group_id
                self.results.save_draft(draft)
            # Start capture before returning the delivery receipt; all
            # subsequent turns share the same durable sequence checkpoint.
            # An agf-bound transcript remains the authoritative message
            # source across terminal and web turns. Worker stdout is raw
            # evidence only; importing both would duplicate tools/messages.
            native_bound = interactive and isinstance(task.get('native_binding'), dict)
            capture.begin_turn(text, record_user=not native_bound)
            capture.start_upload(before_flush=(lambda: self._sync_native(capture)) if native_bound else None)
            thread = threading.Thread(target=self._finish,
                args=(session_id, capture, command_id, baseline, time.monotonic(), task, capacity_lease),
                name='native-continuation-' + session_id[-12:], daemon=True)
            with self._lock:
                self._threads[session_id] = thread
                thread.start()
            return outcome
        except Exception:
            with self._lock:
                self._active_commands.discard(command_id)
            capture_closed = self._close_capture(capture)
            cleanup_checked = not may_have_spawned
            if may_have_spawned:
                try:
                    current = getattr(self.supervisor, '_entries', {}).get(session_id)
                    # Only this append's current entry/child may be
                    # signalled. An unchanged startup manifest cannot prove
                    # what an interrupted create() did with its child.
                    if current is append_entry and current is not None:
                        with current.control_lock:
                            handle = current.handle
                            if (self.supervisor._entries.get(session_id) is current
                                    and (spawned or (handle is not None and handle is not prior_handle))):
                                outcome = self.supervisor.terminate_session(session_id, grace_s=1)
                                # ``append_user_turn`` may have already reaped an
                                # unpublished child before its persistence error
                                # reached us.  Its private handle is then closed
                                # but can remain attached to the entry; release
                                # that stale in-memory binding only after the
                                # bounded terminate proof succeeds.
                                if outcome in {'terminated', 'terminated_forced',
                                               'already_finished', 'no_live_process',
                                               'terminated_forced'}:
                                    release_handle = getattr(self.supervisor, '_release_handle', None)
                                    if callable(release_handle):
                                        release_handle(session_id)
                                cleanup_checked = True
                except Exception:
                    logging.getLogger(__name__).warning('Continuation child cleanup pending')
            if capture_closed and cleanup_checked:
                self._release_queue_writer(session_id, after_spawn=may_have_spawned)
            raise

    @staticmethod
    def _close_capture(capture):
        closed = True
        for cleanup in (capture.stop_upload, capture.bridge.close):
            try:
                cleanup()
            except Exception:
                closed = False
                logging.getLogger(__name__).warning('Continuation capture cleanup pending')
        return closed

    def _queue_child_stopped(self, session_id):
        try:
            entry = self.supervisor._entries.get(session_id)
            if entry is None:
                return False
            with entry.control_lock:
                manifest = self.supervisor.get(session_id)
                return (self.supervisor._entries.get(session_id) is entry
                    and manifest.state == 'terminated' and manifest.reason != 'escape_unverified'
                    and entry.handle is None and entry.resume_pending is None)
        except Exception:
            return False

    def _release_queue_writer(self, session_id, *, after_spawn=False):
        if session_id not in self._queue_writers:
            return
        if after_spawn:
            try:
                entry = self.supervisor._entries.get(session_id)
                if entry is None:
                    return
                with entry.control_lock:
                    if not self._queue_child_stopped(session_id):
                        return  # Unknown cleanup cannot open a second native writer.
                    self._queue_writers.pop(session_id).release()
                    return
            except Exception:
                return
        writer = self._queue_writers.pop(session_id, None)
        if writer is not None:
            writer.release()

    @staticmethod
    def _sync_native(capture):
        from tools.session.interactive_binding import sync_bound_capture
        try:
            with capture.lock:
                sync_bound_capture(capture)
        except Exception:
            # Keep the durable cursor for replay; a source read failure must
            # not kill a healthy provider or prevent other event uploads.
            logging.getLogger(__name__).warning('Continuation native capture pending')

    def _bound_project(self, session_id, task):
        project = self.cfg.projects.get(task.get('project'))
        if project is None:
            return None
        expected = Path(project).parent / (Path(project).name + '.fleet-worktrees') / task['task_id']
        entry = self.supervisor._entries.get(session_id)
        if not entry or not entry.cwd or Path(entry.cwd).resolve() != expected.resolve():
            return None
        return Path(project)

    def _baseline(self, session_id, task):
        """Require exact configured project + original retained native cwd."""
        from tools.continuation_results import snapshot_tree, ContinuationResultUnavailable
        project = self._bound_project(session_id, task)
        if project is None:
            return None
        try:
            return project, task['task_id'], snapshot_tree(project, task['task_id'])
        except ContinuationResultUnavailable as exc:
            return {'reason': exc.code}
        except Exception:
            return None

    def _result_value(self, session_id, task, command_id, started, result):
        exit_code = result.exit_code if result is not None else -1
        value = {'command_id': command_id, 'session_id': session_id,
            'task_id': task['task_id'], 'execution_state':
                'unknown' if result is None else 'cancelled' if result.aborted else
                'succeeded' if exit_code == 0 else 'failed',
            'collection_state': 'unavailable', 'collection_reason': 'result_unavailable',
            'exit_code': exit_code, 'duration_s': min(365 * 86400, max(0, time.monotonic() - started)),
            'finished_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            'diff_stat': '', 'diff_patch': '', 'test_summary': None,
            'diff_truncated': False, 'stat_truncated': False, 'redacted': False}
        completion = (task or {}).get('_queue_context')
        if result is not None and isinstance(completion, dict):
            manifest = self.supervisor.get(session_id)
            if (manifest.state == 'terminated' and manifest.attempt_id == completion['attempt_id']
                    and manifest.process_group_id == completion['process_group_id']
                    and getattr(result, 'outcome', None) == 'finished'):
                value['completion'] = {**completion, 'end_observed': True}
        return value

    def _store_result(self, session_id, task, command_id, baseline, started, result, *, request_replay=True):
        if not command_id:
            return
        from tools.continuation_results import compare_trees, snapshot_tree
        value = dict(task['_ended_result']) if (task or {}).get('_ended_result') else self._result_value(
            session_id, task, command_id, started, result)
        if isinstance(baseline, dict):
            value['collection_reason'] = baseline['reason']
        elif baseline is not None:
            try:
                project, task_id, before = baseline
                collected = compare_trees(project, task_id, before, snapshot_tree(project, task_id))
                value.update({key: collected[key] for key in
                    ('diff_stat', 'diff_patch', 'test_summary', 'diff_truncated', 'stat_truncated', 'redacted')})
                value.update(collection_state='complete', collection_reason='')
                if collected['summary_unavailable']:
                    value.update(collection_state='partial', collection_reason='test_summary_unavailable')
            except Exception as exc:
                value['collection_reason'] = getattr(exc, 'code', 'result_unavailable')
        self.results.save(value)
        if request_replay:
            self.replay_results()

    def _finish(self, session_id, capture, command_id=None, baseline=None, started=None, task=None, capacity_lease=None):
        result = None
        queued = bool((task or {}).get('_queue_context'))
        end_verified = not queued
        try:
            native_bound = (task or {}).get('launch_origin') == 'agf' and isinstance((task or {}).get('native_binding'), dict)
            def source_line(line):
                return capture.line(line, source_only=True)
            result = self.supervisor.wait_session(session_id,
                timeout_s=self.cfg.agents.get((task or {}).get('agent_type', 'agy'), {}).get('timeout_s', 1800),
                on_line=source_line if native_bound else capture.line)
            end_verified = not queued or self._queue_child_stopped(session_id)
            if not end_verified:
                return  # No result or closed transcript can establish this child ended.
            if native_bound:
                self._sync_native(capture)
            if command_id and (task or {}).get('_queue_context'):
                ended = self._result_value(session_id, task, command_id,
                    started or time.monotonic(), result)
                if ended.get('completion'):
                    manifest = self.supervisor.get(session_id)
                    draft = self._draft(command_id, session_id, task, baseline, manifest, phase='ended')
                    draft['end_result'] = ended
                    self.results.save_draft(draft)
                    task['_ended_result'] = ended
            capture.finish(result.exit_code, resumable=self.supervisor.continuation_ready(session_id))
        except Exception:
            logging.getLogger(__name__).exception('Continuation failed: %s', session_id)
            try:
                self.supervisor.terminate_session(session_id, grace_s=1)
            except Exception:
                logging.getLogger(__name__).warning('Continuation child cleanup pending')
            end_verified = not queued or self._queue_child_stopped(session_id)
            if end_verified:
                try:
                    capture.finish(-1, resumable=False)
                except Exception:
                    logging.getLogger(__name__).warning('Continuation close evidence pending')
        finally:
            try:
                if end_verified:
                    self._store_result(session_id, task, command_id, baseline,
                                       started or time.monotonic(), result)
                    if command_id:
                        self.results.finish_draft(command_id)
            except Exception:
                logging.getLogger(__name__).warning('Continuation result not retained')
            capture_closed = self._close_capture(capture)
            with self._lock:
                self._active_commands.discard(command_id)
                if capture_closed and end_verified:
                    self._release_queue_writer(session_id, after_spawn=True)
            if capacity_lease is not None:
                capacity_lease.release()
