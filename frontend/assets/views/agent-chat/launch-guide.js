import {el, button, link} from './dom.js';

// Local usage guide only. No shell endpoint, node paths or launch authority.
// Code card follows awesome-ui CodeBlock; DOM text keeps commands literal.
export function createLaunchGuide() {
  const guide = el('details', 'native-launch-guide');
  guide.append(el('summary', null, '本机终端 · 启动、登录与状态'));
  const body = el('div', 'native-launch-guide-body');
  body.append(el('p', 'meta', '在对应电脑运行已升级的 agf 客户端。选择操作后复制命令；网页新建会话也可直接使用上方的节点与账号选择器。'));
  const fields = el('div', 'native-launch-fields');
  function select(label, choices) {
    const field = el('label'); field.append(el('span', null, label));
    const input = el('select'); input.setAttribute('aria-label', label);
    for (const [value, text] of choices) {
      const option = el('option', null, text); option.value = value; input.append(option);
    }
    field.append(input); fields.append(field); return input;
  }
  const os = select('终端系统', [['posix', 'macOS / Linux'], ['windows', 'Windows PowerShell']]);
  const agent = select('本机启动 Agent', [['claude', 'Claude Code'], ['codex', 'Codex'], ['agy', 'Google Antigravity'], ['pi', 'Pi'], ['zcode', 'ZCode'], ['hermes', 'Hermes']]);
  const action = select('终端操作', [['start', '启动会话'], ['login', '登录 Agent'], ['status', '查看状态'],
    ['fleet-login', '登录 Fleet'], ['fleet-add', '添加 Fleet 账号'], ['fleet-switch', '切换 Fleet 账号']]);
  const card = el('div', 'native-command-card'), header = el('div', 'native-command-header');
  const language = el('span', 'meta'), code = el('pre'), feedback = el('span', 'meta');
  feedback.setAttribute('role', 'status');
  const copy = button('复制命令', async () => {
    try { await navigator.clipboard.writeText(code.textContent); feedback.textContent = '已复制，请在对应电脑终端执行。'; }
    catch (_) { feedback.textContent = '无法访问剪贴板，请选择命令手动复制。'; }
  });
  header.append(language, copy); card.append(header, code);
  const note = el('p', 'meta'), operationNote = el('p', 'meta');
  operationNote.setAttribute('role', 'status');
  const prerequisites = el('p', 'meta', '需要启用节点 Supervisor、配置 manifest 目录，并在已登记项目内启动；同一路径匹配多个项目时添加 --project 项目名。local-only / no-capture 会话不会同步到网页。');
  const bindingNote = el('p', 'meta', 'Claude Code / Pi 完成精确原生绑定并结束终端后，是否可续聊以页面权限为准；Codex、ZCode、Hermes 的此类交互终端暂不支持网页续聊。');
  const accounts = link('管理节点 Google 账号', '/settings/provider-accounts');
  function update() {
    feedback.textContent = '';
    const windows = os.value === 'windows';
    const fleetAction = action.value.startsWith('fleet-');
    agent.disabled = fleetAction;
    const agy = agent.value === 'agy';
    prerequisites.hidden = bindingNote.hidden = action.value !== 'start' || agy;
    accounts.hidden = fleetAction || !agy;
    const supportedLogin = ['claude', 'codex', 'agy'].includes(agent.value);
    const available = action.value !== 'login' || supportedLogin;
    copy.disabled = !available; card.hidden = !available;
    language.textContent = windows ? 'PowerShell' : 'Shell';
    const executable = windows ? '& "$FleetRelease\\bin\\agf.cmd"' : '"$HOME/.local/share/agent-fleet/client/current/bin/agf"';
    const setup = windows ? `$FleetClient = Join-Path $HOME '.local\\share\\agent-fleet\\client'\n$FleetRelease = Join-Path $FleetClient 'releases\\<selected-version>'` : '';
    const commands = [];
    if (action.value === 'start') {
      if (agy) commands.push('login');
      commands.push(agent.value + (agy ? ' use --profile work -- "检查当前项目，并说明结果"' : ''));
      operationNote.textContent = agy
        ? '将 work 替换为此节点的独立 Google 账号标签，并确认账号已启用且 ready。AGY 通过 Runner / ACP 执行任务，历史、审批和后续对话可在网页查看；这不是原生 TUI。'
        : '在已登记项目目录启动官方交互终端。活动终端在本机输入；网页可查看同步记录和后端允许的控制。';
    } else if (action.value === 'login') {
      if (supportedLogin) commands.push(...(agy ? ['login', 'agy login --profile work'] : [agent.value + ' login']));
      operationNote.textContent = agy
        ? '将 work 替换为 Google 账号标签。同名账号与网页共用；按终端提示打开授权链接并粘贴本次授权结果。登录启动回执不代表 ready，可用“查看状态”确认。'
        : supportedLogin ? '该命令运行官方 Agent 登录，可能更改当前本机原生账号。Fleet 多用户不会为 Claude / Codex 创建隔离的原生账号。'
          : 'agf 尚未提供此 Agent 的原生登录动作，请使用其官方登录方式。可使用“查看状态”检查 Fleet 和客户端信息。';
    } else if (action.value === 'status') {
      commands.push('status --json');
      commands.push(agy ? 'agy status --profile work' : supportedLogin ? agent.value + ' status' : 'run ' + agent.value + ' info');
      operationNote.textContent = '只读查看 Fleet 登录用户、节点、客户端和账号状态，不启动模型或授权。目录可读取不等于节点在线，启动回执存在不等于进程存活。' + (agy ? '将 work 替换为此节点的账号标签；Google 账号管理需要管理员身份。' : '');
    } else {
      commands.push({'fleet-login':'login', 'fleet-add':'login --add', 'fleet-switch':'login --user user@example.com'}[action.value]);
      operationNote.textContent = action.value === 'fleet-switch'
        ? '将 user@example.com 替换为已保存在此电脑的 Fleet 用户邮箱或 ID；验证成功后切换，保留其他已登录用户。'
        : action.value === 'fleet-add' ? '添加另一个 Fleet 用户并保留已有登录。浏览器只授权当前实际登录的用户；如需其他身份，先在网页切换到目标账号。'
          : '已有有效登录会直接复用；否则打开 Fleet 网页授权。SSH / 无桌面环境可追加 --no-browser，在另一台设备打开显示的地址。';
    }
    const project = action.value === 'start' ? (windows ? "Set-Location 'C:\\path\\to\\registered\\project'" : 'cd /path/to/registered/project') : '';
    const doctor = action.value === 'start' ? (windows ? 'py -3 -X utf8 "$FleetRelease\\tools\\agf.py" doctor --json' : 'python3 "$HOME/.local/share/agent-fleet/client/current/tools/agf.py" doctor --json') : '';
    code.textContent = available ? [setup, doctor, project, ...commands.map(command => executable + ' ' + command)].filter(Boolean).join('\n') : '';
    note.textContent = windows
      ? '先把 <selected-version> 替换为节点实际选中的客户端版本。使用已安装 Fleet 依赖的 Python；如服务使用独立解释器，请设置 AGF_PYTHON。不要假定 Windows 存在 current 链接。'
      : '确认 current 指向已安装的客户端版本，Python 已安装 Fleet 依赖。' + (action.value === 'start' ? '请替换已登记项目的路径。' : '');
  }
  os.addEventListener('change', update); agent.addEventListener('change', update); action.addEventListener('change', update); update();
  body.append(fields, operationNote, card, feedback, note, accounts, prerequisites, bindingNote,
    el('p', 'meta', 'Fleet 登录、官方 Agent 登录与 AGY Google 账号是不同身份。'));
  guide.append(body); return guide;
}
