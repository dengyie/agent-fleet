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
    'provider_auth_unsupported', 'provider_status_timeout',
    'interactive_input_required',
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
        parse_raw, account_number = _extract_negative_account_number(raw, split)
        parse_split = parse_raw.index('--') if '--' in parse_raw else len(parse_raw)
        parsed = super().parse_args(parse_raw[:parse_split], namespace)
        if account_number is not None:
            parsed.account_number = account_number
        parsed.provider_args = raw[split + 1:] if split < len(raw) else []
        if parsed.command in {'doctor', 'session', 'login', 'logout', 'whoami', 'status'}:
            if split < len(raw):
                raise CliError('invalid_arguments')
            return parsed
        family = canonical_family(parsed.family)
        if family not in PROFILES or not PROFILES[family].executable:
            raise CliError('unknown_agent_family')
        parsed.family = family
        if parsed.acp and (family != 'agy' or parsed.action not in {'login', 'cancel-login'}):
            raise CliError('invalid_arguments')
        if parsed.account_number is not None and (
                family != 'agy' or parsed.action not in (None, 'chat', 'login') or parsed.profile is not None
                or parsed.account is not None or parsed.native_default or parsed.client_token is not None):
            raise CliError('invalid_arguments')
        if parsed.native_default and (family != 'agy' or parsed.action not in (None, 'use', 'chat')
                                      or parsed.profile is not None or parsed.account is not None):
            raise CliError('invalid_arguments')
        local_action = parsed.action in {'login', 'status', 'info', 'accounts', 'cancel-login'}
        if parsed.action in {'chat', 'resume'} and family != 'agy':
            raise CliError('invalid_arguments')
        agy_use = family == 'agy' and parsed.action in {None, 'use', 'chat', 'resume'}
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
    parser = _Parser(prog='agf', description='Agent Fleet 本机 CLI；直接运行 agf 打开操作菜单')
    sub = parser.add_subparsers(dest='command', required=True)
    for name, family in [('run', None), *_ALIASES.items()]:
        command = sub.add_parser(name, help='启动 Agent；查看信息或管理登录',
                                 epilog='原生 AGY：agf agy -1 / -2；继续原生会话：agf agy -1 -- --continue。'
                                        '登录：agf agy login -1 … -10（空位新增，已有账号重登）；一次任务：agf agy use -- "任务"。'
                                        'Agent 参数或 AGY 一次任务内容放在 -- 后；旧 Fleet 对话入口：agf agy chat / resume。')
        if family is None:
            command.add_argument('family')
        else:
            command.set_defaults(family=family)
        command.add_argument('--config', type=Path, default=None)
        command.add_argument('--mode', choices=('managed', 'local-only'))
        command.add_argument('--project')
        command.add_argument('--session-id', help='本机会话 ID；AGY resume 使用退出时显示的 chat_ 恢复记录 ID')
        command.add_argument('--json', action='store_true', help='输出 JSON，便于脚本处理')
        command.add_argument('--no-capture', action='store_true')
        command.add_argument('action', nargs='?', choices=('use', 'chat', 'resume', 'login', 'status', 'info', 'accounts', 'cancel-login'))
        command.add_argument('--profile', help='Agy 独立账号名称；省略时交互选择')
        command.add_argument('--account', help='已有 Agy account_id；与 --profile 互斥')
        command.add_argument('account_number', nargs='?', type=_negative_account_number,
                             help=argparse.SUPPRESS)
        command.add_argument('--native-default', action='store_true',
                             help='显式使用目标节点 AGY 原生默认登录；与 --profile / --account 互斥')
        command.add_argument('--acp', action='store_true',
                             help='显式使用旧 Fleet ACP 登录流程（AGY 原生登录默认不走 ACP）')
        command.add_argument('--hub', help='Fleet HTTPS 地址；默认读取本机 runner.yaml 的 hub')
        command.add_argument('--machine', help='目标节点；默认读取本机 runner.yaml 的 machine')
        command.add_argument('--operator', help='校验已登录 Fleet 邮箱；请先执行 agf login')
        command.add_argument('--client-token', help='响应丢失时用原 token 和原参数恢复')
        command.add_argument('--login-command-id', help='取消/恢复 Agy 原登录流程；省略时在终端按编号选择')
        command.add_argument('--device-auth', action='store_true', help='Codex 设备码登录')
        command.add_argument('--detach', action='store_true', help='Agy 任务受理后返回；默认等待任务结果')
    for action in ('login', 'logout', 'whoami'):
        auth = sub.add_parser(action, help='Fleet 账号登录、退出或查看当前身份')
        auth.add_argument('--hub', help='Fleet HTTPS origin；默认读取 runner.yaml')
        auth.add_argument('--config', type=Path, default=None)
        auth.add_argument('--json', action='store_true')
        if action == 'logout':
            auth.add_argument('--all', action='store_true', help='退出本 Hub 所有已保存的 CLI 账号')
        if action == 'login':
            auth.add_argument('--add', action='store_true', help='添加另一个 Fleet 账号，保留已有登录')
            auth.add_argument('--select', action='store_true', help='按编号切换已保存的 Fleet 账号')
            auth.add_argument('--user', help='切换到本机已保存的账号邮箱或 ID')
            auth.add_argument('--method', choices=('browser', 'password'), default='browser', help='默认使用浏览器授权')
            auth.add_argument('--operator', help='密码登录时的 Fleet 用户名或邮箱')
            auth.add_argument('--no-browser', action='store_true', help='显示授权地址，在另一台设备浏览器打开')
    status = sub.add_parser('status', help='查看登录态、AGF 版本和信息、本机 Agent CLI 与账号状态')
    status.add_argument('--hub', help='Fleet HTTPS origin；默认读取 runner.yaml')
    status.add_argument('--config', type=Path, default=None)
    status.add_argument('--machine', help='目标节点；默认读取 runner.yaml 的 machine')
    status.add_argument('--user', help='查看本机已保存的 Fleet 账号（邮箱或 ID），不切换登录')
    status.add_argument('--json', action='store_true')
    doctor = sub.add_parser('doctor', help='检查本机配置和就绪情况')
    doctor.add_argument('--config', type=Path, default=DEFAULT_CONFIG_PATH)
    doctor.add_argument('--json', action='store_true')
    session = sub.add_parser('session', help='列出、查看或停止本机 agf 会话')
    session_sub = session.add_subparsers(dest='session_command', required=True)
    for action in ('list', 'show', 'stop'):
        command = session_sub.add_parser(action)
        if action != 'list':
            command.add_argument('session_id', nargs='?', help='省略时按编号选择会话')
        command.add_argument('--config', type=Path, default=DEFAULT_CONFIG_PATH)
        command.add_argument('--json', action='store_true')
    return parser


def _negative_account_number(value: str) -> int:
    """Parse the concise ``agf agy login -1`` selector without accepting -0."""
    if (not 2 <= len(value) <= 4 or value[0] != '-' or value[1] == '0'
            or not value[1:].isascii() or not value[1:].isdecimal()):
        raise argparse.ArgumentTypeError('invalid account number')
    number = int(value[1:])
    if number < 1 or number > 200:
        raise argparse.ArgumentTypeError('invalid account number')
    return -number


_ACCOUNT_SELECTOR_VALUE_OPTIONS = frozenset({
    '--config', '--mode', '--project', '--session-id', '--profile', '--account',
    '--hub', '--machine', '--operator', '--client-token', '--login-command-id',
})


def _extract_negative_account_number(raw: list[str], split: int) -> tuple[list[str], int | None]:
    """Remove the selector before argparse sees it on Python versions that reject
    negative-looking positionals after optional flags. Option values remain literal,
    so ``--profile -1`` continues to mean a profile named ``-1``.
    """
    if not raw or (raw[0] not in _ALIASES and raw[0] != 'run'):
        return raw, None
    prefix = raw[:split]
    kept, selector = [], None
    expects_value = False
    for token in prefix:
        if expects_value:
            kept.append(token)
            expects_value = False
            continue
        if token in _ACCOUNT_SELECTOR_VALUE_OPTIONS:
            kept.append(token)
            expects_value = True
            continue
        if token.startswith('-') and not token.startswith('--'):
            try:
                value = _negative_account_number(token)
            except argparse.ArgumentTypeError:
                kept.append(token)
                continue
            if selector is not None:
                raise CliError('invalid_arguments')
            selector = value
            continue
        kept.append(token)
    return kept + raw[split:], selector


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
    else:
        from tools.agf_ui import display
        display(payload, stream=output)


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
        _emit(_receipt_payload(receipt, project), as_json=ns.json, stream=sys.stderr)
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
    from tools import agf_ui as ui
    if ns.session_command != 'list' and ns.session_id is not None:
        _validate_session_id(ns.session_id)
    try:
        cfg = _load_cfg(ns.config.expanduser())
        if not cfg.managed_enabled:
            raise ValueError()
    except Exception:  # noqa: BLE001 - Keep configuration failures redacted at the CLI boundary.
        raise CliError('managed_config_unavailable', EXIT_CONFIG) from None
    root = Path(cfg.supervisor_manifest_dir)
    if ns.session_command == 'list' or ns.session_id is None:
        rows = []
        # Only owned AGF manifests may enter a menu. Selected actions re-read
        # and validate the original file before crossing Supervisor authority.
        for path in sorted(root.glob('runner_*cli_*.json')):
            if len(rows) >= 200:
                break
            try:
                if path.is_symlink():
                    continue
                with path.open('rb') as source:
                    raw = source.read(32769)
                if len(raw) > 32768:
                    continue
                item = ManagedSessionManifest.from_json(raw.decode('utf-8'))
                _validate_session_id(item.session_id)
                if (path.stem != item.session_id or item.machine_id != cfg.machine
                        or item.capability_manifest.get('launch_origin') != 'agf'):
                    continue
                rows.append({'session_id': item.session_id, 'agent': item.agent, 'state': item.state})
            except (OSError, ValueError, TypeError):
                continue
        labels = [ui.NAMES.get(row['agent'], row['agent']) + ' · ' + ui.state(row['state']) +
                  ' · ' + row['session_id'] for row in rows]
        if ns.session_command == 'list':
            if ns.json:
                _emit({'ok': True, 'sessions': rows}, as_json=True)
            else:
                print('本机 AGF 会话')
                for index, label in enumerate(labels, 1):
                    print(f'  [{index}] {ui.text(label)}')
                print('  运行 agf session show 查看，或 agf session stop 选择要停止的会话。'
                      if rows else '  尚未发现本机 AGF 会话。')
            return 0
        if not rows:
            raise CliError('unknown_session', EXIT_UNAVAILABLE)
        if not sys.stdin.isatty():
            raise CliError('interactive_input_required', EXIT_UNAVAILABLE)
        selected = ui.choose(labels, title='本机 AGF 会话', prompt='请选择会话编号')
        ns.session_id = rows[selected]['session_id']
    path = root / (ns.session_id + '.json')
    try:
        if path.is_symlink():
            raise ValueError()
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



def main(argv: Sequence[str] | None = None) -> int:
    # Redirected Windows streams default to a legacy codepage. Help, account
    # names and JSON receipts have one UTF-8 wire format on every platform.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='strict')
    raw = list(sys.argv[1:] if argv is None else argv)
    as_json = '--json' in (raw[:raw.index('--')] if '--' in raw else raw)
    try:
        from tools import agf_ui as ui
        if not raw:
            if not sys.stdin.isatty():
                build_parser().print_help()
                return 0
            choices = [('使用 AGY（选择账号并持续对话）', ['agy']),
                       ('使用 Claude Code', ['claude']), ('使用 Codex', ['codex']),
                       ('查看登录、客户端和节点状态', ['status']),
                       ('Fleet 登录', ['login']), ('切换 Fleet 账号', ['login', '--select']),
                       ('查看 AGY 账号', ['agy', 'accounts']), ('查看本机会话', ['session', 'list']),
                       ('检查本机配置', ['doctor']),
                       ('取消等待中的 AGY 登录', ['agy', 'cancel-login'])]
            selected = ui.choose([label for label, _ in choices], title='AGF 操作菜单')
            raw = choices[selected][1]
        ns = build_parser().parse_args(raw)
        if ns.command in {'login', 'logout', 'whoami'}:
            from tools.agf_auth import run
            return run(ns)
        if ns.command == 'status':
            from tools.agf_status import run
            return run(ns)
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
    except ui.SelectionCancelled:
        ui.error('selection_cancelled')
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
