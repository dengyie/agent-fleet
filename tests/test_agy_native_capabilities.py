"""Uploading native AGY history never creates a model-request control path."""
import pytest

from hub.domain.session_access import project_session_access
from tests.test_agy_native_history import _events, _native, _post
from tests.test_review_node_sync import _cfg, _client
from tools.session.agy_archive import sync_agy


@pytest.mark.parametrize('status', [2, 3], ids=['active', 'finished'])
@pytest.mark.parametrize('task', [None, {'provider_account_id': 'pa_' + '1' * 32}],
                         ids=['default-account', 'selected-account'])
def test_native_archive_stays_read_only_with_all_control_actions_enabled(tmp_path, status, task):
    """SQLite -> spool -> Hub -> authority projection, including live history."""
    path = _native(tmp_path, rows=[(14, 'native user', 3, None),
                                   (15, 'native reply', status, None)])
    cfg, client = _cfg(tmp_path), _client(tmp_path)
    sync_agy(cfg, path, _post(client), task=task)
    _assert_read_only_projection(client)


def _assert_read_only_projection(client):
    listed, events = _events(client)
    repository = client.application.extensions['fleet']['services']['sessions'].session_repo
    row = repository.get_session(listed['session_id'])
    row['capabilities'] = repository.get_capabilities(listed['session_id'])

    # Enable every relevant server action explicitly: disabled Hub controls
    # must not be what makes this archive appear read-only in the test.
    projected = project_session_access(row, None,
        {'append_user_turn', 'answer_native_request', 'configure_model',
         'pause_session', 'resume_session', 'stop_session'}, adoption_available=True)

    assert projected['managed'] is False
    assert row.get('runtime_protocol') != 'acp'
    assert not {'native_resume', 'interactive_questions', 'model_takeover'} & set(row['capabilities'])
    assert not any(event['payload'].get('native_resume') or
                   event['payload'].get('interactive_questions') or
                   event['payload'].get('model_takeover') for event in events)
    assert projected['allowed_actions'] == []
    assert projected['message_delivery'] == {
        'available': False, 'reason': 'native_resume_unsupported', 'mechanism': 'unavailable'}
    assert 'append_user_turn' not in listed['allowed_actions']
    assert 'answer_native_request' not in listed['allowed_actions']


@pytest.mark.parametrize('status', [2, 3], ids=['active', 'finished'])
def test_scoped_recovery_without_source_retains_read_only_authority(tmp_path, status):
    """A lost upload receipt and later replay cannot promote history to ACP."""
    from tests.test_agf_agy_sync import _account, _history, _worker
    from tools.interactive.agy_sync import archive_config, replay_registered
    from tools.session.runner_capture import replay_pending

    cfg, _, profile = _account(tmp_path)
    path = _history(tmp_path / 'native', profile, rows=[
        (14, 'native user', 3, None), (15, 'native reply', status, None)])
    client = _client(tmp_path)

    def lost_receipt(config, url, body):
        _post(client)(config, url, body)
        return 0, {}

    worker = _worker(cfg, profile, send=lost_receipt)
    worker.scan_once()
    assert worker.last_error == 'sync_pending'
    assert list((archive_config(cfg).cache_dir / 'conversations').glob('runner_*.json'))
    _assert_read_only_projection(client)
    original_events = _events(client)[1]
    # Preserve the fixture while making the original native source absent.
    # Recovery must use the durable scoped spool rather than reading SQLite.
    path.rename(path.with_suffix('.retained'))
    legacy_posts = []
    replay_pending(cfg, lambda *args: legacy_posts.append(args) or (200, {}))
    assert legacy_posts == []
    assert replay_registered(cfg, _post(client)) is True
    assert _events(client)[1] == original_events
    _assert_read_only_projection(client)
