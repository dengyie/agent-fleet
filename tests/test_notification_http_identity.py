"""Stale browser identities cannot enter notification reads or writers."""
import pytest

from tests.test_notification_http import BASE, DEVICE, OWNER, binding, enabled

ROUTES = [
    ('GET', 'capabilities'), ('GET', 'preferences'), ('GET', 'devices'),
    ('GET', 'operations?client_token=original'), ('POST', 'preferences'),
    ('POST', 'devices/' + DEVICE + '/bind'), ('POST', 'devices/' + DEVICE + '/revoke'),
]


@pytest.mark.parametrize(('method', 'suffix'), ROUTES)
@pytest.mark.parametrize('expected', [None, '', 'stale@example.test', OWNER + ',other@example.test'])
def test_missing_or_changed_expected_operator_fails_before_any_body_or_service(
        tmp_path, monkeypatch, method, suffix, expected):
    import hub.http.notification_routes as routes

    app = enabled(tmp_path)
    monkeypatch.setattr(routes, '_service', lambda: pytest.fail('service accessed'))
    monkeypatch.setattr(routes, '_body', lambda: pytest.fail('body accessed'))
    headers = {} if expected is None else {'X-Expected-Operator': expected}
    response = app.test_client().open(BASE + suffix, method=method, headers=headers,
        data='not JSON', content_type='application/json')
    assert response.status_code == 409
    assert response.json['error'] == 'notification_identity_changed'
    assert response.headers['Cache-Control'] == 'no-store'


def test_expected_operator_is_only_precondition_not_authority(tmp_path):
    app = enabled(tmp_path, dev_operator=None)
    response = app.test_client().get(BASE + 'devices', headers={'X-Expected-Operator': OWNER})
    assert response.status_code == 401


def test_cookie_switch_cannot_commit_old_owner_intent_under_new_owner(tmp_path):
    app = enabled(tmp_path, accounts={'enabled': True, 'origin': 'http://localhost', 'registration': 'open'})
    store, messages, sessions = app.extensions['accounts'], [], []
    for email in ('old@example.test', 'new@example.test'):
        store.issue_code(email, 'register', 'open', lambda *args: messages.append(args))
        store.complete_code(email, 'register', messages[-1][2], 'fixture-password-123!', registration='open')
        token, user = store.login(email, 'fixture-password-123!')
        sessions.append((token, user['id']))
    client = app.test_client()
    client.set_cookie('fleet_session', sessions[1][0])
    response = client.post(BASE + 'devices/' + DEVICE + '/bind', json=binding('stale-owner'),
        headers={'Origin': 'http://localhost', 'X-Expected-Operator': sessions[0][1]})
    assert response.status_code == 409
    assert response.json['error'] == 'notification_identity_changed'
    current = {'X-Expected-Operator': sessions[1][1]}
    assert client.get(BASE + 'devices', headers=current).json == {'devices': []}
    assert client.get(BASE + 'operations?client_token=stale-owner', headers=current).status_code == 404
