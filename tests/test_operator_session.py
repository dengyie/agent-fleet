"""Session validation is independent of task/platform availability."""
import re

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig


def test_session_requires_verified_operator_even_without_feature_gates(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path, tasks_enabled=False, platform_enabled=False))
    client = app.test_client()
    assert client.get('/api/operator/session').status_code == 401
    assert client.get('/api/operator/session', headers={'X-Access-Token': 'unverified'}).status_code == 401
    response = client.get('/api/operator/session', headers={'Cf-Access-Authenticated-User-Email': 'operator@example.test'})
    assert response.status_code == 200
    assert response.json['authenticated'] is True
    assert set(response.json) == {'authenticated', 'auth_context'}
    assert re.fullmatch(r'oc1_[a-f0-9]{64}', response.json['auth_context'])
    assert 'no-store' in response.headers['Cache-Control']


@pytest.mark.parametrize('header', ['X-Runner-Credential', 'X-Agent-Fleet-Token', 'X-Supervisor-Credential', 'X-Platform-Node-Credential'])
def test_foreign_credentials_cannot_validate_operator_session(tmp_path, header):
    app = create_app(FleetConfig.from_root(tmp_path, dev_operator='operator@example.test'))
    client = app.test_client()
    assert client.get('/api/operator/session').status_code == 200
    assert client.get('/api/operator/session', headers={header: 'foreign'}).status_code == 401


def test_edge_context_is_short_lived_opaque_and_changes_with_real_actor(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path))
    client = app.test_client()
    headers = {'Cf-Access-Authenticated-User-Email': 'a@example.test'}
    first = client.get('/api/operator/session', headers=headers)
    nonce = client.get_cookie('fleet_identity_context').value
    assert re.fullmatch(r'[A-Za-z0-9_-]{43}', nonce)
    cookie = first.headers['Set-Cookie']
    assert 'HttpOnly' in cookie and 'SameSite=Lax' in cookie and 'Path=/' in cookie
    assert 'Max-Age=43200' in cookie and 'Domain=' not in cookie
    assert 'a@example.test' not in first.get_data(as_text=True)
    again = client.get('/api/operator/session', headers=headers)
    assert first.json == again.json
    assert 'Set-Cookie' not in again.headers
    second = client.get('/api/operator/session', headers={
        'Cf-Access-Authenticated-User-Email': 'b@example.test'})
    assert second.json['auth_context'] != first.json['auth_context']
    assert client.get_cookie('fleet_identity_context').value == nonce
    other_browser = app.test_client().get('/api/operator/session', headers=headers)
    assert other_browser.json['auth_context'] != first.json['auth_context']
    # The client-controlled nonce is only an isolation hint: possessing or
    # forging it cannot authenticate a request or select its operator actor.
    assert client.get('/api/operator/session').status_code == 401


@pytest.mark.parametrize('nonce', ['', 'x', 'a' * 44, '<script>', 'a' * 1000])
def test_edge_context_replaces_malformed_nonce_without_exposing_actor(tmp_path, nonce):
    app = create_app(FleetConfig.from_root(tmp_path, dev_operator='private@example.test'))
    client = app.test_client()
    client.set_cookie('fleet_identity_context', nonce)
    result = client.get('/api/operator/session')
    assert result.status_code == 200
    assert re.fullmatch(r'[A-Za-z0-9_-]{43}', client.get_cookie('fleet_identity_context').value)
    assert 'private@example.test' not in result.get_data(as_text=True)


def test_tls_edge_context_uses_host_only_secure_cookie(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path, dev_operator='private@example.test'))
    response = app.test_client().get('/api/operator/session', base_url='https://fleet.example.test')
    cookie = response.headers['Set-Cookie']
    assert cookie.startswith('__Host-fleet_identity_context=')
    assert 'Secure' in cookie and 'HttpOnly' in cookie and 'Path=/' in cookie
    assert 'Domain=' not in cookie
