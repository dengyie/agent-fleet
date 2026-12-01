from dataclasses import replace

import pytest

from fleet_core.prompt_queue import QueueError, parse_mutation, parse_submission
from hub.domain.prompt_queue import completion_evidence, queue_scope


def test_queue_text_uses_existing_boundary():
    assert parse_submission({'client_token': 'q-1', 'text': '中' * 2000}).text == '中' * 2000
    with pytest.raises(QueueError, match='invalid_message'):
        parse_submission({'client_token': 'q-2', 'text': '中' * 2001})


@pytest.mark.parametrize('extra', ['native_id', 'cwd', 'target_digest'])
def test_queue_rejects_target_fields(extra):
    with pytest.raises(QueueError):
        parse_submission({'client_token': 'q-1', 'text': 'continue', extra: 'forged'})


@pytest.mark.parametrize('revision', ['01', 1, '-1', '1.0', '', '0'])
def test_revision_is_canonical_decimal_string(revision):
    with pytest.raises(QueueError):
        parse_mutation({'request_id': 'm-1', 'expected_revision': revision,
                        'action': {'type': 'cancel', 'item_id': 'pqi_one'}})


def trusted_row(**changes):
    return {'session_id': 'runner_one', 'machine_id': 'm1', 'attempt_id': 'a1',
            'managed': True, 'agent_family': 'codex', 'native_identity_state': 'verified',
            'capabilities': ['native_resume', 'queued_followup_v1'],
            'current_state': 'running', **changes}


def test_busy_scope_accepts_but_never_derives_client_target():
    scope = queue_scope(trusted_row(), actor='owner', can_read=True, can_control=True)
    assert scope.can_enqueue and len(scope.target_digest) == 64
    assert scope.reason_code == 'session_busy'
    assert not queue_scope(trusted_row(native_identity_state='missing'), actor='owner',
                           can_read=True, can_control=True).can_enqueue


@pytest.mark.parametrize('changes', [
    {'launch_origin': 'agf'}, {'session_id': 'adopt_one'},
    {'capabilities': ['native_resume']}, {'managed': False},
    {'capabilities': ['native_resume', 'queued_followup_v1', 'desktop_bridge']},
    {'attempt_id': ''},
])
def test_scope_excludes_unproven_runtime(changes):
    assert not queue_scope(trusted_row(**changes), actor='owner', can_read=True,
                           can_control=True).can_enqueue


def test_completion_requires_original_command_and_end_result():
    row = trusted_row(current_state='completed', process_group_id='pg1', native_binding_revision='b'*64, node_boot_id='boot1')
    command = {'command_id': 'c1', 'session_id': 'runner_one', 'attempt_id': 'a1',
               'machine_id': 'm1', 'receipt_status': 'succeeded', 'receipt_reason': 'appended', 'status': 'succeeded'}
    evidence = completion_evidence(row, command, fresh=True, target_digest='a' * 64)
    assert evidence.execution != 'succeeded'
    result = {'command_id': 'c1', 'session_id': 'runner_one', 'execution_state': 'succeeded',
              'finished_at': '2026-12-01T00:00:00Z'}
    assert completion_evidence(row, command, result, fresh=True,
                               target_digest='a' * 64).execution != 'succeeded'
    result['completion'] = {'version': 1, 'machine_id': 'm1', 'attempt_id': 'a1',
                            'process_group_id': 'pg1', 'native_binding_revision': 'b'*64,
                            'node_boot_id': 'boot1', 'end_observed': True}
    assert completion_evidence(row, command, result, fresh=True,
                               target_digest='a' * 64).execution == 'succeeded'
    assert completion_evidence(row, command, {**result, 'command_id': 'other'}, fresh=True,
                               target_digest='a' * 64).execution != 'succeeded'
    assert completion_evidence(row, command, result, fresh=False,
                               target_digest='a' * 64).execution != 'succeeded'


@pytest.mark.parametrize('field,value', [
    ('version', True), ('version', 2), ('end_observed', False),
    ('machine_id', 'm2'), ('attempt_id', 'a2'), ('process_group_id', 'pg2'),
    ('native_binding_revision', 'c'*64), ('node_boot_id', 'old_boot'),
])
def test_each_completion_identity_fact_must_match_current_trusted_record(field, value):
    row = trusted_row(current_state='completed', process_group_id='pg1',
                      native_binding_revision='b'*64, node_boot_id='boot1')
    command = {'command_id':'c1','session_id':'runner_one','attempt_id':'a1','machine_id':'m1',
               'receipt_status':'succeeded','receipt_reason':'appended'}
    completion = {'version':1,'machine_id':'m1','attempt_id':'a1','process_group_id':'pg1',
                  'native_binding_revision':'b'*64,'node_boot_id':'boot1','end_observed':True}
    result = {'command_id':'c1','session_id':'runner_one','execution_state':'succeeded',
              'finished_at':'2026-12-01T00:00:00Z','completion':{**completion,field:value}}
    assert completion_evidence(row,command,result,fresh=True).execution != 'succeeded'


def test_unknown_runtime_is_never_projected_to_idle():
    assert completion_evidence(trusted_row(current_state='unknown'), fresh=True).execution == 'unknown'


def test_accepted_receipt_is_not_execution_evidence():
    row=trusted_row(current_state='completed')
    command={'command_id':'c1','session_id':row['session_id'],'attempt_id':row['attempt_id'],
             'machine_id':'m1','receipt_status':'accepted','status':'accepted'}
    evidence=completion_evidence(row,command,fresh=True)
    assert evidence.execution=='unknown' and evidence.reason_code=='command_pending'
    command['receipt_status']='executing'
    assert completion_evidence(row,command,fresh=True).execution=='running'
