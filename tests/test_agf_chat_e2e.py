"""Chat -> real Flask/SQLite -> signed control -> isolated ACP processes."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from fleet_core.control import generate_ed25519_keypair
from hub.bootstrap import create_app
from support.hub_env import HubStores
from tools.agf_agy_chat import ChatController, local_cwd
from tools.agf_chat_store import ChatRecord, ChatStore
from tools.provider_accounts_cli import AccountCliError
from tools.providers.agy_accounts import AgyAccounts
from tools.runner_config import RunnerConfig
from tools.runner_dispatch import RunnerDispatch
from tools.supervisor.continuation_capture import ContinuationCapture
from tools.supervisor.control_client import ControlClient, NonceStore
from tools.supervisor.execution_capacity import ExecutionCapacity
from tools.supervisor.supervisor import Supervisor
from tests.test_provider_account_binding import load_runner


@pytest.mark.skipif(os.name == 'nt', reason='Hub store needs POSIX; native node suites run on Windows')
@pytest.mark.parametrize('both_continuations', [False, True])
def test_two_accounts_first_turn_continuation_approval_cancel_and_recovery(tmp_path, monkeypatch, both_continuations):
    project = tmp_path / 'project'
    project.mkdir()
    subprocess.run(['git', 'init', str(project)], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(project), '-c', 'user.name=Fixture', '-c',
        'user.email=fixture@example.test', 'commit', '--allow-empty', '-m', 'fixture'], check=True, capture_output=True)
    owner, machine, origin = 'owner@example.test', 'fixture', 'https://fixture.invalid'
    private, public = generate_ed25519_keypair()
    stores = HubStores(tmp_path / 'hub')
    app = create_app(stores.config(dev_operator=owner, supervisor_enabled=True,
        supervisor_signing_raw=private, session_encryption_raw=b'k' * 32,
        session_repositories_enabled=True, adoption_repositories_enabled=True, append_user_turn_enabled=True,
        supervisor_credentials={machine: 'control'}, runner_credentials={machine: 'runner'},
        project_whitelist={machine: ['project']}))
    services = app.extensions['fleet']['services']
    services['observe'].ingest({'machine': machine, 'reachable': True,
        'agents': {'agy': {'installed': True, 'provider_accounts': {'schema_version': 1}}}})
    cfg = RunnerConfig(hub=origin, machine=machine, credential='runner', runner_id='fixture',
        projects={'project': project}, agents={'agy': {'command': [sys.executable,
            str(Path(__file__).parent / 'fixtures/providers/agy_account_peer.py')], 'timeout_s': 20}},
        supervisor_enabled=True, supervisor_manifest_dir=tmp_path / 'supervisor',
        cache_dir=tmp_path / 'cache', max_parallel_turns=2, heartbeat_interval_s=1)
    import yaml
    config = tmp_path / 'runner.yaml'
    config.write_text(yaml.safe_dump({'hub': origin, 'machine': machine,
        'projects': {'project': {'path': str(project)}}, 'cache_dir': str(cfg.cache_dir),
        'supervisor': {'enabled': True, 'manifest_dir': str(cfg.supervisor_manifest_dir)}}), encoding='utf-8')
    native = AgyAccounts(cfg.supervisor_manifest_dir / 'provider-accounts')
    identifiers = []
    for number in (1, 2):
        created = services['provider_accounts'].create(machine, {'name': str(number), 'client_token': f'create-{number}'}, owner)
        identifier = created['account']['account_id']
        services['supervisor'].poll(machine)
        services['provider_accounts'].report(machine, {**{key: created['operation'][key]
            for key in ('account_id', 'command_id', 'revision')}, 'state': 'signed_out'})
        logged = services['provider_accounts'].operate(identifier, {'operation': 'login', 'client_token': f'login-{number}'}, owner)
        services['supervisor'].poll(machine)
        services['provider_accounts'].report(machine, {**{key: logged['operation'][key]
            for key in ('account_id', 'command_id', 'revision')}, 'state': 'ready'})
        digest = hashlib.sha256(owner.encode()).hexdigest()
        native.apply(identifier, 'create', 1, owner_digest=digest)
        native.apply(identifier, 'login', 2, owner_digest=digest)
        native.set_state(identifier, 2, 'ready')
        (native.profile(identifier) / 'fixture-credential.json').write_text('fixture', encoding='utf-8')
        identifiers.append(identifier)

    def post(config, path, body, **kwargs):
        with app.test_client() as client:
            response = client.post(path, json=body, headers={'X-Runner-Credential': machine + ':runner'})
            return response.status_code, response.json

    runner = load_runner()
    monkeypatch.setattr(runner, 'post_json', post)
    monkeypatch.setattr('tools.supervisor.continuation_capture.post', post)
    supervisor = Supervisor(cfg.supervisor_manifest_dir, machine)
    continuation = ContinuationCapture(cfg, supervisor)
    capacity = ExecutionCapacity(cfg.supervisor_manifest_dir / 'execution-capacity', 2,
                                 is_finished=supervisor.execution_finished)

    def transport(path, body, headers):
        with app.test_client() as client:
            response = client.post(path, json=body, headers=headers)
            return response.status_code, response.json

    control = ControlClient(hub_url=origin, machine_id=machine, credential='control', hub_public_key=public,
        public_supervisor=supervisor, nonce_store=NonceStore(tmp_path / 'nonces'), transport=transport,
        continuation=continuation, execution_capacity=capacity, async_turns=True)
    dispatcher = RunnerDispatch(cfg, runner.run_task_managed, post)
    dispatcher.observe_protocol({'execution_schema': 1})

    class Client:
        def __init__(self):
            self.origin = origin
            self.lose_response = False

        def request(self, path, body=None, **kwargs):
            with app.test_client() as client:
                response = (client.get(path) if body is None else client.post(path, json=body))
                if response.status_code not in {200, 201, 202}:
                    raise AccountCliError(response.json.get('error', 'unknown'), status=response.status_code)
                if body is not None and self.lose_response:
                    self.lose_response = False
                    raise AccountCliError('transport_unknown')
                return response.json

    cache = ChatStore(origin, owner, tmp_path.resolve() / 'chat')
    chats = [ChatController(Client(), cache, cache.save(ChatRecord('chat_' + f'{n:032x}', machine,
        'project', identifier), expected_revision=None), cwd_resolver=lambda row, session: local_cwd(config, origin, row, session))
        for n, identifier in enumerate(identifiers)]

    def launch_one():
        response = services['runner'].poll(machine, 'fixture', provider_accounts_schema=1,
                                           execution=dispatcher.poll_availability().to_wire())
        dispatcher.submit(response['task'])

    def until(callback, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            control.poll_once()
            dispatcher.reap()
            value = callback()
            if value:
                return value
            time.sleep(.03)
        pytest.fail('chat end-to-end deadline')

    def refresh(chat):
        update = chat.refresh()
        chat.ack_events(update)
        return update

    try:
        chats[0].client.lose_response = True
        with pytest.raises(AccountCliError, match='transport_unknown'):
            chats[0].send_text('first')
        chats[0].send_text('first')
        launch_one()
        until(lambda: refresh(chats[0]) and chats[0].record.phase == 'idle')
        first_sid = chats[0].record.session_id
        chats[1].send_text('first' if both_continuations else 'barrier')
        launch_one()
        if both_continuations:
            until(lambda: refresh(chats[1]) and chats[1].record.phase == 'idle')
            chats[1].send_text('barrier')
        until(lambda: (native.profile(identifiers[1]) / 'fixture-running.json').exists())
        chats[0].send_text('permission')
        question = until(lambda: refresh(chats[0]).question)
        assert capacity.snapshot()['active'] == 2
        assert question['options'][0]['label'] == '允许一次'
        assert chats[0].record.session_id == first_sid
        chats[0].answer(question, question['options'][0]['id'])
        until(lambda: refresh(chats[0]) and chats[0].record.phase == 'idle')
        assert not (native.profile(identifiers[1]) / 'fixture-answer.json').exists()
        assert json.loads((native.profile(identifiers[0]) / 'fixture-answer.json').read_text())['optionId'] == 'yes'
        refresh(chats[1])
        assert chats[0].binding.cwd != chats[1].binding.cwd
        chats[1].cancel()
        until(lambda: refresh(chats[1]) and chats[1].record.phase == 'closed')
        assert chats[0].record.phase == 'idle'
        resumed = ChatController(Client(), cache, cache.load(chats[0].record.record_id),
            cwd_resolver=lambda row, session: local_cwd(config, origin, row, session))
        resumed.client.lose_response = True
        with pytest.raises(AccountCliError, match='transport_unknown'):
            resumed.send_text('after reconnect')
        resumed.send_text('after reconnect')
        until(lambda: refresh(resumed) and resumed.record.phase == 'idle')
        assert resumed.record.session_id == first_sid
        assert len(services['tasks'].task_repo.list_tasks()) == 2
    finally:
        for identifier in identifiers:
            (native.profile(identifier) / 'fixture-release').write_text('release', encoding='utf-8')
        dispatcher.close()
        deadline = time.monotonic() + 10
        control.draining = True
        while control.active and time.monotonic() < deadline:
            control.poll_once()
            time.sleep(.03)
        control.close()
    assert capacity.snapshot()['active'] == 0
