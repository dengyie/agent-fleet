"""Bounded local CLI facts; no login, prompt, credential parsing or remote execution."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import time

from agent_profiles import PROFILES
from tools import agf_provider

DISPLAY_NAMES = {'agy': 'AGY', 'claude_code': 'Claude Code', 'codex': 'Codex',
                 'pi': 'Pi', 'zcode': 'ZCode', 'hermes': 'Hermes'}
FAMILIES = tuple(family for family in DISPLAY_NAMES if PROFILES[family].executable)
PROBE_BUDGET_S = 6.0


def _native_agy():
    # A directory is only discovery evidence. Never parse tokens or infer a
    # Google identity from a default native directory or a user-chosen label.
    root = Path(os.environ.get('GEMINI_HOME') or str(Path.home() / '.gemini')).expanduser()
    try:
        present = any((root / name).is_dir() for name in ('antigravity-cli', 'antigravity'))
    except OSError:
        present = None
    return {'state': 'unknown', 'discovered': present, 'source': 'native_directory',
            'reason': 'native_auth_not_exposed'}


def _probe(family):
    result = {'name': DISPLAY_NAMES[family], 'scope': 'local_native',
              'installed': None, 'installation_state': 'unavailable',
              'version': None, 'login_state': 'unknown'}
    deadline = time.monotonic() + PROBE_BUDGET_S
    if family == 'agy':
        result['native_default'] = _native_agy()
    try:
        info = agf_provider.info(family, timeout_s=max(.01, deadline - time.monotonic()))
        result['installed'] = info['installed'] or info.get('error') == 'windows_batch_unsupported'
        result['installation_state'] = ('installed' if info['installed'] else
                                        'unsupported_launcher' if info.get('error') == 'windows_batch_unsupported' else 'missing')
        result['version'] = info.get('version')
        if info.get('error') == 'windows_batch_unsupported':
            result['login_state'] = 'unknown'
        elif not info['installed']:
            result['login_state'] = 'not_installed' if result['installation_state'] == 'missing' else 'unknown'
        elif family in {'claude_code', 'codex'}:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                status = agf_provider.status(family, timeout_s=remaining, details=True)
                result['login_state'] = status['auth_state']
                if status.get('account'):
                    result['account'] = status['account']
        else:
            result['login_state'] = 'unsupported'
    except (agf_provider.ProviderActionError, OSError, ValueError, subprocess.TimeoutExpired):
        # Preserve proven installation facts if authentication alone failed.
        result['login_state'] = 'unknown'
    return result


def collect():
    """Each provider has one shared six-second version/authentication budget."""
    with ThreadPoolExecutor(max_workers=len(FAMILIES), thread_name_prefix='agf-status') as pool:
        rows = list(pool.map(_probe, FAMILIES))
    return dict(zip(FAMILIES, rows))
