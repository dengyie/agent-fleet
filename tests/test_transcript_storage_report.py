import hashlib
import json
import sqlite3
import subprocess

import pytest

from hub.infrastructure.transcript_repository import TranscriptRepository
from tests.test_transcript_repository import _event
from tools.session import transcript_storage as report


def test_report_is_read_only_and_contains_only_aggregates(tmp_path):
    path = tmp_path / 'transcripts'
    repo = TranscriptRepository(path)
    repo.init()
    repo.ingest(_event(kind='source_record', text='private text 中文🙂'))
    before = hashlib.sha256(path.read_bytes()).digest()
    result = report.inspect_storage(path)
    assert hashlib.sha256(path.read_bytes()).digest() == before
    assert result['sample']['rows'] == 1
    assert result['sample']['kinds']['source_record']['rows'] == 1
    encoded = json.dumps(result)
    assert all(value not in encoded for value in ('private text', str(path), 'sess_t5_tr1', 'evt_001'))
    assert result['raw_payload_bytes'] == 0


def test_legacy_report_uses_bounded_samples_and_hides_unknown_kinds(tmp_path):
    path = tmp_path / 'legacy'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE redacted_events(kind TEXT, redacted_json TEXT)')
        db.executemany('INSERT INTO redacted_events VALUES(?,?)', [
            ('private kind', json.dumps({'text': '中文' * 50})) for _ in range(100)])
    result = report.inspect_storage(path, sample_rows=10)
    assert result['raw_payload_bytes'] is None
    assert result['sample']['rows'] <= 10
    assert result['sample']['utf8_compact_bytes'] < result['sample']['bytes']
    assert 'private kind' not in json.dumps(result)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT name FROM sqlite_master').fetchall() == [('redacted_events',)]
    assert report.inspect_storage(path, sample_rows=1)['sample']['rows'] == 1


def test_large_rows_are_clipped_and_total_sample_is_bounded(tmp_path):
    path = tmp_path / 'legacy'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE redacted_events(kind TEXT, redacted_json TEXT)')
        db.executemany('INSERT INTO redacted_events VALUES(?,?)', [
            ('source_record', 'x' * 100_000) for _ in range(100)])
    result = report.inspect_storage(path, sample_rows=1000)
    assert result['sample']['bytes'] <= report.MAX_SAMPLE_BYTES
    assert result['sample']['kinds']['source_record']['clipped_rows'] > 0
    assert result['sample']['reencoded_rows'] == 0
    assert not result['sample']['complete']


@pytest.mark.parametrize('data', [None, b'not a database'])
def test_cli_missing_or_corrupt_database_returns_bounded_error(tmp_path, capsys, data):
    path = tmp_path / 'private-path'
    if data is not None:
        path.write_bytes(data)
    assert report.main(['--db', str(path)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result == {'error': 'storage_report_unavailable', 'read_only': True}
    assert path.exists() == (data is not None)


def test_cli_has_process_level_deadline(monkeypatch, tmp_path, capsys):
    def timeout(*args, **kwargs):
        assert kwargs['timeout'] == 1
        raise subprocess.TimeoutExpired('private command', 1)
    monkeypatch.setattr(report.subprocess, 'run', timeout)
    assert report.main(['--db', str(tmp_path / 'db'), '--timeout', '1']) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'storage_report_timeout'
