#!/usr/bin/env python3
"""Local Agent Fleet command; parsing and composition only, never a shell."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

# Plain-script execution is the deployed entrypoint, including from outside
# the source checkout.  Do not depend on ambient PYTHONPATH or current cwd.
if not __package__:
    root = Path(__file__).resolve().parents[1]
    # Direct execution puts tools/ ahead of the stdlib; its platform package
    # must not shadow Python's platform module during Supervisor construction.
    sys.path[:] = [entry for entry in sys.path if Path(entry).resolve() != root / 'tools']
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from agent_profiles import PROFILES, canonical_family
from tools.interactive.provider_args import (
    ProviderArgumentError,
    validate_provider_argv,
)

DEFAULT_CONFIG_PATH = Path.home() / '.config' / 'agent-fleet' / 'runner.yaml'
EXIT_USAGE, EXIT_CONFIG, EXIT_UNAVAILABLE = 64, 65, 69
_ALIASES = {'claude': 'claude_code', 'codex': 'codex', 'agy': 'agy'}
_ERROR_CODES = frozenset({
    'invalid_arguments', 'unknown_agent_family', 'invalid_provider_option',
    'no_capture_requires_local_only', 'local_only_binding_forbidden',
    'managed_config_unavailable', 'project_unregistered', 'project_ambiguous',
    'project_mismatch', 'unknown_project', 'invalid_session_id', 'unknown_session',
    'session_control_unavailable', 'session_control_failed', 'session_identity_mismatch',
    'agent_command_unavailable', 'interactive_command_required', 'invalid_agent_command',
    'agy_acp_terminal_required', 'terminal_unsupported', 'windows_batch_unsupported',
    'terminal_spawn_failed', 'terminal_setup_failed', 'terminal_read_failed',
    'terminal_write_failed', 'terminal_not_started', 'launch_failed',
    'native_session_unbound', 'session_busy', 'capture_unavailable', 'capture_failed',
    'capture_pending', 'session_id_conflict', 'managed_ownership_unavailable',
    'launch_unknown', 'terminal_cleanup_failed', 'terminal_restore_failed',
    'terminal_foreground_required', 'invalid_terminal_size', 'native_binding_conflict',
    'invalid_provider_profile', 'provider_executable_missing', 'provider_login_failed',
    'provider_auth_unsupported', 'provider_status_timeout', 'unknown_user',
})


class CliError(ValueError):
    def __init__(self, code: str, exit_code: int = EXIT_USAGE):
        self.code, self.exit_code = code, exit_code
        super().__init__(code)


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs['allow_abbrev'] = False
        super().__init__(*args, **kwargs)

    def error(self, message):
        # argparse's ordinary message echoes argv, which may contain a key.
        raise CliError('invalid_arguments')

    def parse_args(self, args=None, namespace=None):
        raw = list(sys.argv[1:] if args is None else args)
        split = raw.index('--') if '--' in raw else len(raw)
        parsed = super().parse_args(raw[:split], namespace)
        parsed.provider_args = raw[split + 1:] if split < len(raw) else []
        if parsed.command in {'doctor', 'session', 'login', 'logout', 'whoami', 'status'}:
            if split < len(raw):
                raise CliError('invalid_arguments')
            return parsed
        family = canonical_family(parsed.family)
        if family not in PROFILES or not PROFILES[family].executable:
            raise CliError('unknown_agent_family')
        parsed.family = family
        local_action = parsed.action in {'login', 'status', 'info', 'accounts', 'cancel-login'}
        agy_use = family == 'agy' and parsed.action in {None, 'use'}
        if local_action or agy_use:
            if parsed.mode is not None or parsed.no_capture:
                raise CliError('local_only_binding_forbidden')
            parsed.mode = 'local-only'
        elif (any(getattr(parsed, key) is not None for key in
                  ('profile', 'hub', 'operator', 'machine', 'account', 'client_token', 'login_command_id'))
              or parsed.device_auth or parsed.detach):
            raise CliError('invalid_arguments')
        if parsed.no_capture:
            if parsed.mode == 'managed':
                raise CliError('no_capture_requires_local_only')
            parsed.mode = 'local-only'
        parsed.mode = parsed.mode or 'managed'
        return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog='agf', description='Agent Fleet local Agent launcher')
    sub = parser.add_subparsers(dest='command', required=True)
    for name, family in [('run', None), *_ALIASES.items()]:
        command = sub.add_parser(name, help='launch a registered local Agent',
                                 epilog='Put provider arguments after --.')
        if family is None:
            command.add_argument('family')
        else:
            command.set_defaults(family=family)
        command.add_argument('--config', type=Path, default=None)
        command.add_argument('--mode', choices=('managed', 'local-only'))
        command.add_argument('--project')
        command.add_argument('--session-id')
        command.add_argument('--json', action='store_true')
        command.add_argument('--no-capture', action='store_true')
        command.add_argument('action', nargs='?', choices=('use', 'login', 'status', 'info', 'accounts', 'cancel-login'))
        command.add_argument('--profile', help='Agy 独立账号名称；省略时交互选择')
        command.add_argument('--account', help='已有 Agy account_id；与 --profile 互斥')
        command.add_argument('--hub', help='Fleet HTTPS 地址；默认读取本机 runner.yaml 的 hub')
        command.add_argument('--machine', help='目标节点；默认读取本机 runner.yaml 的 machine')
        command.add_argument('--operator', help='校验已登录 Fleet 邮箱；请先执行 agf login')
        command.add_argument('--client-token', help='响应丢失时用原 token 和原参数恢复')
        command.add_argument('--login-command-id', help='取消 Agy 授权时的原 command_id')
        command.add_argument('--device-auth', action='store_true', help='Codex 设备码登录')
        command.add_argument('--detach', action='store_true', help='Agy 任务受理后返回；默认等待任务结果')
    for action in ('login', 'logout', 'whoami'):
        auth = sub.add_parser(action, help='Fleet 账号登录、退出或查看当前身份')
        auth.add_argument('--hub', help='Fleet HTTPS origin；默认读取 runner.yaml')
        auth.add_argument('--config', type=Path, default=None)
        auth.add_argument('--json', action='store_true')
        if action == 'login':
            auth.add_argument('--method', choices=('browser', 'password'), default='browser', help='默认使用浏览器授权')
            auth.add_argument('--operator', help='密码登录时的 Fleet 用户名或邮箱')
            auth.add_argument('--no-browser', action='store_true', help='显示授权地址，在另一台设备浏览器打开')
    status = sub.add_parser('status', help='只读查看 Fleet 多用户、节点和本机运行时详情')
    status.add_argument('--hub', help='Fleet HTTPS origin；默认读取 runner.yaml')
    status.add_argument('--config', type=Path, default=None)
    status.add_argument('--machine', help='目标节点；默认读取 runner.yaml 的 machine')
    status.add_argument('--user', help='只显示指定 Fleet 用户的 ID 或邮箱')
    status.add_argument('--json', action='store_true')
    doctor = sub.add_parser('doctor', help='read-only readiness checks without starting an Agent')
    doctor.add_argument('--config', type=Path, default=DEFAULT_CONFIG_PATH)
    doctor.add_argument('--json', action='store_true')
    session = sub.add_parser('session', help='inspect or stop an owned local agf session')
    session_sub = session.add_subparsers(dest='session_command', required=True)
    for action in ('show', 'stop'):
        command = session_sub.add_parser(action)
        command.add_argument('session_id')
        command.add_argument('--config', type=Path, default=DEFAULT_CONFIG_PATH)
        command.add_argument('--json', action='store_true')
    return parser


def _project_for(cwd: Path, cfg, requested: str | None) -> tuple[str, Path]:
    from tools.interactive.launcher import project_for
    return project_for(cwd, cfg, requested)


def _load_cfg(path: Path):
    from tools.runner_config import load_config
    return load_config(path)


def _emit(payload: dict, *, as_json: bool, stream=None) -> None:
    output = stream or (sys.stdout if as_json or payload.get('ok') else sys.stderr)
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True), file=output, flush=True)
    elif payload.get('ok') or payload.get('command') in {'doctor', 'status'}:
        print('agf: ' + json.dumps(payload, ensure_ascii=False, sort_keys=True), file=output, flush=True)
    else:
        print('agf: ' + payload.get('error', 'launch_failed'), file=output, flush=True)


def _terminal():
    if os.name == 'nt':
        from tools.interactive.windows_terminal import WindowsTerminalSession
        return WindowsTerminalSession()
    from tools.interactive.posix_terminal import PosixTerminalSession
    return PosixTerminalSession()


def _receipt_payload(receipt, project: str) -> dict:
    code = receipt.exit_code
    if code is not None and code < 0:
        code = 128 + abs(code)
    return {'ok': receipt.exit_code in (None, 0) and receipt.reason is None,
            'phase': 'started' if receipt.exit_code is None else 'finished',
            'session_id': receipt.session_id, 'agent_family': receipt.family,
            'mode': receipt.mode, 'capture': receipt.capture, 'exit_code': code,
            'agent_exit_code': getattr(receipt, 'agent_exit_code', receipt.exit_code),
            'cwd_project': project,
            **({'reason': receipt.reason} if receipt.reason in _ERROR_CODES else {})}


def _run_launch(ns: argparse.Namespace) -> int:
    from tools.agent_command import resolve_interactive_command
    from tools.interactive.launcher import LaunchRequest, launch
    from tools.adapters import create

    family = ns.family
    argv = validate_provider_argv(family, ns.provider_args)
    if family == 'agy':
        raise CliError('agy_acp_terminal_required', EXIT_UNAVAILABLE)
    cwd = Path.cwd().resolve()
    config_path = (ns.config or DEFAULT_CONFIG_PATH).expanduser()
    if ns.mode == 'local-only':
        if ns.project is not None or ns.session_id is not None or ns.config is not None:
            raise CliError('local_only_binding_forbidden')
        cfg = SimpleNamespace(agents={}, projects={}, machine='local-only', managed_enabled=False)
        project = 'local'
    else:
        try:
            cfg = _load_cfg(config_path)
        except Exception:  # noqa: BLE001 - Config loaders may include secrets in errors.
            raise CliError('managed_config_unavailable', EXIT_CONFIG) from None
        if not cfg.managed_enabled:
            raise CliError('managed_config_unavailable', EXIT_CONFIG)
        try:
            project, _ = _project_for(cwd, cfg, ns.project)
        except ValueError as exc:
            raise CliError(str(exc), EXIT_CONFIG) from None
        if ns.session_id is not None:
            _validate_session_id(ns.session_id)
    # Resolution is local filesystem/config only. Fail before terminal setup.
    entry = cfg.agents.get(family, {})
    resolve_interactive_command(family, entry,
        create(family, environment=entry.get('environment')).execution_env(cwd))
    request = LaunchRequest(family, argv, cwd, project, ns.mode, ns.session_id, config_path)
    terminal = _terminal()
    if ns.json:
        # Provider output must not corrupt the final machine-readable receipt.
        terminal.stdout = getattr(sys.stderr, 'buffer', sys.stderr)
    supervisor = None
    capture_factory = None
    if ns.mode == 'managed':
        from tools.interactive.capture import open_capture
        from tools.supervisor.supervisor import Supervisor
        supervisor = Supervisor(cfg.supervisor_manifest_dir, cfg.machine)
        def capture_factory(session_id, process_group_id):
            cap = open_capture(request, cfg=cfg, session_id=session_id,
                               process_group_id=process_group_id,
                               terminal_kind='conpty' if os.name == 'nt' else 'pty')
            terminal.on_output = cap.emit_terminal
            return cap
    def on_started(receipt):
        _emit(_receipt_payload(receipt, project), as_json=True, stream=sys.stderr)
    receipt = launch(request, cfg=cfg, terminal=terminal, supervisor=supervisor,
                     capture=capture_factory, on_started=on_started)
    _emit(_receipt_payload(receipt, project), as_json=ns.json)
    code = int(receipt.exit_code or 0)
    return 128 + abs(code) if code < 0 else code


def _provider_action(ns: argparse.Namespace) -> int:
    from tools import agf_provider
    if ns.action == 'info':
        if (ns.provider_args or any(getattr(ns, key) is not None for key in
                ('profile', 'account', 'config', 'project', 'session_id', 'hub', 'operator',
                 'machine', 'client_token', 'login_command_id')) or ns.device_auth or ns.detach):
            raise CliError('invalid_arguments')
        payload = agf_provider.info(ns.family)
        _emit(payload, as_json=ns.json)
        return 0 if payload['ok'] else EXIT_UNAVAILABLE
    if ns.family == 'agy':
        from tools.agf_agy import run
        return run(ns)
    if ns.family not in {'claude_code', 'codex'}:
        raise CliError('provider_auth_unsupported', EXIT_UNAVAILABLE)
    if (ns.action not in {'login', 'status'} or ns.provider_args
            or any(getattr(ns, key) is not None for key in ('profile', 'account', 'config', 'project',
                    'session_id', 'hub', 'operator', 'machine', 'client_token', 'login_command_id')) or ns.detach
            or ns.device_auth and (ns.family != 'codex' or ns.action != 'login')):
        raise CliError('invalid_arguments')
    if ns.action == 'status':
        payload = agf_provider.status(ns.family)
        _emit(payload, as_json=ns.json)
        return 0 if payload['ok'] else 1 if payload['auth_state'] == 'signed_out' else EXIT_UNAVAILABLE
    terminal = _terminal()
    if ns.json:
        terminal.stdout = getattr(sys.stderr, 'buffer', sys.stderr)
    code = agf_provider.login(ns.family, terminal=terminal, device_auth=ns.device_auth)
    _emit({'ok': code == 0, 'agent_family': ns.family, 'action': 'login',
           'exit_code': code, **({'error': 'provider_login_failed'} if code else {})}, as_json=ns.json)
    return code


def _validate_session_id(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r'runner_(?:[a-f0-9]{16}_)?cli_[a-f0-9]{16,32}', value):
        raise CliError('invalid_session_id')


def _session(ns) -> int:
    from tools.supervisor.model import ManagedSessionManifest
    _validate_session_id(ns.session_id)
    try:
        cfg = _load_cfg(ns.config.expanduser())
        if not cfg.managed_enabled:
            raise ValueError()
    except Exception:  # noqa: BLE001 - Keep configuration failures redacted at the CLI boundary.
        raise CliError('managed_config_unavailable', EXIT_CONFIG) from None
    root = Path(cfg.supervisor_manifest_dir)
    path = root / (ns.session_id + '.json')
    try:
        with path.open('rb') as source:
            raw = source.read(32769)
        if len(raw) > 32768:
            raise ValueError()
        manifest = ManagedSessionManifest.from_json(raw.decode('utf-8'))
    except (OSError, ValueError, TypeError):
        raise CliError('unknown_session', EXIT_UNAVAILABLE) from None
    if (manifest.session_id != ns.session_id or manifest.machine_id != cfg.machine
            or manifest.capability_manifest.get('launch_origin') != 'agf'):
        raise CliError('session_identity_mismatch', EXIT_UNAVAILABLE)
    if ns.session_command == 'show':
        payload = {key: manifest.as_dict()[key] for key in (
            'session_id', 'machine_id', 'agent', 'state', 'managed', 'process_group_id')}
        payload['native_identity_state'] = ('verified' if manifest.capability_manifest.get(
            'native_identity_state') == 'verified' else 'unbound')
        _emit({'ok': True, 'session': payload}, as_json=ns.json)
        return 0
    from tools.supervisor.supervisor import Supervisor
    supervisor = Supervisor(root, cfg.machine)
    supervisor.get(ns.session_id)
    result = supervisor.terminate_session(ns.session_id)
    if result not in {'terminated', 'terminated_forced', 'already_finished', 'no_live_process'}:
        raise CliError('session_control_failed', EXIT_UNAVAILABLE)
    _emit({'ok': True, 'session_id': ns.session_id, 'status': result}, as_json=ns.json)
    return 0


def _doctor(ns) -> int:
    """Inspect bounded local facts only: no subprocess, login or network probe."""
    from tools.agent_command import resolve_interactive_command
    from tools.client_update import runtime
    from tools.spawn_policy import build_child_env
    checks = {'config': 'unavailable', 'project': 'unknown', 'terminal': 'unsupported',
              'supervisor': 'unknown', 'spool_key': 'missing'}
    cfg = None
    try:
        cfg = _load_cfg(ns.config.expanduser())
        checks['config'] = 'ready'
        checks['supervisor'] = 'configured' if cfg.managed_enabled else 'disabled'
        try:
            _project_for(Path.cwd(), cfg, None)
            checks['project'] = 'registered'
        except ValueError:
            checks['project'] = 'unregistered_or_ambiguous'
        key = Path(cfg.cache_dir) / 'conversations' / 'spool.key'
        if key.is_file():
            mode = key.stat().st_mode
            checks['spool_key'] = ('present' if os.name == 'nt' or not mode & (stat.S_IRWXG | stat.S_IRWXO)
                                   else 'permissions_unsafe')
    except Exception:  # noqa: BLE001 - Report unavailable without exposing config contents.
        cfg = None
        checks['config'] = 'unavailable'
    if os.name != 'nt':
        checks['terminal'] = 'supported'
    else:
        try:
            import ctypes
            checks['terminal'] = 'supported' if hasattr(ctypes.windll.kernel32, 'CreatePseudoConsole') else 'unsupported'
        except (AttributeError, OSError):
            pass
    agents = {}
    environment = build_child_env()
    for family, profile in PROFILES.items():
        if not profile.executable:
            continue
        value = {'terminal': 'unsupported', 'executable': 'unknown', 'native_root': 'unknown'}
        try:
            command = resolve_interactive_command(family, cfg.agents.get(family, {}) if cfg else {}, environment)
            value['terminal'] = 'supported'
            value['executable'] = 'found' if shutil.which(command[0], path=environment.get('PATH')) else 'missing'
        except ValueError:
            pass
        if profile.native_session_root:
            value['native_root'] = 'present' if Path(profile.native_session_root).expanduser().is_dir() else 'missing'
        agents[family] = value
    runtime_records = {}
    for role in runtime.ROLES:
        path = runtime.receipt_path(role)
        try:
            # These are evidence files, not a claim that a process is alive.
            runtime_records[role] = 'present' if path.is_file() else 'missing'
        except OSError:
            runtime_records[role] = 'unavailable'
    info = runtime.client_info()
    ok = (checks['config'] == 'ready' and checks['project'] == 'registered'
          and checks['supervisor'] == 'configured' and checks['terminal'] == 'supported'
          and checks['spool_key'] != 'permissions_unsafe')
    _emit({'ok': ok, 'command': 'doctor', 'checks': checks, 'agents': agents,
           'runtime_records': runtime_records,
           'release': {key: info[key] for key in ('version', 'sequence', 'managed')}}, as_json=ns.json)
    return 0 if ok else EXIT_CONFIG


def _status_origin(ns):
    """Read only the bounded Hub origin/machine routing fields."""
    from tools.provider_accounts_cli import ProviderAccountClient, AccountCliError
    import yaml
    data = {}
    if not ns.hub or ns.machine is None:
        path = (ns.config or DEFAULT_CONFIG_PATH).expanduser()
        try:
            with path.open('rb') as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError()
            data = yaml.safe_load(raw.decode('utf-8')) or {}
            if not isinstance(data, dict):
                raise ValueError()
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, yaml.YAMLError):
            if not ns.hub:
                raise CliError('fleet_connection_required', EXIT_UNAVAILABLE) from None
            data = {}
    origin = ns.hub if ns.hub else data.get('hub')
    machine = ns.machine if ns.machine is not None else data.get('machine')
    try:
        return ProviderAccountClient(origin).origin, machine
    except AccountCliError:
        raise CliError('fleet_connection_required', EXIT_UNAVAILABLE) from None


def _status_user(row):
    """Whitelist account DTO fields returned by the public account API."""
    if not isinstance(row, dict):
        raise ValueError()
    if (not isinstance(row.get('id'), str) or not 1 <= len(row['id']) <= 128
            or not isinstance(row.get('email'), str) or not 1 <= len(row['email']) <= 254
            or row.get('role') not in {'admin', 'user'}):
        raise ValueError()
    result = {key: row[key] for key in ('id', 'email', 'role')}
    for key in ('name', 'active', 'created', 'revision'):
        if key in row:
            result[key] = row[key]
    return result


def _status_account(row):
    if not isinstance(row, dict):
        raise ValueError()
    fields = ('account_id', 'machine', 'name', 'provider', 'revision', 'state', 'enabled',
              'created_at', 'updated_at', 'login_command_id', 'error')
    return {key: row[key] for key in fields if key in row}


def _emit_status(payload, *, as_json):
    if as_json:
        _emit(payload, as_json=True)
        return
    if not payload.get('ok'):
        print('agf status: ' + payload.get('error', 'status_unavailable'), file=sys.stderr, flush=True)
        return
    fleet = payload.get('fleet', {})
    print('Fleet: ' + fleet.get('state', 'unknown'), flush=True)
    current = fleet.get('current_user')
    if current:
        print('当前账号: ' + json.dumps(current.get('name') or current.get('email'), ensure_ascii=False)
              + ' <' + current.get('email', '') + '> (' + current.get('role', 'user') + ')', flush=True)
    users = fleet.get('users', [])
    if len(users) > 1:
        print('Fleet 用户:', flush=True)
        for user in users:
            label = user.get('name') or user.get('email')
            active = '启用' if user.get('active', True) else '停用'
            print('  ◉ ' + json.dumps(label, ensure_ascii=False) + ' <'
                  + user.get('email', '') + '> · ' + user.get('role', 'user') + ' · ' + active, flush=True)
    machine = payload.get('machine', {})
    if machine.get('name'):
        reachability = '可访问' if machine.get('reachable') is True else (
            '不可访问' if machine.get('reachable') is False else '未探测')
        print('节点: ' + machine['name'] + ' · ' + reachability, flush=True)
    accounts = payload.get('provider_accounts', [])
    if accounts:
        print('Agent 账号:', flush=True)
        for account in accounts:
            print('  ◉ ' + json.dumps(account.get('name', 'unnamed'), ensure_ascii=False)
                  + ' · ' + account.get('provider', 'agent') + ' · '
                  + account.get('state', 'unknown') + ' · '
                  + ('enabled' if account.get('enabled') else 'disabled'), flush=True)
    client = payload.get('client', {})
    print('客户端: ' + str(client.get('version', 'unknown')) + ' (seq '
          + str(client.get('sequence', 'unknown')) + ')', flush=True)
    for role, record in payload.get('runtime', {}).items():
        print('运行时 ' + role + ': ' + (str(record.get('version', 'present'))
              if record.get('present') else 'missing'), flush=True)


def _status(ns) -> int:
    """Emit a bounded read-only Fleet status projection.

    This path never starts a provider, opens a browser, prompts for a password,
    or reads runner credentials. A signed-out client still gets a stable JSON
    shape so scripts can distinguish auth state from local configuration.
    """
    from tools.agf_auth import authenticated_client
    from tools.provider_accounts_cli import AccountCliError
    from tools.client_update import runtime

    try:
        origin, machine = _status_origin(ns)
    except CliError as exc:
        payload = {'ok': False, 'command': 'status', 'error': exc.code}
        _emit_status(payload, as_json=ns.json)
        return exc.exit_code

    if ns.user is not None and (not isinstance(ns.user, str) or not 1 <= len(ns.user) <= 254):
        _emit_status({'ok': False, 'error': 'invalid_arguments'}, as_json=ns.json)
        return EXIT_USAGE
    if machine is not None and (not isinstance(machine, str)
                                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', machine)):
        _emit_status({'ok': False, 'command': 'status', 'error': 'invalid_arguments'}, as_json=ns.json)
        return EXIT_USAGE

    base = {
        'ok': True,
        'command': 'status',
        'hub': origin,
        'fleet': {'state': 'signed_out'},
        'machine': {'name': machine, 'configured': isinstance(machine, str) and bool(machine)},
        'client': {key: runtime.client_info()[key] for key in ('version', 'sequence', 'channel', 'managed')},
        'runtime': {},
        'provider_accounts': [],
    }
    for role in runtime.ROLES:
        try:
            record = runtime.read_json(runtime.receipt_path(role))
        except OSError:
            record = None
        if isinstance(record, dict):
            item = {'present': True, 'role': role}
            for key in ('version', 'sequence', 'managed'):
                if key in record:
                    item[key] = record[key]
            if isinstance(record.get('startedAt'), int):
                item['started_at'] = record['startedAt']
        else:
            item = {'present': False, 'role': role}
        base['runtime'][role] = item

    try:
        client, current = authenticated_client(origin)
    except AccountCliError as exc:
        if str(exc) not in {'fleet_login_required', 'http_401'}:
            base['fleet']['state'] = 'unavailable'
            _emit_status({**base, 'ok': False, 'error': str(exc)}, as_json=ns.json)
            return EXIT_UNAVAILABLE
        _emit_status(base, as_json=ns.json)
        return 0

    try:
        current = _status_user(current)
        try:
            profile = client.request('/api/accounts/me', allow_without_ok=True).get('user')
            if isinstance(profile, dict):
                current = _status_user(profile)
        except (AccountCliError, ValueError, TypeError):
            pass
        base['fleet'] = {'state': 'authenticated', 'current_user': current, 'users': [current]}
        if current.get('role') == 'admin':
            try:
                value = client.request('/api/accounts/users', allow_without_ok=True)
                users = value.get('users')
                if not isinstance(users, list) or len(users) > 100:
                    raise ValueError()
                base['fleet']['users'] = [_status_user(row) for row in users]
            except (AccountCliError, ValueError, TypeError):
                # A restricted deployment may hide the admin catalog. Current
                # identity remains useful and is always safe to display.
                base['fleet']['users'] = [current]
        if ns.user:
            needle = ns.user.casefold()
            selected = [row for row in base['fleet']['users']
                        if row['id'].casefold() == needle or row['email'].casefold() == needle]
            if not selected:
                raise CliError('unknown_user', EXIT_UNAVAILABLE)
            base['fleet']['users'] = selected
        if isinstance(machine, str) and machine:
            try:
                value = client.request('/api/machines/' + quote(machine, safe='') + '/provider-accounts')
                rows = value.get('accounts')
                if not isinstance(rows, list) or len(rows) > 200:
                    raise ValueError()
                base['provider_accounts'] = [_status_account(row) for row in rows]
                base['machine']['reachable'] = True
            except (AccountCliError, ValueError, TypeError) as exc:
                base['machine']['reachable'] = False if str(exc) in {'http_404', 'http_503'} else None
                base['machine']['provider_accounts_state'] = 'unavailable'
        _emit_status(base, as_json=ns.json)
        return 0
    except CliError as exc:
        _emit_status({**base, 'ok': False, 'error': exc.code}, as_json=ns.json)
        return exc.exit_code
    finally:
        client.close()


def main(argv: Sequence[str] | None = None) -> int:
    # Redirected Windows streams default to a legacy codepage. Help, account
    # names and JSON receipts have one UTF-8 wire format on every platform.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='strict')
    raw = list(sys.argv[1:] if argv is None else argv)
    as_json = '--json' in (raw[:raw.index('--')] if '--' in raw else raw)
    try:
        ns = build_parser().parse_args(raw)
        if ns.command in {'login', 'logout', 'whoami'}:
            from tools.agf_auth import run
            return run(ns)
        if ns.command == 'status':
            return _status(ns)
        if ns.command == 'doctor':
            return _doctor(ns)
        if ns.command == 'session':
            return _session(ns)
        if ns.action in {'login', 'status', 'info', 'accounts', 'cancel-login'} or ns.family == 'agy':
            return _provider_action(ns)
        return _run_launch(ns)
    except SystemExit as exc:
        return int(exc.code)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - Last CLI boundary always emits a fixed error code.
        raw_code = getattr(exc, 'code', None)
        if raw_code is None and isinstance(exc, ValueError) and len(exc.args) == 1:
            raw_code = exc.args[0]
        code = raw_code if isinstance(raw_code, str) and raw_code in _ERROR_CODES else 'launch_failed'
        exit_code = (exc.exit_code if isinstance(exc, CliError) else
                     EXIT_USAGE if isinstance(exc, ProviderArgumentError) else EXIT_UNAVAILABLE)
        _emit({'ok': False, 'error': code}, as_json=as_json)
        return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
