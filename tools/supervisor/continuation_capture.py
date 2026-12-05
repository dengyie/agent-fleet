"""Capture signed runner follow-ups in the original session stream."""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from tools.session.runner_capture import RunnerCapture
from tools.session.sync import post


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

    @property
    def active(self):
        with self._lock:
            return bool(self._starting) or any(thread.is_alive() for thread in self._threads.values())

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
        return {'version': 1, 'command_id': command_id, 'session_id': session_id,
            'task_id': task['task_id'], 'attempt_id': task['attempt_id'], 'project': task.get('project'),
            'process_group_id': manifest.process_group_id, 'phase': phase, 'started_at': time.time(),
            'before_tree': baseline[2] if isinstance(baseline, tuple) else None,
            'collection_reason': baseline.get('reason', 'result_unavailable') if isinstance(baseline, dict)
                else '' if baseline is not None else 'result_unavailable'}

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
                        or draft.get('phase') not in {'prepared', 'dispatched'}
                        or type(draft.get('started_at')) not in (int, float)
                        or not 0 <= draft['started_at'] <= 2**53
                        or not math.isfinite(draft['started_at'])):
                    logging.getLogger(__name__).warning('Continuation result draft invalid')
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

    def send(self, session_id, text, command_id=None, *, capacity_lease=None, start_deadline=None):
        handed_off = False
        with self._lock:
            if self._closed.is_set():
                if capacity_lease is not None:
                    capacity_lease.release()
                return 'capture_unavailable'
            self._threads = {sid: t for sid, t in self._threads.items() if t.is_alive()}
            if session_id in self._starting or session_id in self._threads:
                if capacity_lease is not None:
                    capacity_lease.release()
                return 'session_busy'
            self._starting.add(session_id)
        try:
            result = self._send(session_id, text, command_id, capacity_lease=capacity_lease, start_deadline=start_deadline)
            handed_off = result == 'appended'
            return result
        finally:
            with self._lock:
                self._starting.discard(session_id)
            if capacity_lease is not None and not handed_off:
                capacity_lease.release()

    def _send(self, session_id, text, command_id, *, capacity_lease=None, start_deadline=None):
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
        try:
            task = json.loads(record.read_text(encoding='utf-8'))
            if task.get('pruned') or not task.get('resumable'):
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
                    return 'capture_unavailable'
                # Finalize orphaned earlier task results before another
                # turn can invalidate that task workspace's baseline.
                if interactive:
                    self._recover_results(session_id=session_id)
            capture = RunnerCapture(self.cfg, task, post,
                process_group_id=manifest.process_group_id, replay=True)
        except (OSError, ValueError, RuntimeError):
            return 'capture_unavailable'
        try:
            baseline = self._baseline(session_id, task) if command_id else None
            draft = None
            if command_id:
                with self._lock:
                    self._active_commands.add(command_id)
                draft = self._draft(command_id, session_id, task, baseline, manifest, phase='prepared')
                self.results.save_draft(draft)
            options = {'capacity_lease': capacity_lease, 'expected_control_epoch': expected_epoch,
                       'start_deadline': start_deadline} if capacity_lease is not None else {}
            outcome = self.supervisor.append_user_turn(session_id, text, **options)
            if outcome != 'appended':
                if command_id:
                    self.results.finish_draft(command_id)
                    with self._lock:
                        self._active_commands.discard(command_id)
                capture.bridge.close()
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
            capture.stop_upload()
            capture.bridge.close()
            # A failed capture setup after spawn must not orphan a writer.
            if spawned:
                self.supervisor.terminate_session(session_id, grace_s=1)
            raise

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

    def _store_result(self, session_id, task, command_id, baseline, started, result, *, request_replay=True):
        if not command_id:
            return
        from tools.continuation_results import compare_trees, snapshot_tree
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
        try:
            native_bound = (task or {}).get('launch_origin') == 'agf' and isinstance((task or {}).get('native_binding'), dict)
            def source_line(line):
                return capture.line(line, source_only=True)
            result = self.supervisor.wait_session(session_id,
                timeout_s=self.cfg.agents.get((task or {}).get('agent_type', 'agy'), {}).get('timeout_s', 1800),
                on_line=source_line if native_bound else capture.line)
            if native_bound:
                self._sync_native(capture)
            capture.finish(result.exit_code, resumable=self.supervisor.continuation_ready(session_id))
        except Exception:
            logging.getLogger(__name__).exception('Continuation failed: %s', session_id)
            self.supervisor.terminate_session(session_id, grace_s=1)
            capture.finish(-1, resumable=False)
        finally:
            try:
                self._store_result(session_id, task, command_id, baseline,
                                   started or time.monotonic(), result)
                if command_id:
                    self.results.finish_draft(command_id)
            except Exception:
                logging.getLogger(__name__).warning('Continuation result not retained')
            try:
                capture.stop_upload()
                capture.bridge.close()
            finally:
                with self._lock:
                    self._active_commands.discard(command_id)
                if capacity_lease is not None:
                    capacity_lease.release()
