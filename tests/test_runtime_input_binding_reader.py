"""Caller-owned original Codex authority, independent of node observations."""
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest

from fleet_core.runtime_input import RuntimeInputError
from hub.composition.runtime_input import prepare_runtime_input, wire_runtime_input
from hub.domain.runtime_input import RuntimeObservation
from hub.infrastructure.runtime_input_binding_repository import (
    RuntimeInputAccountBinding,
    RuntimeInputBindingRepository,
    RuntimeInputBindingSnapshot,
    RuntimeInputLaunchBinding,
    RuntimeInputWriterAttachment,
)
from tests import test_runtime_input_service

runtime = test_runtime_input_service.runtime

GEN = 'rig_' + 'a' * 64
SID = 'runner_one'


@pytest.fixture
def source(runtime):
    service, state, _, _ = runtime
    launch = RuntimeInputLaunchBinding(session_id=SID, machine_id='m1', attempt_id='a1',
        owner_id='owner', account_digest='c' * 64, workspace_digest='d' * 64,
        account_revision='1', runtime_generation=GEN, turn_digest='e' * 64,
        runtime_protocol='codex-app-server', protocol_version='0.160.0',
        attachment_identity='f' * 64)
    account = RuntimeInputAccountBinding(owner_id='owner', machine_id='m1',
        account_digest='c' * 64, revision='1', ready=True, revoked=False)
    attachment = RuntimeInputWriterAttachment(binding=launch, attached=True, revoked=False)
    snapshot = RuntimeInputBindingSnapshot(launch, account, attachment)
    calls = []
    owned = SimpleNamespace(snapshot=snapshot)

    def read(session_id, actor):
        calls.append((session_id, actor))
        return owned.snapshot

    owned.read_runtime_input_binding_readonly = read
    reader = RuntimeInputBindingRepository(owned, enabled=True)
    service.binding_reader = reader
    service.protocol_versions = frozenset({('codex', 'codex-app-server', '0.160.0')})
    service.repository.observe('m1', (RuntimeObservation('m1', SID, 'a1', 'boot1', 2,
        GEN, state['binding'].target_digest, 'c' * 64, 'd' * 64,
        ('steer', 'interrupt'), 'codex-app-server', '0.160.0'),))
    return service, state, owned, reader, calls


def submit(service):
    return service.submit('owner', SID, 'steer', {'client_token': 'binding-token',
        'text': 'continue', 'expected_runtime_generation': GEN})


def test_reader_returns_exact_original_account_turn_engine_and_attachment(source):
    service, state, _owned, reader, calls = source
    binding = reader(state['row'], 'owner')
    assert binding.authority_revision == '1'
    assert binding.machine_id == 'm1' and binding.workspace_digest == 'd' * 64
    assert binding.runtime_generation == GEN and binding.turn_digest == 'e' * 64
    assert binding.runtime_protocol == 'codex-app-server' and binding.protocol_version == '0.160.0'
    assert binding.attachment_identity == 'f' * 64
    assert calls == [(SID, 'owner')]
    assert service.capability('owner', SID)['available'] is True
    assert submit(service)['state'] == 'pending'


@pytest.mark.parametrize('change', ('account_revision', 'account_revoked', 'account_not_ready',
    'account_owner', 'account_machine', 'account_digest', 'workspace', 'owner', 'machine',
    'attempt', 'session', 'generation', 'turn', 'engine_version', 'attachment',
    'detached', 'attachment_revoked', 'missing'))
def test_stale_or_foreign_original_authority_never_writes(source, change):
    service, _state, owned, _reader, _calls = source
    snapshot = owned.snapshot
    if change.startswith('account_'):
        field, value = {
            'account_revision': ('revision', '2'), 'account_revoked': ('revoked', True),
            'account_not_ready': ('ready', False), 'account_owner': ('owner_id', 'other'),
            'account_machine': ('machine_id', 'm2'), 'account_digest': ('account_digest', 'b' * 64),
        }[change]
        owned.snapshot = replace(snapshot, account=replace(snapshot.account, **{field: value}))
    elif change in {'detached', 'attachment_revoked'}:
        field = 'attached' if change == 'detached' else 'revoked'
        owned.snapshot = replace(snapshot, attachment=replace(snapshot.attachment,
            **{field: change == 'attachment_revoked'}))
    elif change == 'missing':
        owned.snapshot = None
    else:
        field, value = {
            'workspace': ('workspace_digest', 'b' * 64), 'owner': ('owner_id', 'other'),
            'machine': ('machine_id', 'm2'), 'attempt': ('attempt_id', 'a2'),
            'session': ('session_id', 'runner_other'), 'generation': ('runtime_generation', 'rig_' + 'b' * 64),
            'turn': ('turn_digest', 'b' * 64), 'engine_version': ('protocol_version', '0.161.0'),
            'attachment': ('attachment_identity', 'b' * 64),
        }[change]
        owned.snapshot = replace(snapshot, attachment=replace(snapshot.attachment,
            binding=replace(snapshot.launch, **{field: value})))
    assert service.capability('owner', SID)['available'] is False
    with pytest.raises(RuntimeInputError):
        submit(service)
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM runtime_input_operations').fetchone()[0] == 0


def test_observation_generation_cannot_replace_original_turn_generation(source):
    service, state, _owned, _reader, _calls = source
    service.repository.observe('m1', (RuntimeObservation('m1', SID, 'a1', 'boot1', 3,
        'rig_' + 'b' * 64, state['binding'].target_digest, 'c' * 64, 'd' * 64,
        ('steer', 'interrupt'), 'codex-app-server', '0.160.0'),))
    assert service.capability('owner', SID)['available'] is False
    with pytest.raises(RuntimeInputError):
        submit(service)


def test_attachment_loss_during_original_writer_admission_rolls_back(source):
    service, _state, owned, reader, calls = source
    original = owned.read_runtime_input_binding_readonly

    def changing(sid, actor):
        if calls:
            owned.snapshot = replace(owned.snapshot, attachment=replace(
                owned.snapshot.attachment, attached=False))
        return original(sid, actor)

    owned.read_runtime_input_binding_readonly = changing
    assert service.binding_reader is reader
    with pytest.raises(RuntimeInputError):
        submit(service)
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM runtime_input_operations').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0


def test_revision_change_during_writer_admission_cannot_preserve_old_scope(source):
    service, _state, owned, _reader, calls = source
    original = owned.read_runtime_input_binding_readonly

    def changing(sid, actor):
        if calls:
            snapshot = owned.snapshot
            launch = replace(snapshot.launch, account_revision='2')
            owned.snapshot = replace(snapshot, launch=launch,
                account=replace(snapshot.account, revision='2'),
                attachment=replace(snapshot.attachment, binding=launch))
        return original(sid, actor)

    owned.read_runtime_input_binding_readonly = changing
    with pytest.raises(RuntimeInputError, match='authorization_revoked'):
        submit(service)
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM runtime_input_operations').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0


def test_unavailable_original_source_fails_before_any_write_or_permit(source):
    service, state, owned, _reader, _calls = source

    def unavailable(*_args):
        raise OSError('private account path unavailable')

    owned.read_runtime_input_binding_readonly = unavailable
    assert service.capability('owner', SID)['reason_code'] == 'source_unavailable'
    with pytest.raises(RuntimeInputError, match='runtime_input_unavailable'):
        submit(service)
    assert state['permits'] == [] and state['audit'] == []
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0


def test_caller_mapping_cannot_be_used_as_original_binding_snapshot(source):
    service, _state, owned, _reader, _calls = source
    snapshot = owned.snapshot
    owned.snapshot = {'launch': snapshot.launch, 'account': snapshot.account,
                      'attachment': snapshot.attachment}
    assert service.capability('owner', SID)['available'] is False
    with pytest.raises(RuntimeInputError):
        submit(service)


@pytest.mark.parametrize('field', ('ready', 'revoked'))
def test_account_boolean_contract_is_exact(source, field):
    service, _state, owned, _reader, _calls = source
    owned.snapshot = replace(owned.snapshot, account=replace(owned.snapshot.account,
        **{field: 1 if field == 'ready' else 0}))
    assert service.capability('owner', SID)['available'] is False


def test_partial_runtime_details_are_invalid_and_not_a_grant(source):
    _service, state, _owned, reader, _calls = source
    binding = reader(state['row'], 'owner')
    with pytest.raises(RuntimeInputError, match='invalid_runtime_input_binding'):
        replace(binding, attachment_identity='')


@pytest.mark.parametrize('family', ('claude', 'pi', 'agy', 'acp'))
def test_unsupported_families_do_not_read_original_authority(source, family):
    service, state, _owned, reader, calls = source
    assert reader({**state['row'], 'agent_family': family}, 'owner') is None
    assert calls == []
    state['row']['agent_family'] = family
    assert service.capability('owner', SID)['available'] is False
    assert calls == []


def test_disabled_reader_and_composition_perform_no_io(source):
    _service, state, owned, _reader, calls = source
    assert RuntimeInputBindingRepository(owned)(state['row'], 'owner') is None
    config = SimpleNamespace(native_input_enabled=False, native_input_migrations_enabled=False,
        codex_app_server_input_enabled=False, claude_stream_input_enabled=False,
        pi_rpc_input_enabled=False, agy_acp_input_enabled=False)
    assert prepare_runtime_input(config) is None
    wire_runtime_input(SimpleNamespace(), config, None)
    assert calls == []


def test_composition_installs_only_explicit_caller_owned_codex_reader(source):
    service, _state, owned, _reader, calls = source
    service.supervisor.public_key = lambda: 'fixture-key'
    app = SimpleNamespace(extensions={'fleet': {'services': {'sessions': service.sessions,
        'supervisor': service.supervisor}, 'repositories': {'runtime_input_binding_source': owned}}},
        config={})
    config = SimpleNamespace(native_input_enabled=True, codex_app_server_input_enabled=True)
    wire_runtime_input(app, config, service.repository)
    actual = app.extensions['fleet']['services']['runtime_input']
    assert isinstance(actual.binding_reader, RuntimeInputBindingRepository)
    assert calls == []
    assert actual.capability('owner', SID)['available'] is True


def test_disabled_codex_composition_does_not_enter_injected_source(source):
    service, _state, owned, _reader, calls = source
    service.supervisor.public_key = lambda: 'fixture-key'
    app = SimpleNamespace(extensions={'fleet': {'services': {'sessions': service.sessions,
        'supervisor': service.supervisor}, 'repositories': {'runtime_input_binding_source': owned}}},
        config={})
    config = SimpleNamespace(native_input_enabled=True, codex_app_server_input_enabled=False,
        claude_stream_input_enabled=True, pi_rpc_input_enabled=True, agy_acp_input_enabled=True)
    wire_runtime_input(app, config, service.repository)
    actual = app.extensions['fleet']['services']['runtime_input']
    assert actual.protocol_versions == frozenset()
    assert actual.capability('owner', SID)['available'] is False
    assert calls == []


def test_missing_source_remains_closed_without_manufacturing_account_authority(source):
    service, _state, _owned, _reader, calls = source
    service.supervisor.public_key = lambda: 'fixture-key'
    app = SimpleNamespace(extensions={'fleet': {'services': {'sessions': service.sessions,
        'supervisor': service.supervisor}, 'repositories': {}}}, config={})
    wire_runtime_input(app, SimpleNamespace(native_input_enabled=True,
        codex_app_server_input_enabled=True), service.repository)
    actual = app.extensions['fleet']['services']['runtime_input']
    assert actual.capability('owner', SID)['available'] is False
    assert calls == []
