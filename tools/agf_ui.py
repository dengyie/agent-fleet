"""Dependency-free terminal presentation; never performs application actions."""
from __future__ import annotations

import json
import re
import sys
import unicodedata

NAMES = {'agy': 'AGY', 'claude_code': 'Claude Code', 'claude': 'Claude Code',
         'codex': 'Codex', 'pi': 'Pi', 'zcode': 'ZCode', 'hermes': 'Hermes'}
AGY_LOGIN_STATES = frozenset({'starting', 'waiting', 'verifying'})
STATES = {
    'ready': '可用', 'signed_out': '未登录', 'disabled': '已停用',
    'starting': '启动中', 'waiting': '等待授权', 'verifying': '正在验证',
    'authenticated': '已登录', 'configured': '已配置', 'unknown': '未能确认',
    'unavailable': '暂不可用', 'unsupported': '暂不支持', 'missing': '未找到',
    'present': '已发现', 'found': '已找到', 'registered': '已登记',
    'unregistered_or_ambiguous': '当前目录未匹配唯一项目', 'unregistered': '未登记',
    'supported': '支持', 'permissions_unsafe': '权限需要修复',
    'queued': '排队中', 'leased': '已分配', 'running': '运行中', 'paused': '已暂停',
    'succeeded': '已完成', 'failed': '失败', 'cancelled': '已取消', 'expired': '已过期',
    'terminated': '已停止', 'terminated_forced': '已强制停止', 'already_finished': '已结束',
    'no_live_process': '进程已退出', 'verified': '已核验', 'unbound': '尚未绑定',
    'finished': '已结束', 'stopped': '已停止', 'active': '活动中',
}
ERRORS = {
    'chat_local_machine_required': ('终端对话只能连接本机配置的节点。', '检查 --config；远端任务可用 agf agy use --machine。'),
    'chat_binding_changed': ('会话的账号、用户或运行位置发生变化。', '已停止提交，请检查原会话；不要换账号恢复。'),
    'chat_worktree_unverified': ('尚未核验该会话的独立工作目录。', '检查本机 runner 与 control-client 版本及在线状态。'),
    'chat_turn_unconfirmed': ('上一轮尚未结束或结果尚未确认。', '等待当前轮次收尾后再输入。'),
    'chat_original_text_required': ('原操作尚未确认。', '消息请输入完全相同的原文；审批可用 /recover 恢复原答复。'),
    'chat_cancel_unconfirmed': ('尚不能确认本轮取消。', '保留恢复命令，在 Fleet 网页核验原会话状态。'),
    'chat_record_changed': ('另一个终端已更新此会话。', '退出当前观察，重新运行恢复命令。'),
    'chat_record_missing': ('没有找到此用户的本地恢复记录。', '运行 agf agy 创建新的对话，或检查当前 Fleet 登录账号。'),
    'chat_store_full': ('恢复记录已满，未提交新操作。', '先恢复并处理未结束的会话。'),
    'chat_store_busy': ('恢复记录正在由另一个终端更新。', '稍后使用恢复命令继续。'),
    'chat_store_unsafe': ('恢复目录权限或路径不安全。', '检查本机 CLI 私有目录权限。'),
    'chat_store_invalid': ('恢复记录损坏或超过容量限制。', '保留该文件并检查原会话状态。'),
    'chat_input_too_long': ('输入不能超过 2000 字，也不能包含空字符。', '缩短输入后重试。'),
    'chat_input_invalid': ('终端输入不是有效 UTF-8。', '请使用 UTF-8 终端。'),
    'chat_terminal_unavailable': ('无法读取终端键盘输入。', '请在 Windows Terminal 或系统终端中重新打开对话。'),
    'chat_invalid_answer': ('该选项不属于当前审批。', '从当前审批菜单重新选择。'),
    'invalid_arguments': ('参数不正确。', '运行 agf --help 查看用法。'),
    'fleet_login_required': ('尚未登录 Fleet。', '运行 agf login 登录。'),
    'fleet_account_not_saved': ('未找到已保存的 Fleet 账号。', '运行 agf login --select 选择账号，或 agf login --add 添加账号。'),
    'fleet_connection_required': ('尚未配置 Fleet 连接。', '检查 runner.yaml 的 Hub 和节点配置。'),
    'managed_config_unavailable': ('本机受管配置不可用。', '运行 agf doctor 检查配置。'),
    'project_unregistered': ('当前目录尚未登记为项目。', '进入已登记项目目录，或指定 --project。'),
    'project_unregistered_or_ambiguous': ('当前目录未匹配唯一项目。', '指定 --project <项目名>，或在终端运行 agf agy 从菜单选择。'),
    'project_ambiguous': ('当前目录匹配多个项目。', '指定 --project <项目名> 后重试。'),
    'provider_account_not_ready': ('账号尚不可用。', '运行 agf agy login 选择账号并登录。'),
    'profile_not_found_run_login': ('未找到该 AGY 账号。', '运行 agf agy login 添加账号。'),
    'profile_ambiguous_use_account_id': ('存在同名账号。', '运行 agf agy，通过编号选择具体账号。'),
    'account_number_not_found': ('这个编号尚未添加 AGY 账号。', '运行 agf agy accounts 查看编号；先用 agf agy login -N 登录对应编号，默认支持 -1 到 -10。'),
    'account_slots_full': ('AGY 默认最多添加 10 个独立账号。', '运行 agf agy accounts 查看账号；用 agf agy login -1 到 -10 重登已有编号。'),
    'account_slot_unavailable': ('该编号绑定的账号暂不在当前目录中。', '检查 Fleet 登录身份和节点，或运行 agf agy accounts；不会把编号自动换绑到其他账号。'),
    'account_creation_pending': ('有账号创建回执尚未确认。', '请先重新运行原来的 agf agy login -N，恢复该编号的创建，再添加其他账号。'),
    'account_slots_busy': ('另一个终端正在更新账号编号。', '稍后用原命令重试。'),
    'account_slots_store_invalid': ('本机账号编号记录损坏或不匹配。', '保留记录并检查 CLI 私有目录；可用 --account 指定已有账号 ID。'),
    'account_slots_store_unsafe': ('本机账号编号目录权限或路径不安全。', '检查 CLI 私有目录的所有者、权限和符号链接。'),
    'interactive_input_required': ('此操作需要终端输入。', '在终端运行，或显式指定账号和任务参数。'),
    'provider_executable_missing': ('未发现此 Agent 的 CLI。', '安装后运行 agf status 检查。'),
    'provider_status_timeout': ('查询登录状态超时。', '稍后重新运行 status。'),
    'provider_auth_unsupported': ('此 Agent 暂不支持该登录操作。', '运行 agf status 查看支持情况。'),
    'transport_unknown': ('连接中断，操作结果尚未确认。', '保留恢复编号，使用原参数和 --client-token 查询或恢复。'),
    'task_confirmation_required': ('任务需要审批。', '到 Fleet 网页查看并处理审批。'),
    'account_selection_cancelled': ('已取消选择，未提交任务。', ''),
    'project_selection_cancelled': ('已取消项目选择，未提交任务。', ''),
    'task_input_cancelled': ('已取消任务输入，未提交任务。', ''),
    'selection_cancelled': ('已取消选择。', ''),
    'unknown_session': ('未找到可操作的本机会话。', '运行 agf session list 查看会话。'),
    'invalid_session_id': ('会话编号无效。', '运行 agf session show 按编号选择会话。'),
    'launch_failed': ('启动未完成。', '运行 agf doctor 和 agf status 查看原因。'),
    'provider_login_failed': ('Agent 登录未完成。', '查看原生登录提示，或运行对应的 status 命令。'),
    'session_identity_mismatch': ('会话不属于本机 AGF。', '运行 agf session list 重新选择。'),
    'fleet_login_failed': ('Fleet 登录未完成。', '运行 agf login 重试，或用 agf status 检查连接。'),
    'administrator_required': ('当前操作需要 Fleet 管理员账号。', '运行 agf login --select 选择有权限的账号。'),
    'task_wait_timeout': ('本地等待已超时，远端任务仍可能运行。', '到 Fleet 网页查看，或使用原参数和 --client-token 恢复。'),
    'login_command_id_required': ('取消登录需要明确原登录流程。', '在终端运行 agf agy cancel-login 按编号选择；脚本或恢复请求须指定 --account / --profile 和原 --login-command-id。'),
    'provider_login_changed': ('所选登录流程已变化或结束，未提交取消请求。', '运行 agf agy status 查看最新状态，或重新运行 agf agy cancel-login 选择。'),
}


def text(value, *, limit=500, multiline=False):
    """Preserve useful Unicode, escape terminal controls and bidi overrides."""
    return ''.join(c if multiline and c in '\n\t' else
                   json.dumps(c, ensure_ascii=True)[1:-1]
                   if unicodedata.category(c).startswith('C') or c in '\u2028\u2029' else c
                   for c in str(value)[:limit])


def state(value):
    return STATES.get(str(value), text(value or '未能确认'))


def google_identity_label(identity):
    email = identity.get('email') if isinstance(identity, dict) else None
    if (isinstance(email, str) and re.fullmatch(r'[A-Za-z0-9_.+-]{1,64}@[A-Za-z0-9.-]{1,189}\.[A-Za-z]{2,24}', email)
            and identity.get('source') == 'native_login_log' and identity.get('state') == 'last_authenticated'):
        primary = email + '（上次 Google 认证）'
    else:
        primary = 'Google 身份未确认'
    return text(primary)


def google_account_label(row):
    account = text(row.get('account_id', ''), limit=80)
    account_suffix = ' · Fleet ID：' + account if account else ''
    return (google_identity_label(row.get('google_identity')) + ' · 名称：'
            + text(row.get('name', ''), limit=80) + account_suffix)


def agy_account_state(row):
    if row.get('enabled') is not True or row.get('state') == 'disabled':
        return '已停用'
    if row.get('state') == 'failed' and row.get('error') == 'login_expired':
        return '登录已过期，请重新登录'
    return {'ready': '已登录', 'signed_out': '未登录', 'starting': '正在启动登录',
            'waiting': '等待授权', 'verifying': '正在验证', 'failed': '登录失败'}.get(row.get('state'), '状态未知')


class SelectionCancelled(Exception):
    pass


def choose(labels, *, title, prompt='请选择编号', disabled=()):
    print(title, file=sys.stderr)
    for index, label in enumerate(labels, 1):
        print(f'  [{index}] {text(label)}', file=sys.stderr)
    if not sys.stdin.isatty():
        from tools.provider_accounts_cli import AccountCliError
        raise AccountCliError('interactive_input_required')
    while True:
        try:
            print(f'{prompt}（1-{len(labels)}，q 或回车取消）: ', file=sys.stderr, end='', flush=True)
            value = input().strip()
        except (KeyboardInterrupt, EOFError):
            raise SelectionCancelled() from None
        if not value or value.casefold() == 'q':
            raise SelectionCancelled()
        if (len(value) > 4 or not value.isascii() or not value.isdecimal()
                or not 1 <= int(value) <= len(labels)):
            print('请输入列表中的编号，或输入 q 取消。', file=sys.stderr)
            continue
        index = int(value) - 1
        if index in disabled:
            print('该选项不可用，请先登录或选择其他可用选项。', file=sys.stderr)
            continue
        return index


def error(code, *, stream=None):
    stream = stream or sys.stderr
    message, hint = ERRORS.get(code, ('操作未完成。', '查看状态后，使用原命令重试。'))
    print(f'agf: {message} [{text(code, limit=80)}]', file=stream)
    if hint:
        print('  ' + hint, file=stream)


def _fields(rows, stream):
    for label, value in rows:
        if value is not None:
            print(f'  {label}：{text(value)}', file=stream)


def display(payload, *, stream=None):
    """Render only known public receipt fields; never dump arbitrary objects."""
    stream = stream or sys.stdout
    family = NAMES.get(payload.get('agent_family'), 'Agent')
    if payload.get('command') == 'doctor':
        print('本机检查：' + ('就绪' if payload['ok'] else '需要处理以下配置'), file=stream)
        labels = {'config': '配置', 'project': '当前项目', 'terminal': '交互终端',
                  'supervisor': '会话管理', 'spool_key': '采集密钥'}
        _fields([(label, state(payload['checks'].get(key))) for key, label in labels.items()], stream)
        print('Agent 客户端：', file=stream)
        for name, entry in payload.get('agents', {}).items():
            print(f'  {NAMES.get(name, text(name))}：{state(entry.get("executable"))} · 终端{state(entry.get("terminal"))}', file=stream)
        print('  此检查只读取配置；登录与节点在线状态请运行 agf status。', file=stream)
    elif 'auth_state' in payload:
        label = 'API Key 已配置（尚未验证服务）' if payload['auth_state'] == 'configured' else state(payload['auth_state'])
        print(f'{family} 登录状态：{label}', file=stream)
        if payload['auth_state'] == 'signed_out':
            print(f'  运行 agf {"claude" if payload["agent_family"] == "claude_code" else payload["agent_family"]} login 登录。', file=stream)
    elif 'installed' in payload:
        print(f'{family}：' + ('已安装' if payload['installed'] else '未发现 CLI'), file=stream)
        _fields([('版本', payload.get('version') or '未能确认')], stream)
    elif 'session' in payload:
        entry = payload['session']
        print('本机会话', file=stream)
        _fields([('会话', entry.get('session_id')), ('Agent', NAMES.get(entry.get('agent'), entry.get('agent'))),
                 ('节点', entry.get('machine_id')), ('状态', state(entry.get('state'))),
                 ('原生会话绑定', state(entry.get('native_identity_state')))], stream)
    elif 'phase' in payload:
        print(f'{family}：' + ('已启动' if payload['phase'] == 'started' else '已结束'), file=stream)
        _fields([('会话', payload.get('session_id')), ('项目', payload.get('cwd_project')),
                 ('退出码', payload.get('exit_code'))], stream)
        if payload.get('reason'):
            error(payload['reason'], stream=stream)
    elif 'task' in payload:
        task = payload['task']
        print('AGY 任务：' + state(task.get('state')), file=stream)
        _fields([('任务', task.get('task_id')), ('节点', task.get('machine')),
                 ('项目', task.get('project')), ('会话', task.get('session_id'))], stream)
        print('  在 Fleet 网页可查看任务、处理审批或继续会话。', file=stream)
    elif 'user' in payload:
        user = payload['user']
        print('Fleet：已登录', file=stream)
        _fields([('账号', user.get('name') or user.get('email')), ('邮箱', user.get('email')),
                 ('权限', '管理员' if user.get('role') == 'admin' else '用户'), ('Hub', payload.get('hub'))], stream)
        print('  运行 agf login --select 切换已保存账号。', file=stream)
    elif payload.get('action') == 'login':
        print(f'{family}：' + ('登录完成' if payload['ok'] else '登录未完成'), file=stream)
    elif 'status' in payload:
        print('会话：' + state(payload['status']), file=stream)
        _fields([('会话', payload.get('session_id'))], stream)
    elif payload.get('state') == 'signed_out':
        print('Fleet：已退出 CLI 登录。', file=stream)
    elif not payload.get('error'):
        print('agf: 操作已完成。' if payload.get('ok') else 'agf: 操作未完成。', file=stream)
    if payload.get('error'):
        error(payload['error'], stream=stream)


def event(row, *, stream=None):
    stream = stream or sys.stderr
    body = row.get('payload', {})
    if not isinstance(body, dict):
        return
    kind = row.get('kind')
    if kind in {'assistant_message', 'user_message'} and isinstance(body.get('text'), str):
        print(('AGY' if kind == 'assistant_message' else '你') + '：' +
              text(body['text'], limit=65536, multiline=True), file=stream, flush=True)
        if kind == 'assistant_message' and body['text'].strip() == '⚠ Verification Required':
            print('AGY 提示需要 Google 账号验证。请按 Google 官方验证页面完成操作后重试；'
                  '仅重新登录未必能解除限制。进程结束不代表模型请求成功。', file=stream, flush=True)
    elif kind in {'tool_call', 'tool_result'}:
        print(('执行工具' if kind == 'tool_call' else '工具结果') + '：' +
              text(body.get('tool_name') or '工具') +
              (' · ' + state(body['status']) if body.get('status') else ''), file=stream, flush=True)
    elif kind in {'approval_requested', 'permission_requested'}:
        print('需要审批，请到 Fleet 网页处理。', file=stream, flush=True)
