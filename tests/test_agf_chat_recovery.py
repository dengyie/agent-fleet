"""Private, bounded recovery references; never prompt or credential storage."""
import json
import os

import pytest

from tools.provider_accounts_cli import AccountCliError


def store(tmp_path, owner='operator'):
    from tools.agf_chat_store import ChatStore
    return ChatStore('https://fleet.example.test', owner, root=tmp_path.resolve() / 'private')


def record(index=0):
    from tools.agf_chat_store import ChatRecord
    return ChatRecord(record_id='chat_' + f'{index:032x}', machine='mac', project='project',
                      account_id='pa_' + 'a' * 32)


def test_recovery_is_scoped_private_and_optimistically_locked(tmp_path):
    a = store(tmp_path)
    first = a.save(record(), expected_revision=None)
    assert first.revision == 1
    assert a.load(first.record_id) == first
    assert store(tmp_path, 'other').list() == []
    second = a.save(first, expected_revision=first.revision)
    with pytest.raises(AccountCliError, match='chat_record_changed'):
        a.save(first, expected_revision=first.revision)
    assert a.load(first.record_id) == second
    if os.name != 'nt':
        assert (a.root / a.name).stat().st_mode & 0o777 == 0o600


def test_pending_records_cannot_be_pruned_or_replaced(tmp_path):
    from dataclasses import replace
    a = store(tmp_path)
    for index in range(100):
        a.save(replace(record(index), phase='unknown', pending={
            'kind': 'task', 'token': f'agf-{index}', 'digest': 'a' * 64}), expected_revision=None)
    with pytest.raises(AccountCliError, match='chat_store_full'):
        a.save(record(101), expected_revision=None)
    assert len(a.list()) == 100
    assert (a.root / a.name).stat().st_size <= 65536


def test_only_completed_metadata_may_be_evicted(tmp_path):
    from dataclasses import replace
    a = store(tmp_path)
    for index in range(100):
        a.save(replace(record(index), phase='closed'), expected_revision=None)
    newest = a.save(record(101), expected_revision=None)
    assert len(a.list()) == 100
    assert a.load(newest.record_id) == newest


def test_recovery_rejects_extra_data_and_binding_changes(tmp_path):
    from dataclasses import replace
    a = store(tmp_path)
    first = a.save(record(), expected_revision=None)
    with pytest.raises(AccountCliError, match='chat_binding_changed'):
        a.save(replace(first, account_id=None), expected_revision=first.revision)
    path = a.root / a.name
    value = json.loads(path.read_text())
    value['records'][0]['credentials'] = 'should-never-be-read'
    path.write_text(json.dumps(value), encoding='utf-8')
    with pytest.raises(AccountCliError, match='chat_store_invalid'):
        a.list()


def test_recovery_rejects_symlink_and_oversize(tmp_path):
    a = store(tmp_path)
    a.save(record(), expected_revision=None)
    path = a.root / a.name
    path.write_bytes(b'x' * 65537)
    with pytest.raises(AccountCliError, match='chat_store_invalid'):
        a.list()
    if os.name != 'nt':
        other = tmp_path / 'other'
        path.rename(other)
        path.symlink_to(other)
        with pytest.raises(AccountCliError, match='chat_store_unsafe'):
            a.list()


@pytest.mark.skipif(os.name == 'nt', reason='POSIX no-follow directory creation')
def test_store_does_not_create_directories_through_symlink(tmp_path):
    from tools.agf_chat_store import ChatStore
    outside = tmp_path / 'outside'
    outside.mkdir()
    link = tmp_path / 'redirect'
    link.symlink_to(outside, target_is_directory=True)
    a = ChatStore('https://fleet.example.test', 'operator', root=link / 'nested')
    with pytest.raises(AccountCliError, match='chat_store_unsafe'):
        a.save(record(), expected_revision=None)
    assert not (outside / 'nested').exists()


@pytest.mark.parametrize('invalid', [None, 'account', 'attempt', 'cwd', 'symlink', 'legacy'])
def test_local_worktree_binding_rejects_changed_or_unverified_capture(tmp_path, invalid):
    from dataclasses import replace
    import yaml
    from tools.agf_agy_chat import local_cwd
    from tools.supervisor.model import ManagedSessionManifest
    from tests.test_agf_chat_interactions import SID, TASK, session
    if invalid == 'symlink' and os.name == 'nt':
        pytest.skip('POSIX symlink fixture')
    root = tmp_path.resolve()
    project = root / 'project'
    project.mkdir()
    cwd = root / 'project.fleet-worktrees' / TASK
    cwd.mkdir(parents=True)
    manifests = root / 'supervisor'
    manifests.mkdir()
    captures = root / 'cache' / 'conversations'
    captures.mkdir(parents=True)
    cfg = root / 'runner.yaml'
    cfg.write_text(yaml.safe_dump({'machine': 'mac', 'hub': 'https://fleet.example.test',
        'projects': {'project': {'path': str(project)}}, 'cache_dir': str(captures.parent),
        'supervisor': {'manifest_dir': str(manifests)}}), encoding='utf-8')
    row = replace(record(), task_id=TASK, session_id=SID)
    manifest = ManagedSessionManifest(SID, 'mac', 'group', agent='agy', attempt_id='attempt-1',
        capability_manifest={'provider_account_id': row.account_id})
    capture = {'task_id': TASK, 'project': 'project', 'attempt_id': 'attempt-1', 'execution_cwd': str(cwd)}
    if invalid == 'account':
        manifest.capability_manifest['provider_account_id'] = 'pa_' + 'b' * 32
    elif invalid == 'attempt':
        capture['attempt_id'] = 'other'
    elif invalid == 'cwd':
        capture['execution_cwd'] = str(project)
    elif invalid == 'legacy':
        capture.pop('execution_cwd')
    elif invalid == 'symlink':
        actual = cwd.with_name('moved')
        cwd.rename(actual)
        cwd.symlink_to(actual, target_is_directory=True)
    (manifests / (SID + '.json')).write_text(manifest.to_json(), encoding='utf-8')
    path = captures / (SID + '.json')
    path.write_text(json.dumps(capture), encoding='utf-8')
    path.chmod(0o600)
    if invalid is None:
        assert local_cwd(cfg, 'https://fleet.example.test', row, session()) == str(cwd)
    else:
        with pytest.raises(AccountCliError, match='chat_worktree_unverified'):
            local_cwd(cfg, 'https://fleet.example.test', row, session())
