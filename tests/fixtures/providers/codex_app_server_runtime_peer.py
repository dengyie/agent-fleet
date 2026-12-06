"""Independent literal 0.160.0 runtime peer; no Fleet imports or model calls."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

THREAD = 'private-thread-1'
TURN = 'private-turn-1'


def read(log):
    raw = sys.stdin.buffer.readline((1 << 20) + 1)
    if not raw or len(raw) > 1 << 20 or not raw.endswith(b'\n'):
        raise SystemExit(21)
    row = json.loads(raw)
    with log.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    return row


def write(row):
    sys.stdout.buffer.write(json.dumps(row, ensure_ascii=False).encode('utf-8') + b'\n')
    sys.stdout.buffer.flush()


def notify(method, params):
    write({'method': method, 'params': params})


def completion(status='interrupted', *, thread=THREAD, turn=TURN):
    notify('turn/completed', {'threadId': thread,
        'turn': {'id': turn, 'status': status, 'items': [], 'error': None}})


def child(*, completed=False):
    item = {'type': 'commandExecution', 'id': 'private-child-item',
        'command': 'private command', 'cwd': '/private/workspace', 'commandActions': [],
        'status': 'completed' if completed else 'inProgress',
        'processId': 'private-pty', 'exitCode': 0 if completed else None}
    stamp = {'completedAtMs': 2} if completed else {'startedAtMs': 1}
    notify('item/completed' if completed else 'item/started', {
        'threadId': THREAD, 'turnId': TURN, 'item': item, **stamp})


def main():
    mode, log = sys.argv[1], Path(sys.argv[2])
    row = read(log)
    assert row == {'id': 1, 'method': 'initialize',
        'params': {'clientInfo': {'name': 'agent_fleet', 'version': '0.1.0'}}}
    write({'id': 1, 'result': {'codexHome': '/private/codex-home',
        'platformFamily': 'unix', 'platformOs': 'macos', 'userAgent': 'codex-cli/0.160.0'}})
    assert read(log) == {'method': 'initialized', 'params': {}}
    if mode == 'disconnect-before-write':
        return
    while True:
        row = read(log)
        assert set(row) == {'id', 'method', 'params'} and type(row['id']) is int
        params = row['params']
        if row['method'] == 'turn/steer':
            assert set(params) == {'threadId', 'expectedTurnId', 'input'}
            assert params['threadId'] == THREAD and params['expectedTurnId'] == TURN
            assert len(params['input']) == 1 and set(params['input'][0]) == {'type', 'text'}
            assert params['input'][0]['type'] == 'text'
        elif row['method'] == 'turn/interrupt':
            assert params == {'threadId': THREAD, 'turnId': TURN}
        else:
            raise SystemExit(22)
        if mode == 'lost-response':
            return
        if mode == 'delayed-response':
            time.sleep(.15)
        if mode == 'server-error':
            write({'id': row['id'], 'error': {'code': -32000,
                'message': 'private thread/account rejection'}})
            continue
        result = {} if row['method'] == 'turn/interrupt' else {'turnId': TURN}
        if mode == 'wrong-turn-ack':
            result = {'turnId': 'different-private-turn'}
        write({'id': row['id'], 'result': result})
        if mode == 'ack-then-disconnect':
            time.sleep(.04)
            return
        if mode in {'completion', 'wrong-thread', 'wrong-turn', 'child-late'}:
            time.sleep(.02)
            if mode == 'child-late':
                child()
            completion(thread='different-thread' if mode == 'wrong-thread' else THREAD,
                turn='different-turn' if mode == 'wrong-turn' else TURN)
            if mode == 'child-late':
                time.sleep(.15)
                child(completed=True)
        if mode in {'notifications', 'notification-flood'}:
            for _ in range(256 if mode == 'notification-flood' else 4):
                notify('warning', {'message': 'private warning'})


if __name__ == '__main__':
    main()
