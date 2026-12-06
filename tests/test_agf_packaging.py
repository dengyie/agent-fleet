"""Real archive/wrapper tests; the invoked program is always a Python fixture."""
from __future__ import annotations

import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from fleet_core import client_release as cr

ROOT = Path(__file__).resolve().parents[1]
WRAPPERS = ROOT / 'tools' / 'client_bin'


def test_source_wrappers_are_utf8_and_executable():
    wrapper = WRAPPERS / 'agf'
    assert wrapper.read_text(encoding='utf-8').startswith('#!/usr/bin/env python3')
    if os.name != 'nt':
        assert wrapper.stat().st_mode & 0o111
    assert (WRAPPERS / 'agf.cmd').read_text(encoding='utf-8').startswith('@echo off')
    for path in (wrapper, WRAPPERS / 'agf.cmd'):
        assert not path.read_bytes().startswith(b'\xef\xbb\xbf')


def test_release_closed_over_bin_and_interactive_modules():
    files = cr.iter_client_files(ROOT)
    assert 'bin/agf' in files and 'bin/agf.cmd' in files
    assert 'tools/agf.py' in files
    assert 'tools/agf_provider.py' in files
    assert 'tools/agf_agy.py' in files
    assert 'tools/agf_auth.py' in files
    assert 'tools/agf_auth_store.py' in files
    assert 'tools/agf_ui.py' in files
    assert 'tools/agf_agy_identity.py' in files
    for module in ('tools/agf_agy_chat.py', 'tools/agf_chat_store.py', 'tools/agf_chat_terminal.py',
                   'tools/private_json_store.py', 'tools/agf_agy_terminal.py',
                   'tools/interactive/agy_sync.py', 'tools/runner_dispatch.py',
                   'tools/supervisor/execution_capacity.py', 'fleet_core/execution_admission.py'):
        assert module in files
    assert 'tools/interactive/launcher.py' in files
    assert 'tools/interactive/windows_terminal.py' in files
    assert not any('/.cache/' in path or path.endswith('.db') or 'credentials/' in path.lower()
                   for path in files)


def test_release_archive_preserves_wrapper_modes_and_no_state(tmp_path):
    info = cr.release_info('fixture', 1, 'stable', cr.tree_files(ROOT))
    data = cr.build_archive(ROOT, info)
    out = tmp_path / 'out'
    restored = cr.extract_archive(data, out)
    assert restored == info
    if os.name != 'nt':
        assert (out / 'bin' / 'agf').stat().st_mode & 0o111
    assert (out / 'bin' / 'agf.cmd').is_file()
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
        names = {member.name for member in archive}
    assert not any(name.endswith(('.db', '.key', '.pyc')) or 'credentials/' in name for name in names)
    assert {'bin/agf', 'bin/agf.cmd'} <= names


@pytest.mark.skipif(os.name == 'nt', reason='backend deployment receiver is POSIX only')
def test_deployed_backend_publishes_complete_signed_client(tmp_path):
    """Exercise Hub packaging from the deployed closure, not the Git checkout."""
    from deploy.auto_release import MANAGED
    from hub.application.client_release_service import ClientReleaseService

    backend = tmp_path / 'backend'
    backend.mkdir()
    for name in cr.CLIENT_PATHS:
        if name not in MANAGED or not (ROOT / name).exists():
            continue
        source, target = ROOT / name, backend / name
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
        else:
            shutil.copyfile(source, target)
    assert not (backend / 'bin').exists()
    service = ClientReleaseService(source_root=backend,
        state_path=tmp_path / 'release-state.json', signing_key=bytes(range(32)))
    signed = service.signed_manifest()
    assert cr.verify_manifest([service.public_key], signed['manifest'], signed['signature'])
    blob = service.artifact(signed['manifest']['artifact']['sha256'])
    client = tmp_path / 'client'
    info = cr.extract_archive(blob, client)
    assert {'bin/agf', 'bin/agf.cmd'} <= info['files'].keys()
    assert info['files'] == cr.tree_files(ROOT) == cr.tree_files(client)
    result = subprocess.run([sys.executable, str(client / 'bin/agf'), '--help'],
        cwd=tmp_path, capture_output=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert b'usage: agf' in result.stdout


def test_ambiguous_wrapper_sources_cannot_be_signed(tmp_path):
    for name in ('bin/agf', 'tools/client_bin/agf'):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('distinct untrusted wrapper ' + name, encoding='utf-8')
    with pytest.raises(cr.ReleaseFormatError, match='duplicate_client_file'):
        cr.tree_files(tmp_path)


@pytest.mark.parametrize('layout', ['source', 'current'])
def test_wrapper_passes_spaces_unicode_and_literal_metacharacters(tmp_path, layout):
    root = tmp_path / '中文 client space'
    code = root / 'current' if layout == 'current' else root
    (root / 'bin').mkdir(parents=True)
    (code / 'tools').mkdir(parents=True)
    shutil.copyfile(WRAPPERS / 'agf', root / 'bin' / 'agf')
    (code / 'tools' / 'agf.py').write_text(
        'import json,sys\nprint(json.dumps(sys.argv[1:], ensure_ascii=False))\n', encoding='utf-8')
    arguments = ['space value', '中文', 'literal $(whoami) & "code" ; > output', '--', '--config']
    env = dict(os.environ, PYTHONUTF8='1')
    env.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, str(root / 'bin' / 'agf'), *arguments],
                            cwd=tmp_path, env=env, capture_output=True, encoding='utf-8', timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == arguments


@pytest.mark.skipif(os.name != 'nt', reason='requires real cmd.exe and Python Launcher')
def test_windows_cmd_wrapper_unicode_spaces_with_native_quoting(tmp_path):
    root = tmp_path / '中文 client space'
    (root / 'bin').mkdir(parents=True)
    (root / 'current' / 'tools').mkdir(parents=True)
    shutil.copyfile(WRAPPERS / 'agf.cmd', root / 'bin' / 'agf.cmd')
    (root / 'current' / 'tools' / 'agf.py').write_text(
        'import json,sys\nprint(json.dumps(sys.argv[1:], ensure_ascii=False))\n', encoding='utf-8')
    # cmd /s /c requires its native outer quotes; passing this payload in an
    # argv list applies CRT backslash escaping, which cmd.exe does not parse.
    command = f'cmd.exe /d /s /c ""{root / "bin" / "agf.cmd"}" "space value" "中文" -- --model"'
    result = subprocess.run(command, cwd=tmp_path,
                            capture_output=True, timeout=20, check=False)
    # cmd errors use the host OEM codepage; retain bytes instead of masking a
    # command failure with an exception in subprocess's UTF-8 reader thread.
    assert result.returncode == 0, result.stderr[:4096]
    assert json.loads(result.stdout.decode('utf-8')) == ['space value', '中文', '--', '--model']
    # Explicit runtime selection must bypass a broken ambient Python Launcher.
    (root / 'py.cmd').write_text('@exit /b 91\r\n', encoding='utf-8')
    (root / 'current/tools/agf.py').write_text(
        'import json,sys\nprint(json.dumps({"python":sys.executable,"args":sys.argv[1:]}))\n',
        encoding='utf-8')
    result = subprocess.run(command, cwd=root,
        env={**os.environ, 'AGF_PYTHON': sys.executable},
        capture_output=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr[:4096]
    payload = json.loads(result.stdout.decode('utf-8'))
    assert Path(payload['python']).resolve() == Path(sys.executable).resolve()
    assert payload['args'] == ['space value', '中文', '--', '--model']


def test_real_wrapper_help_outside_checkout(tmp_path):
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, '-X', 'utf8', str(WRAPPERS / 'agf'), '--help'],
                            cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8', timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert 'usage: agf' in result.stdout


def _fleet_client(monkeypatch, tmp_path):
    from tools.client_update import services
    monkeypatch.setenv('AGENT_FLEET_CLIENT_HOME', str(tmp_path / 'client'))
    monkeypatch.setattr(services, 'discover', list)
    return runpy.run_path(str(ROOT / 'tools/fleet-client.py'))['main']


def test_fleet_client_status_reports_missing_wrappers_without_creating_them(monkeypatch, tmp_path, capsys):
    main = _fleet_client(monkeypatch, tmp_path)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: pytest.fail('status spawned a process'))
    assert main(['--json', 'status']) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['agf'] == {
        'bin': str(tmp_path / 'client/bin'),
        'wrappers': {'agf': False, 'agf.cmd': False},
        'release_wrappers': {'agf': False, 'agf.cmd': False},
        'entrypoint_present': False,
    }
    assert not (tmp_path / 'client').exists()


def test_fleet_client_status_distinguishes_installed_and_release_wrappers(monkeypatch, tmp_path, capsys):
    main = _fleet_client(monkeypatch, tmp_path)
    home = tmp_path / 'client'
    (home / 'bin').mkdir(parents=True)
    (home / 'current/bin').mkdir(parents=True)
    (home / 'current/tools').mkdir(parents=True)
    (home / 'bin/agf').write_text('do not execute', encoding='utf-8')
    for name in ('agf', 'agf.cmd'):
        (home / 'current/bin' / name).write_text('do not execute', encoding='utf-8')
    (home / 'current/tools/agf.py').write_text('do not execute', encoding='utf-8')
    before = {p: p.read_bytes() for p in home.rglob('*') if p.is_file()}
    path_before = os.environ.get('PATH')
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: pytest.fail('status spawned a process'))
    assert main(['--json', 'status']) == 0
    payload = json.loads(capsys.readouterr().out)['agf']
    assert payload['wrappers'] == {'agf': True, 'agf.cmd': False}
    assert payload['release_wrappers'] == {'agf': True, 'agf.cmd': True}
    assert payload['entrypoint_present'] is True
    assert main(['status']) == 0
    text = capsys.readouterr().out
    assert 'agf' in text and 'PATH' in text
    assert {p: p.read_bytes() for p in home.rglob('*') if p.is_file()} == before
    assert os.environ.get('PATH') == path_before


def test_fleet_client_help_describes_agf_and_explicit_path_setup(monkeypatch, tmp_path, capsys):
    main = _fleet_client(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as done:
        main(['--help'])
    assert done.value.code == 0
    text = capsys.readouterr().out
    assert 'agf claude' in text and 'agf doctor' in text and 'PATH' in text


@pytest.mark.skipif(os.name == 'nt', reason='backend deployment receiver is POSIX only')
def test_backend_receiver_rejects_client_only_bin_root(tmp_path):
    from deploy.auto_release import DeployError, safe_extract
    archive_path = tmp_path / 'backend.tgz'
    with tarfile.open(archive_path, 'w:gz') as archive:
        info = tarfile.TarInfo('bin/agf')
        content = b'client-only wrapper'
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
    with pytest.raises(DeployError, match='unexpected_archive_root'):
        safe_extract(archive_path, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()
