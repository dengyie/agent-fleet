"""Installed Chrome -> production HTTP/SQLite -> local MuseClient boundary."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest
from flask import jsonify

from tests.test_workbench_muse_composition import OWNER
from tests.test_workbench_muse_integration import start_production

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = '''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/assets/styles/app.css"><title>Production Muse acceptance</title>
</head><body><main class="console-content"><h1>Agent 工作台</h1><div id="target"></div></main></body></html>'''


@pytest.mark.parametrize('width', [1440, 390])
def test_production_chrome_lost_response_remount_proof_and_late_identity_fence(tmp_path, width):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome production acceptance')
    harness = start_production(tmp_path / 'production', frontend_dir=ROOT / 'frontend', workbench_enabled=True)
    try:
        # This document only supplies a mount target. All assets and every API
        # response come from the production create_app composition below.
        harness.app.add_url_rule('/__workbench_muse_production__', view_func=lambda: DOCUMENT)
        account = harness.accounts()['accounts'][0]['account_ref']
        refreshed = harness.refresh(account, 'production-browser-refresh')
        assert refreshed.status_code == 200
        refs = {row['display_name']: row['ref'] for row in refreshed.json['catalog']['items']}
        evidence = Path(os.environ.get('FLEET_WORKBENCH_MUSE_PRODUCTION_EVIDENCE', tmp_path / 'evidence')) / str(width)
        evidence.mkdir(parents=True, exist_ok=True)
        arguments = {'main': refs['Local main'], 'side': refs['Local side'], 'owner': OWNER, 'width': width}
        result = subprocess.run(
            ['node', str(ROOT / 'tests/fixtures/frontend/workbench_muse_production_browser.cjs'),
             harness.base_url, json.dumps(arguments)], cwd=ROOT,
            env=dict(os.environ, FLEET_WORKBENCH_MUSE_PRODUCTION_EVIDENCE=str(evidence)),
            capture_output=True, text=True, timeout=120, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        browser = json.loads((evidence / 'browser-result.json').read_text(encoding='utf-8'))
        body, receipt = browser['message_body'], browser['recovered_receipt']
        expected_token = hashlib.sha256(body['request_id'].encode('utf-8')).hexdigest()
        canonical = json.dumps({'schema_version': 1, 'ref': refs['Local main']['id'],
            'protocol': 'muse_send_v1', 'request_id': body['request_id'], 'payload': {'text': body['text']}},
            sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        expected_payload = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
        assert receipt['token_digest'] == expected_token
        assert receipt['proof'] == {'algorithm': 'sha256-workbench-muse-operation-v1', 'digest': expected_payload}
        assert receipt['state'] == receipt['recovery_state'] == 'confirmed'
        assert harness.response_committed.is_set()
        assert harness.committed_response_status == ['200 OK']
        source_writes = [row for row in harness.source.calls if row['method'] == 'POST']
        assert [(row['method'], row['path']) for row in source_writes] == [('POST', '/chat/stream')]
        assert len(harness.source.post_results) == 1
        action, source_body = harness.source.post_results[0]
        assert action == 'send'
        assert source_body['session_id'] == 'native-main'
        assert source_body['message'] == body['text']
        assert source_body['capabilities'] == ['chat_cancel', 'delta_stream']
        with sqlite3.connect(harness.root / 'state/muse/muse.db') as connection:
            proofs = connection.execute('SELECT protocol,token_digest,payload_digest,source_request_id '
                'FROM workbench_muse_receipt_bindings').fetchall()
            assert len(proofs) == 1
            assert proofs[0][:3] == ('muse_send_v1', expected_token, expected_payload)
            source_receipts = connection.execute('SELECT action,state FROM receipts WHERE request_id=?',
                                                 (proofs[0][3],)).fetchall()
            assert source_receipts == [('send', 'confirmed')]
        facts = {'passed': True, 'width': width, 'browser_business_posts': browser['business_posts'],
            'source_business_posts': len(source_writes), 'committed_response_status': harness.committed_response_status,
            'private_proof_count': len(proofs), 'source_receipts': source_receipts,
            'independent_token_digest': expected_token, 'independent_payload_digest': expected_payload,
            'remount_receipt_method': 'GET', 'late_identity_fence': browser['late_identity_fence']}
        (evidence / 'production-result.json').write_text(json.dumps(facts, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    finally:
        harness.close()


@pytest.mark.parametrize('width', [1440, 390])
def test_production_chrome_same_native_id_accounts_and_reimport_reject_stale_cache(tmp_path, width):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome production acceptance')
    harness = start_production(tmp_path / 'production', frontend_dir=ROOT / 'frontend', workbench_enabled=True)
    try:
        clock = [time.time()]
        harness.app.extensions['fleet']['services']['workbench_muse'].repository.clock = lambda: clock[0]

        class AccountSource:
            """Both source accounts expose the same IDs but distinct histories."""
            def __init__(self, cookies):
                secret = next(row['value'] for row in cookies if row['name'] == 'hatch_sess')
                self.marker = {'fixture-secret-a': 'Source A original private history',
                    'fixture-secret-b': 'Source B independent private history',
                    'fixture-secret-a-reimport': 'Source A reimported new history'}[secret]

            def request(self, method, path, params=None, **options):
                result = harness.source.request(method, path, params, **options)
                if method == 'GET' and path == '/chat/history':
                    result['chat_events'][0]['display_text'] = self.marker
                return result

        harness.muse.client_factory = AccountSource
        harness.app.add_url_rule('/__workbench_muse_production__', view_func=lambda: DOCUMENT)

        def reimport_fixture_account():
            # This local control endpoint invokes the original import service
            # (including its account-change lease). It is never a W5 API DTO.
            harness.muse.import_login(OWNER, [{'name': 'hatch_sess', 'value': 'fixture-secret-a-reimport',
                'domain': 'muse.ai'}], 'a', 'Local A reimported')
            # Advance only the catalog repository's injected clock past its
            # documented 30s cooldown; the test does not wait 31 wall seconds.
            clock[0] += 31
            return jsonify({'reimported': True})

        harness.app.add_url_rule('/__workbench_muse_production_reimport__',
            view_func=reimport_fixture_account, methods=['POST'])
        accounts = {row['label']: row['account_ref'] for row in harness.accounts()['accounts']}
        refs = {}
        for name, account in accounts.items():
            refreshed = harness.refresh(account, 'isolation-refresh-' + name[-1])
            assert refreshed.status_code == 200
            refs[name] = next(row['ref'] for row in refreshed.json['catalog']['items']
                              if row['display_name'] == 'Local main')
        assert refs['Local A'] != refs['Local B']
        evidence = Path(os.environ.get('FLEET_WORKBENCH_MUSE_PRODUCTION_EVIDENCE', tmp_path / 'evidence')) / ('accounts-' + str(width))
        evidence.mkdir(parents=True, exist_ok=True)
        arguments = {'scenario': 'account-isolation', 'main': refs['Local A'], 'other': refs['Local B'],
            'account_a': accounts['Local A'], 'account_b': accounts['Local B'], 'owner': OWNER, 'width': width}
        result = subprocess.run(
            ['node', str(ROOT / 'tests/fixtures/frontend/workbench_muse_production_browser.cjs'),
             harness.base_url, json.dumps(arguments)], cwd=ROOT,
            env=dict(os.environ, FLEET_WORKBENCH_MUSE_PRODUCTION_EVIDENCE=str(evidence)),
            capture_output=True, text=True, timeout=120, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        browser = json.loads((evidence / 'account-browser-result.json').read_text(encoding='utf-8'))
        assert browser['new_account_ref'] != accounts['Local A']
        assert len({refs['Local A']['id'], refs['Local B']['id'], browser['new_session_ref']}) == 3
        assert browser['old_catalog_status'] == browser['old_open_status'] == browser['old_history_status'] == 409
        assert browser['late_old_history_hidden'] and browser['drafts_isolated']
        assert browser['new_revision_draft_empty'] and browser['old_ref_draft_preserved']
        assert not harness.source.post_results
        assert not [row for row in harness.source.calls if row['method'] == 'POST']
        platform = harness.app.extensions['fleet']['config'].platform_db
        with sqlite3.connect(platform) as connection:
            bindings = connection.execute('SELECT account_id,connection_revision,binding_id '
                "FROM workbench_muse_bindings WHERE upstream_session_id='native-main' ORDER BY account_id,connection_revision").fetchall()
        assert [(row[0], str(row[1])) for row in bindings] == [('a', '1'), ('a', '2'), ('b', '1')]
        assert len({row[2] for row in bindings}) == 3
        facts = {'passed': True, 'width': width, 'same_upstream_id': True,
            'immutable_account_revision_bindings': 3, 'source_business_posts': 0,
            'original_account_revision': '1', 'reimported_account_revision': '2',
            'late_old_history_hidden': True, 'drafts_isolated': True,
            'old_refs_rejected': True, 'new_revision_draft_empty': True,
            'old_ref_draft_preserved': True, 'public_raw_identity_or_cookie_leaks': False}
        facts['catalog_cooldown_simulated_seconds'] = 31
        (evidence / 'account-production-result.json').write_text(json.dumps(facts, indent=2) + '\n', encoding='utf-8')
    finally:
        harness.close()
