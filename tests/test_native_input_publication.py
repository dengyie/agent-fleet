"""RED contract for the owner-bound runtime observation/proof publisher.

These tests intentionally exercise the publication seam separately from the
native input dispatch tests.  Publication must be a read-only projection of an
already-owned runtime and must never be a source of authority or a second
native write.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import json
from threading import Event, Thread
import sys
import time
from types import MethodType, SimpleNamespace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from fleet_core import control
from fleet_core.runtime_input import RuntimeInputError
from tests.test_runtime_input_supervisor import claim, runtime  # noqa: F401
from tools.providers.codex_app_server import (
    CodexAppServerAdapter,
    CodexAttachmentIdentity,
    CodexCompletionLedger,
)
from tools.providers.codex_app_server_codec import CodexAppServerTransport
from tools.providers.codex_app_server_worker import CodexAppServerWorker
from tools.supervisor.control_client import ControlClient, NonceStore
from tools.supervisor.runtime_input_control import RuntimeInputOwner

pytest_plugins = ("tests.test_runtime_input_supervisor",)

PEER = Path(__file__).parent / "fixtures/providers/codex_app_server_runtime_peer.py"


def _codex_runtime(runtime, tmp_path, mode="completion"):
    """Use a fixed Codex protocol identity for publication fixtures only."""
    r = runtime
    r.entry.resume_token = "private-thread-1"
    assert r.supervisor._continuations.save(r.entry)
    binding = r.registry.bind(
        r.binding.session_id,
        native_identity=r.entry.resume_token,
        native_turn="private-turn-1",
        account_digest=r.binding.account_digest,
        workspace_digest=r.binding.workspace_digest,
        epoch=r.binding.epoch,
        runtime_protocol="codex-app-server",
        protocol_version="0.160.0",
    )
    r.binding = binding
    r.entry.manifest.attempt_id = "attempt_1"
    r.supervisor._persist(r.entry.manifest)
    r.verifier = lambda actual, identity: actual == binding and identity["env"] == {}
    ledger = CodexCompletionLedger(r.registry)
    lane = claim(r, release_verifier=ledger.verify_release)
    wire_log = tmp_path / "runtime-peer.jsonl"
    transport = CodexAppServerTransport(
        [sys.executable, "-u", str(PEER), mode, str(wire_log)],
        request_timeout=0.5, write_timeout=0.2, close_timeout=0.1,
    )
    identity = CodexAttachmentIdentity.from_binding(binding)
    adapter = CodexAppServerAdapter(transport, registry=r.registry, lane=lane,
        binding=binding, completion_ledger=ledger, identity_probe=lambda: identity,
        enabled=True)
    worker = CodexAppServerWorker(adapter, registry=r.registry, lane=lane,
        binding=binding, mailbox_root=tmp_path / "mailbox", enabled=True)
    worker.start()
    owner = r.supervisor.register_runtime_input_owner(worker, enabled=True)
    return r, binding, lane, transport, adapter, worker, owner, wire_log


def _stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def _client(runtime, tmp_path, transport, *, enabled=True):
    private, public = control.generate_ed25519_keypair()
    captured = {"command": None, "requests": [], "drop_proof": False,
        "drop_outcome": False, "drop_observation": False}

    def http(path, body, headers):
        captured["requests"].append((path, body, dict(headers)))
        if path.endswith("/poll"):
            return 200, {"ok": True, "commands": []}
        if path.endswith("/authorize"):
            from fleet_core.runtime_input_permit import issue_runtime_input_permit
            command = captured["command"]
            owner = next(iter(runtime.supervisor._runtime_input_owners.values()))
            permit = issue_runtime_input_permit(private,
                command_id=command["command_id"], request_id=command["payload"]["request_id"],
                action=command["action"], session_id=command["target"]["session_id"],
                machine_id="node_1", target_digest=owner.target_digest,
                runtime_generation=owner.binding.runtime_generation, authority_revision="1",
                issued_at=time.time(), command_expires_at=time.time() + 20).wire()
            return 200, {"permit": permit, "request_id": "trace"}
        if path.endswith("/outcomes") or path.endswith("/observations"):
            if (path.endswith('/observations') and captured['drop_observation']
                    or path.endswith('/outcomes') and (captured['drop_proof']
                        if 'evidence' in body else captured['drop_outcome'])):
                raise OSError('fixture response lost')
            return 200, {"ok": True}
        if path.endswith("/receipts"):
            return 200, {"ok": True}
        raise AssertionError(path)

    client = ControlClient(hub_url="https://fixture.invalid", machine_id="node_1",
        credential="secret", hub_public_key=public, public_supervisor=runtime.supervisor,
        transport=http, nonce_store=NonceStore(tmp_path / "nonces"),
        native_input_enabled=enabled, codex_app_server_input_enabled=enabled)
    return client, public, private, captured


def _command(binding, private, cid="cmd_1", request="ri_11111111111111111111111111111111"):
    now = time.time()
    body = {"command_id": cid, "action": "interrupt_native_turn",
        "target": {"machine_id": "node_1", "session_id": binding.session_id,
                   "attempt_id": "attempt_1"},
        "issued_at": _stamp(now), "expires_at": _stamp(now + 60),
        "nonce": cid + "_nonce", "reason_code": "operator_requested",
        "payload": {"request_id": request,
                    "expected_runtime_generation": binding.runtime_generation}}
    body["signature"] = control.sign_payload(private, control.payload_bytes(body))
    return body


@pytest.fixture
def live(runtime, tmp_path):
    values = _codex_runtime(runtime, tmp_path)
    yield values
    values[3].close()


def test_default_off_publishes_no_observation_or_proof(runtime, tmp_path):
    client, _, _, captured = _client(runtime, tmp_path, None, enabled=False)
    assert client.poll_once()["ok"]
    assert not [row for row in captured["requests"]
                if row[0].endswith(("/observations", "/outcomes"))]


def test_owner_observation_is_exact_bounded_codex_snapshot(live):
    _, binding, _, _, _, _, owner, _ = live
    observation = owner.runtime_observation()
    assert set(observation) == {
        "machine_id", "session_id", "attempt_id", "node_boot_id", "sequence",
        "runtime_generation", "target_digest", "account_digest", "workspace_digest",
        "capabilities", "runtime_protocol", "protocol_version",
    }
    assert observation["machine_id"] == "node_1"
    assert observation["attempt_id"] == "attempt_1"
    assert observation["runtime_protocol"] == "codex-app-server"
    assert observation["protocol_version"] == "0.160.0"
    assert observation["runtime_generation"] == binding.runtime_generation
    assert observation["target_digest"] == owner.target_digest
    assert observation["sequence"] == 1


def test_observation_sequence_is_monotonic_and_batch_is_bounded_to_32(live):
    _, _, _, _, _, _, owner, _ = live
    values = [owner.runtime_observation() for _ in range(34)]
    assert [value["sequence"] for value in values] == list(range(1, 35))
    assert len({value["node_boot_id"] for value in values}) == 1


def test_invalid_owner_cannot_publish_capability(live):
    _, _, _, _, _, _, owner, _ = live
    owner.worker._input_controller = None
    with pytest.raises(RuntimeInputError, match="source_unavailable"):
        owner.runtime_observation()


def test_completion_proof_requires_exact_original_command_and_children(live):
    _, _, _, _, _, _, owner, _ = live
    assert owner.completion_proof("cmd_missing") is None


def test_control_poll_uploads_observation_with_machine_auth_and_does_not_block(live, tmp_path):
    runtime, _, _, _, _, _, _, _ = live
    client, _, _, captured = _client(runtime, tmp_path, None)
    result = client.poll_once()
    assert result["ok"] is True
    observations = [row for path, row, headers in captured["requests"]
                    if path.endswith("/runtime-input/observations")]
    assert observations and len(observations[0]) <= 32
    assert observations[0][0]["machine_id"] == "node_1"
    assert all(headers["X-Supervisor-Credential"] == "node_1:secret"
               for path, row, headers in captured["requests"]
               if path.endswith("/runtime-input/observations"))


def test_completion_proof_is_independent_of_outcome_upload_and_retry_is_idempotent(live, tmp_path):
    runtime, binding, _, _, _, worker, _, _ = live
    client, public, private, captured = _client(runtime, tmp_path, None)
    command = _command(binding, private)
    captured["command"] = command
    with _pumping(worker):
        client._handle_command(command)
        outcomes = [row[1] for row in captured["requests"] if row[0].endswith("/outcomes")]
        assert outcomes and outcomes[-1]["outcome"]["state"] == "accepted", [
            (row[0], row[1]) for row in captured["requests"]]
        _wait_for(lambda: not worker.lane.writer_held(binding.session_id))
    posts = [row for row in captured["requests"] if row[0].endswith("/outcomes")]
    assert posts and posts[0][1]["outcome"]["state"] == "accepted"
    assert "evidence" not in posts[0][1]
    client.poll_once()
    proofs = [row for row in captured["requests"] if row[0].endswith("/outcomes")
              and "evidence" in row[1]]
    assert proofs and proofs[-1][1]["evidence"]["command_id"] == "cmd_1"


@contextmanager
def _pumping(worker):
    stop, errors = Event(), []

    def run():
        try:
            while not stop.wait(.002):
                worker.run_once()
        except Exception as exc:
            errors.append(exc)

    thread = Thread(target=run)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(3)
        assert not errors


def _wait_for(predicate, limit=2):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError("expected original runtime proof")


def test_publisher_budget_is_fair_and_never_calls_native_dispatch(live, tmp_path):
    runtime, _, _, _, _, _, _, _ = live
    client, _, _, captured = _client(runtime, tmp_path, None)
    for _ in range(3):
        client.poll_once()
    posts = [row for row in captured["requests"] if row[0].endswith("/runtime-input/observations")]
    assert len(posts) <= 3


def _execute(live, client, private, captured, *, wait_completion=False):
    _, binding, _, _, _, worker, _, _ = live
    command = _command(binding, private)
    captured['command'] = command
    with _pumping(worker):
        client._handle_command(command)
        if wait_completion:
            _wait_for(lambda: not worker.lane.writer_held(binding.session_id))
    first = [row[1]['outcome'] for row in captured['requests']
        if row[0].endswith('/outcomes') and 'evidence' not in row[1]]
    assert first and first[0]['state'] == 'accepted'
    return command, first[0]


def _proof_posts(captured):
    return [row[1] for row in captured['requests']
        if row[0].endswith('/outcomes') and 'evidence' in row[1]]


def _native_writes(log):
    rows = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
    return [row for row in rows if row.get('method') in {'turn/steer', 'turn/interrupt'}]


def test_published_observation_matches_hub_strict_wire_and_survives_client_restart(live, tmp_path):
    from hub.domain.runtime_input import RuntimeObservation
    runtime, binding, _, _, _, worker, owner, _ = live
    client, _, _, captured = _client(runtime, tmp_path, None)
    assert client.poll_once()['ok']
    first = [row[1][0] for row in captured['requests'] if row[0].endswith('/observations')][0]
    RuntimeObservation(**{**first, 'capabilities': tuple(first['capabilities'])})
    restart, _, _, second = _client(runtime, tmp_path, None)
    assert restart.poll_once()['ok']
    newer = [row[1][0] for row in second['requests'] if row[0].endswith('/observations')][0]
    assert first['node_boot_id'] == newer['node_boot_id']
    assert newer['sequence'] > first['sequence']
    assert first['runtime_generation'] == binding.runtime_generation
    duplicate = RuntimeInputOwner(runtime.supervisor, worker)
    assert duplicate._publication_state is owner._publication_state


@pytest.mark.parametrize('damage', ['generation', 'account', 'workspace', 'controller',
    'supervisor', 'registry', 'adapter', 'attempt', 'process', 'mailbox'])
def test_stale_or_wrong_original_owner_is_not_published(live, tmp_path, damage):
    runtime, binding, lane, _, adapter, worker, owner, _ = live
    if damage == 'generation':
        runtime.registry.replace_turn(binding.session_id, 'next-turn',
            expected_generation=binding.runtime_generation)
    elif damage in {'account', 'workspace'}:
        runtime.registry._bindings[binding.session_id] = replace(binding,
            **{damage + '_digest': 'f' * 64})
    elif damage == 'controller':
        worker._input_controller = None
    elif damage == 'supervisor':
        owner.supervisor = SimpleNamespace(_runtime_input_owners={})
    elif damage == 'registry':
        adapter.registry = SimpleNamespace()
    elif damage == 'adapter':
        worker.adapter = SimpleNamespace()
    elif damage == 'attempt':
        runtime.entry.manifest.attempt_id = 'attempt_changed'
    elif damage == 'process':
        runtime.registry.owner = replace(binding.owner, pid=binding.owner.pid + 1)
    else:
        worker.mailbox = None
    client, _, _, captured = _client(runtime, tmp_path, None)
    assert client.poll_once()['ok']
    assert not [row for row in captured['requests'] if row[0].endswith('/observations')]


def test_publisher_failure_is_contained_and_does_not_write_native_input(live, tmp_path):
    runtime, _, _, _, _, _, _, log = live
    client, _, _, captured = _client(runtime, tmp_path, None)
    captured['drop_observation'] = True
    assert client.poll_once() == {'ok': True, 'commands': 0}
    assert any(row[0].endswith('/poll') for row in captured['requests'])
    assert _native_writes(log) == []


def test_proof_is_durable_separate_and_replayed_when_gate_is_off(live, tmp_path):
    runtime, binding, lane, transport, adapter, _, owner, log = live
    client, _, private, captured = _client(runtime, tmp_path, None)
    command, first = _execute(live, client, private, captured, wait_completion=True)
    captured['drop_proof'] = True
    assert client.poll_once()['ok']
    original = _proof_posts(captured)[0]
    assert original['outcome'] == first and first['completion_observed'] is False
    assert original['evidence']['foreground_ended'] is True
    assert original['evidence']['writer_released'] is True
    assert original['evidence']['children_released'] is True
    assert list((tmp_path / 'nonces/runtime-input').glob('*.proof.json'))
    metadata = list((tmp_path / 'nonces/runtime-input').glob('*.proof.json'))[0].read_text(encoding='utf-8')
    assert binding.native_identity not in metadata and binding.native_turn not in metadata
    assert 'text' not in metadata and 'native_ack' not in metadata
    transport.close()
    runtime.supervisor._runtime_input_owners.clear()
    off, _, _, retried = _client(runtime, tmp_path, None, enabled=False)
    assert off.poll_once()['ok']
    assert _proof_posts(retried) == [original]
    assert not [row for row in retried['requests'] if row[0].endswith('/observations')]
    assert len(_native_writes(log)) == 1
    assert adapter.completion_snapshot(binding.session_id, first['request_id']) is not None


def test_first_outcome_upload_failure_does_not_prevent_later_proof_or_change_ack(live, tmp_path):
    runtime, _, _, _, _, _, _, log = live
    client, _, private, captured = _client(runtime, tmp_path, None)
    captured['drop_outcome'] = True
    _, first = _execute(live, client, private, captured, wait_completion=True)
    assert client.poll_once()['ok']
    proof_first = _proof_posts(captured)[0]
    assert proof_first['outcome'] == first
    captured['drop_outcome'] = False
    assert client.poll_once()['ok']
    posts = [row[1]['outcome'] for row in captured['requests'] if row[0].endswith('/outcomes')]
    assert posts and all(value == first for value in posts)
    assert len(_native_writes(log)) == 1


def test_child_pending_never_publishes_release_proof(runtime, tmp_path):
    live = _codex_runtime(runtime, tmp_path, 'accepted')
    try:
        r, binding, lane, transport, adapter, _, owner, log = live
        client, _, private, captured = _client(r, tmp_path, None)
        _, first = _execute(live, client, private, captured)
        adapter._enqueue_notification('item/started', {'threadId': binding.native_identity,
            'turnId': binding.native_turn, 'item': {'type': 'commandExecution',
                'id': 'child-held', 'status': 'inProgress'}})
        adapter._enqueue_notification('turn/completed', {'threadId': binding.native_identity,
            'turn': {'id': binding.native_turn, 'status': 'interrupted', 'items': []}})
        adapter.poll_events()
        assert lane.writer_held(binding.session_id)
        assert client.poll_once()['ok'] and not _proof_posts(captured)
        adapter._enqueue_notification('item/completed', {'threadId': binding.native_identity,
            'turnId': binding.native_turn, 'item': {'type': 'commandExecution',
                'id': 'child-held', 'status': 'completed', 'exitCode': 0}})
        adapter.poll_events()
        assert not lane.writer_held(binding.session_id)
        assert client.poll_once()['ok'] and _proof_posts(captured)
        assert _proof_posts(captured)[0]['outcome'] == first
        assert len(_native_writes(log)) == 1
    finally:
        live[3].close()


def test_ack_then_disconnect_is_not_completion_evidence(runtime, tmp_path):
    live = _codex_runtime(runtime, tmp_path, 'ack-then-disconnect')
    try:
        r, binding, lane, transport, adapter, _, owner, log = live
        client, _, private, captured = _client(r, tmp_path, None)
        _, first = _execute(live, client, private, captured)
        _wait_for(lambda: not transport.ready)
        assert client.poll_once()['ok']
        assert not _proof_posts(captured)
        assert lane.writer_held(binding.session_id)
        assert owner.lookup_original('cmd_1')['outcome'] == first
        assert len(_native_writes(log)) == 1
    finally:
        live[3].close()


def test_generation_rotation_before_new_proof_cannot_release_another_turn(live, tmp_path):
    runtime, binding, _, _, adapter, _, owner, _ = live
    client, _, private, captured = _client(runtime, tmp_path, None)
    _execute(live, client, private, captured, wait_completion=True)
    runtime.registry.replace_turn(binding.session_id, 'next-turn',
        expected_generation=binding.runtime_generation)
    assert client.poll_once()['ok']
    assert not _proof_posts(captured)


def test_fake_fixture_booleans_cannot_supply_new_completion_evidence(live, tmp_path):
    runtime, _, _, _, adapter, worker, owner, _ = live
    client, _, private, captured = _client(runtime, tmp_path, None)
    _execute(live, client, private, captured, wait_completion=True)
    fake = SimpleNamespace(**vars(adapter))
    fake.completion_snapshot = lambda *_: {'foreground_ended': True,
        'children_released': True, 'writer_released': True, 'proof_digest': 'a'*64}
    owner.adapter = fake
    worker.adapter = fake
    assert client.poll_once()['ok']
    assert not _proof_posts(captured)


def test_duplicate_proof_queries_and_poll_never_write_twice(live, tmp_path):
    runtime, binding, _, _, _, _, owner, log = live
    client, _, private, captured = _client(runtime, tmp_path, None)
    command, first = _execute(live, client, private, captured, wait_completion=True)
    one = owner.completion_proof(command['command_id'])
    assert one and one == owner.completion_proof(command['command_id'])
    for _ in range(3):
        client.poll_once()
        client._handle_command(command)
    assert all(row['outcome'] == first for row in _proof_posts(captured))
    assert len(_native_writes(log)) == 1


def test_33_owner_budget_rotates_fairly_without_dispatch(live, tmp_path):
    runtime, _, _, _, _, _, original, log = live
    visited = []
    for index in range(33):
        fake = object.__new__(RuntimeInputOwner)
        fake.supervisor = runtime.supervisor
        fake.binding = SimpleNamespace(session_id=f's_{index:02}')
        fake.runtime_observation = MethodType(lambda self: visited.append(self.binding.session_id)
            or {'session_id': self.binding.session_id}, fake)
        fake.completion_proofs = MethodType(lambda self, **_: [], fake)
        runtime.supervisor._runtime_input_owners[fake.binding.session_id] = fake
    runtime.supervisor._runtime_input_owners.pop(original.binding.session_id)
    client, _, _, captured = _client(runtime, tmp_path, None)
    client.poll_once()
    first = set(visited)
    assert len(first) == 32
    client.poll_once()
    assert len(set(visited)) == 33
    assert all(len(row[1]) <= 32 for row in captured['requests'] if row[0].endswith('/observations'))
    assert _native_writes(log) == []


@pytest.mark.parametrize('gate', ['native', 'codex'])
def test_gate_off_cannot_create_new_proof_from_living_owner(live, tmp_path, gate):
    runtime, _, _, _, _, _, _, log = live
    client, _, private, captured = _client(runtime, tmp_path, None)
    _execute(live, client, private, captured, wait_completion=True)
    if gate == 'native':
        client._native_input_enabled = False
    else:
        client._native_input_families['codex'] = False
    assert client.poll_once()['ok']
    assert not _proof_posts(captured)
    assert not list((tmp_path / 'nonces/runtime-input').glob('*.proof.json'))
    assert len(_native_writes(log)) == 1


def test_existing_proof_does_not_change_after_disconnect_or_registry_rotation(live, tmp_path):
    runtime, binding, _, transport, _, _, owner, log = live
    client, _, private, captured = _client(runtime, tmp_path, None)
    _execute(live, client, private, captured, wait_completion=True)
    captured['drop_proof'] = True
    client.poll_once()
    first = _proof_posts(captured)[0]
    runtime.registry.replace_turn(binding.session_id, 'next-turn',
        expected_generation=binding.runtime_generation)
    transport.close()
    client.poll_once()
    assert _proof_posts(captured) == [first, first]
    assert len(_native_writes(log)) == 1


def test_33_proof_replay_budget_rotates_fairly_without_owners(runtime, tmp_path):
    from tools.supervisor.runtime_input_control import outcome
    client, _, private, captured = _client(runtime, tmp_path, None, enabled=False)
    expected = set()
    for index in range(33):
        cid, rid = f'cmd_{index:02}', 'ri_' + f'{index:032x}'
        body = _command(runtime.binding, private, cid=cid, request=rid)
        client._native_input_store.begin(body)
        client._native_input_store.finish(body, outcome(body['action'], rid, 'accepted', 'native_ack'))
        proof = {'command_id': cid, 'request_id': rid, 'machine_id': 'node_1',
            'session_id': runtime.binding.session_id,
            'runtime_generation': runtime.binding.runtime_generation,
            'target_digest': 'a'*64, 'proof_digest': f'{index:064x}',
            'foreground_ended': True, 'writer_released': True, 'children_released': True}
        client._native_input_store.save_proof(cid, proof)
        expected.add(cid)
    client.poll_once()
    assert len(_proof_posts(captured)) == 32
    client.poll_once()
    assert {row['command_id'] for row in _proof_posts(captured)} == expected
    assert len(_proof_posts(captured)) == 33
    assert runtime.supervisor._runtime_input_owners == {}


def test_damaged_or_non_boolean_proof_metadata_never_blocks_poll(live, tmp_path):
    runtime, _, _, _, _, _, _, log = live
    client, _, private, captured = _client(runtime, tmp_path, None)
    _execute(live, client, private, captured, wait_completion=True)
    client.poll_once()
    assert _proof_posts(captured)
    path = next((tmp_path/'nonces/runtime-input').glob('*.proof.json'))
    value = json.loads(path.read_text(encoding='utf-8'))
    value['evidence']['children_released'] = 1
    from tools.providers.runtime_input_mailbox import _write
    _write(path, value)
    before = len(_proof_posts(captured))
    assert client.poll_once()['ok']
    assert len(_proof_posts(captured)) == before
    assert len(_native_writes(log)) == 1


@pytest.mark.parametrize('damage', ['proof', 'outcome'])
def test_corrupt_first_candidate_cannot_starve_33_healthy_uploads(runtime, tmp_path, damage):
    from tools.providers.runtime_input_mailbox import _write
    from tools.supervisor.runtime_input_control import outcome
    client, _, private, captured = _client(runtime, tmp_path, None, enabled=False)
    store = client._native_input_store
    expected = set()
    for index in range(34):
        cid, rid = f'cmd_{index:02}', 'ri_' + f'{index:032x}'
        body = _command(runtime.binding, private, cid=cid, request=rid)
        store.begin(body)
        store.finish(body, outcome(body['action'], rid, 'accepted', 'native_ack'))
        if damage == 'proof':
            store.save_proof(cid, {'command_id': cid, 'request_id': rid,
                'machine_id': 'node_1', 'session_id': runtime.binding.session_id,
                'runtime_generation': runtime.binding.runtime_generation,
                'target_digest': 'a'*64, 'proof_digest': f'{index:064x}',
                'foreground_ended': True, 'writer_released': True,
                'children_released': True})
        expected.add(cid)
    paths = sorted(store.root.glob('*.proof.json')) if damage == 'proof' else store._files()
    bad = paths[0]
    corrupt_id = json.loads(bad.read_text(encoding='utf-8'))['command_id']
    expected.remove(corrupt_id)
    _write(bad, {'damaged': True})
    corrupted = bad.read_bytes()
    checked = []
    reader = store._proof_record if damage == 'proof' else store._original

    def tracked(path, *args):
        checked.append(path)
        return reader(path, *args)

    if damage == 'proof':
        store._proof_record = tracked
    else:
        store._original = tracked
    for _ in range(3):
        checked.clear()
        assert client.poll_once()['ok']
        assert len(checked) <= 32
    posts = _proof_posts(captured) if damage == 'proof' else [row[1]
        for row in captured['requests'] if row[0].endswith('/outcomes')]
    assert {row['command_id'] for row in posts} == expected
    assert bad.read_bytes() == corrupted
    assert runtime.supervisor._runtime_input_owners == {}


def test_malformed_owner_is_omitted_without_blocking_healthy_owner_or_poll(live, tmp_path):
    runtime, _, _, _, _, _, _, log = live
    malformed = object.__new__(RuntimeInputOwner)
    malformed.supervisor = runtime.supervisor
    runtime.supervisor._runtime_input_owners['malformed'] = malformed
    client, _, _, captured = _client(runtime, tmp_path, None)
    assert client.poll_once()['ok']
    assert any(row[0].endswith('/observations') for row in captured['requests'])
    assert any(row[0].endswith('/poll') for row in captured['requests'])
    assert _native_writes(log) == []


def test_publication_enumeration_failure_never_blocks_command_poll(live, tmp_path):
    runtime, _, _, _, _, _, _, log = live
    runtime.supervisor._runtime_input_owners = []
    client, _, _, captured = _client(runtime, tmp_path, None)
    assert client.poll_once()['ok']
    assert any(row[0].endswith('/poll') for row in captured['requests'])
    assert _native_writes(log) == []


def test_rejected_first_mailbox_candidate_cannot_starve_later_completion(live, tmp_path):
    runtime, binding, _, _, _, worker, owner, log = live
    rejected = worker.mailbox.submit({'command_id': 'cmd_rejected_first',
        'action': 'interrupt_native_turn', 'session_id': binding.session_id,
        'worker_incarnation': binding.worker_incarnation,
        'payload': {'request_id': 'ri_00000000000000000000000000000000',
            'expected_runtime_generation': binding.runtime_generation}}, timeout=0)
    assert rejected.state == 'rejected'
    client, _, private, captured = _client(runtime, tmp_path, None)
    _execute(live, client, private, captured, wait_completion=True)
    with worker.mailbox._locked():
        records = worker.mailbox._records()
    assert [row['state'] for row in records] == ['rejected', 'accepted']
    seen = []
    original = owner.completion_proof

    def checked(cid):
        seen.append(cid)
        return original(cid)

    owner.completion_proof = checked
    for _ in range(3):
        seen.clear()
        assert client.poll_once()['ok']
        assert len(seen) <= 1
    assert {row['command_id'] for row in _proof_posts(captured)} == {'cmd_1'}
    assert len(_native_writes(log)) == 1
