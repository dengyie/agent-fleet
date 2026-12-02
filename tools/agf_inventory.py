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
    # Directory presence is not login evidence. Only the known authentication
    # success log may supply a historical display identity; never parse tokens.
    root = Path(os.environ.get('GEMINI_HOME') or str(Path.home() / '.gemini')).expanduser()
    try:
        present = any((root / name).is_dir() for name in ('antigravity-cli', 'antigravity'))
    except OSError:
        present = None
    result = {'state': 'unknown', 'discovered': present, 'source': 'native_directory',
              'reason': 'native_auth_not_exposed'}
    if present:
        from tools.agf_agy_identity import native_default
        identity = native_default(root)
        if identity:
            result['google_identity'] = identity
    return result


def _probe(family, zcode_command=None):
    result = {'name': DISPLAY_NAMES[family], 'scope': 'local_native',
              'installed': None, 'installation_state': 'unavailable',
              'version': None, 'login_state': 'unknown'}
    deadline = time.monotonic() + PROBE_BUDGET_S
    if family == 'agy':
        result['native_default'] = _native_agy()
    try:
        info = agf_provider.info(family, timeout_s=max(.01, deadline - time.monotonic()))
        if family == 'zcode' and info['installed'] is False and zcode_command is not None:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                info = agf_provider.info(family, timeout_s=remaining, zcode_command=zcode_command)
                if info['installed'] is True:
                    result['launcher_source'] = 'registered_zcode_bundle'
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


def collect(config_path=None):
    """Each provider has one shared six-second version/authentication budget."""
    # Read only the registered native recipe, never credential/env files or
    # provider configuration contents. Custom task wrappers are not candidates.
    from tools.agf import DEFAULT_CONFIG_PATH
    import yaml
    command = None
    try:
        with (config_path or DEFAULT_CONFIG_PATH).expanduser().open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) <= 65536:
            config = yaml.safe_load(raw.decode('utf-8'))
            entry = config.get('agents', {}).get('zcode', {}) if isinstance(config, dict) else {}
            if isinstance(entry, dict):
                command = entry.get('interactive_command')
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        pass
    with ThreadPoolExecutor(max_workers=len(FAMILIES), thread_name_prefix='agf-status') as pool:
        rows = list(pool.map(lambda family: _probe(family, command if family == 'zcode' else None), FAMILIES))
    return dict(zip(FAMILIES, rows))
