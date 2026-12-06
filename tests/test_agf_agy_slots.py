"""Stable menu references and crash-safe creation without native credentials."""
import json
import os

import pytest

from tools.agf_agy_slots import AccountSlots
from tools.provider_accounts_cli import AccountCliError


def row(number):
    return {'account_id': 'pa_' + f'{number:032x}', 'machine': 'mac', 'name': f'Account {number}',
            'state': 'signed_out', 'enabled': True}


def test_numbers_survive_hub_reordering_new_ids_and_temporarily_missing_accounts(tmp_path):
    store = AccountSlots('https://fleet.test', 'owner', 'mac', tmp_path / 'slots')
    first = store.bind_rows([row(30), row(20)])
    assert [r['account_number'] for r in first] == [1, 2]
    result = store.bind_rows([row(10), row(20), row(30)])
    assert [(r['account_id'], r['account_number']) for r in result] == [
        (row(30)['account_id'], 1), (row(20)['account_id'], 2), (row(10)['account_id'], 3)]
    assert store.bind_rows([row(10)])[0]['account_number'] == 3
    with store.locked():
        assert store.read()['slots'][0] == {'account_id': row(30)['account_id']}


def test_scope_changes_do_not_reuse_other_user_hub_or_machine_numbers(tmp_path):
    first = AccountSlots('https://fleet.test', 'one', 'mac', tmp_path / 'slots')
    first.bind_rows([row(1), row(2)])
    for scope in [('https://other.test', 'one', 'mac'), ('https://fleet.test', 'two', 'mac'),
                  ('https://fleet.test', 'one', 'win')]:
        store = AccountSlots(*scope, root=tmp_path / 'slots')
        assert store.bind_rows([row(2)])[0]['account_number'] == 1
        assert store.name != first.name


def test_pending_creation_does_not_assign_its_unknown_response_to_a_different_slot(tmp_path):
    store = AccountSlots('https://fleet.test', 'owner', 'mac', tmp_path / 'slots')
    store.bind_rows([row(1)])
    with store.locked():
        value = store.read()
        value['slots'][9] = {'name': 'AGY 账号 10', 'token': 'original-create-token'}
        store.write(value)
    result = store.bind_rows([row(1), row(2)])
    assert result[0]['account_number'] == 1 and result[1]['account_number'] is None
    with store.locked():
        value = store.read()
        assert value['slots'][1] is None and value['slots'][9]['token'] == 'original-create-token'


def test_legacy_directories_larger_than_ten_remain_accessible(tmp_path):
    store = AccountSlots('https://fleet.test', 'owner', 'mac', tmp_path / 'slots')
    result = store.bind_rows([row(i) for i in range(1, 13)])
    assert [item['account_number'] for item in result] == list(range(1, 13))


@pytest.mark.parametrize('corruption', ['duplicate', 'scope', 'schema', 'token', 'oversize'])
def test_invalid_saved_mapping_fails_closed_without_rebinding(tmp_path, corruption):
    store = AccountSlots('https://fleet.test', 'owner', 'mac', tmp_path / 'slots')
    store.bind_rows([row(1)])
    target = store.root / store.name
    value = json.loads(target.read_text(encoding='utf-8'))
    if corruption == 'duplicate':
        value['slots'][1] = value['slots'][0]
    elif corruption == 'scope':
        value['scope'][1] = 'other-owner'
    elif corruption == 'schema':
        value['schema'] = True
    elif corruption == 'token':
        value['slots'][1] = {'name': 'pending', 'token': 'bad token'}
    else:
        value['slots'] = [None] * 201
    target.write_text(json.dumps(value), encoding='utf-8')
    before = target.read_bytes()
    with pytest.raises(AccountCliError, match='account_slots_store_invalid'):
        store.bind_rows([row(2)])
    assert target.read_bytes() == before


@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink path policy')
def test_symlink_slot_directory_is_rejected(tmp_path):
    target = tmp_path / 'actual'
    target.mkdir(mode=0o700)
    alias = tmp_path / 'alias'
    alias.symlink_to(target, target_is_directory=True)
    with pytest.raises(AccountCliError, match='account_slots_store_unsafe'):
        AccountSlots('https://fleet.test', 'owner', 'mac', alias).bind_rows([row(1)])
    assert not list(target.iterdir())
