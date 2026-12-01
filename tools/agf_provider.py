"""Local native login/status/info. No Fleet session or credential persistence."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from agent_profiles import PROFILES
from fleet_core.process.bounded_process import run_bounded
from tools.agent_command import resolve_command
from tools.spawn_policy import build_child_env


class ProviderActionError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


# Commands are literal provider contracts, never arbitrary subcommands/argv.
_AUTH = {'claude_code': {'login': ('auth', 'login'), 'status': ('auth', 'status', '--json')},
         'codex': {'login': ('login',), 'status': ('login', 'status')}}
_VERSION = re.compile(r'(?:codex-cli\s+)?(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?)(?:\s+\(Claude Code\))?\Z')


def environment(family):
    from tools.adapters import create
    return create(family).child_env()


def command_for(family, env):
    profile = PROFILES[family]
    command = list(profile.interactive_command or (profile.default_command[0],))
    command = resolve_command(family, command, env)
    found = shutil.which(command[0], path=env.get('PATH'))
    if not found:
        raise ProviderActionError('provider_executable_missing')
    if os.name == 'nt' and Path(found).suffix.lower() in {'.cmd', '.bat'}:
        raise ProviderActionError('windows_batch_unsupported')
    return [found, *command[1:]]


def info(family, *, timeout_s=8, zcode_command=None):
    # No config or credential file reads, and --version is the only probe.
    env = build_child_env()
    try:
        if family == 'zcode' and zcode_command is not None:
            # The inventory may use the registered bundled ZCode launcher.
            # Only this native two-argument recipe is eligible for --version;
            # no arbitrary runner command or task argv is executed here.
            if (not isinstance(zcode_command, (list, tuple)) or len(zcode_command) != 2
                    or not all(isinstance(arg, str) for arg in zcode_command)):
                raise ProviderActionError('provider_executable_missing')
            executable, script = zcode_command
            path = Path(script).expanduser()
            if (Path(executable).name.lower() not in {'node', 'node.exe'} or not path.is_absolute()
                    or path.name != 'zcode.cjs' or path.parent.name != 'glm'
                    or path.parent.parent.name.lower() != 'resources' or not path.is_file()):
                raise ProviderActionError('provider_executable_missing')
            found = shutil.which(executable, path=env.get('PATH'))
            if not found:
                raise ProviderActionError('provider_executable_missing')
            command = [found, str(path)]
        else:
            command = command_for(family, env)
    except ProviderActionError as exc:
        return {'ok': False, 'agent_family': family, 'installed': False, 'error': exc.code}
    result = {'ok': True, 'agent_family': family, 'installed': True,
              'version': None, 'login': family in _AUTH or family == 'agy',
              'use': 'fleet_acp_task' if family == 'agy' else 'native_terminal'}
    try:
        completed = run_bounded([*command, '--version'], cwd=Path.home(), env=env,
                                timeout_s=timeout_s, stdout_limit=513, stderr_limit=0)
        version = completed.stdout.decode('utf-8', 'strict').strip()
        if completed.returncode == 0 and len(completed.stdout) <= 512 and _VERSION.fullmatch(version):
            result['version'] = version
        else:
            result['version_state'] = 'unavailable'
    except (OSError, ValueError, subprocess.TimeoutExpired):
        result['version_state'] = 'unavailable'
    return result


def status(family, *, timeout_s=10, details=False):
    if family not in _AUTH:
        raise ProviderActionError('provider_auth_unsupported')
    env = environment(family)
    command = command_for(family, env)
    try:
        completed = run_bounded([*command, *_AUTH[family]['status']], cwd=Path.home(), env=env,
                                timeout_s=timeout_s, stdout_limit=8193, stderr_limit=8193)
    except subprocess.TimeoutExpired:
        raise ProviderActionError('provider_status_timeout') from None
    state, account = 'unknown', {}
    if len(completed.stdout) <= 8192 and len(completed.stderr) <= 8192:
        if family == 'claude_code':
            try:
                body = json.loads(completed.stdout)
                if (isinstance(body, dict) and type(body.get('loggedIn')) is bool
                        and completed.returncode == (0 if body['loggedIn'] else 1)):
                    state = 'authenticated' if body['loggedIn'] else 'signed_out'
                    if details and state == 'authenticated':
                        for key in ('email', 'authMethod', 'apiProvider', 'subscriptionType'):
                            value = body.get(key)
                            if (isinstance(value, str) and 0 < len(value) <= 254
                                    and not any(ord(c) < 32 or ord(c) == 127 for c in value)):
                                account[key] = value
            except (ValueError, UnicodeError):
                pass
        else:
            # Codex prints status to stderr. Never echo raw output: API-key
            # snippets and auth errors are not suitable for a public receipt.
            text = (completed.stdout + completed.stderr).decode('utf-8', 'replace').strip()
            if completed.returncode == 0 and text.startswith('Logged in using '):
                state = 'authenticated'
                if details:
                    if text.startswith('Logged in using ChatGPT'):
                        account['authMethod'] = 'chatgpt'
                    elif text.startswith('Logged in using an API key'):
                        account['authMethod'] = 'api_key'
            elif completed.returncode == 1 and text == 'Not logged in':
                state = 'signed_out'
            elif completed.returncode == 0 and text.startswith('API key configured'):
                # Codex 0.167 reports local key configuration separately from
                # an authenticated session. This does not verify the endpoint.
                state = 'configured'
                if details:
                    account['authMethod'] = 'api_key'
    return {'ok': state in {'authenticated', 'configured'}, 'command': 'status', 'agent_family': family,
            'auth_state': state, 'provider_exit_code': completed.returncode,
            **({'account': account} if details and account else {})}


def login(family, *, terminal, device_auth=False):
    if family not in _AUTH or device_auth and family != 'codex':
        raise ProviderActionError('provider_auth_unsupported')
    env = environment(family)
    command = [*command_for(family, env), *_AUTH[family]['login']]
    if device_auth:
        command.append('--device-auth')
    size = shutil.get_terminal_size((80, 24))
    size = (min(1000, max(1, size.columns)), min(1000, max(1, size.lines)))
    # No capture callback: OAuth codes/passwords must never enter the spool.
    try:
        terminal.spawn(command, Path.home(), env, size=size)
        code = int(terminal.pump())
    finally:
        terminal.close()
    return 128 + abs(code) if code < 0 else code
