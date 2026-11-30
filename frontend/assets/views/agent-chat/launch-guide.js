import {el, button} from './dom.js';

// Local usage guide only. No shell endpoint, node paths or launch authority.
// Code card follows awesome-ui CodeBlock; DOM text keeps commands literal.
export function createLaunchGuide() {
  const guide = el('details', 'native-launch-guide');
  guide.append(el('summary', null, '在本机终端启动，再到网页查看'));
  const body = el('div', 'native-launch-guide-body');
  body.append(el('p', 'meta', '使用已升级的 Fleet 客户端，在对应电脑的终端运行 agf。网页发送仍使用上方的节点任务入口。'));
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
  const agent = select('本机启动 Agent', [['claude', 'Claude Code'], ['codex', 'Codex'], ['pi', 'Pi'], ['zcode', 'ZCode'], ['hermes', 'Hermes']]);
  const card = el('div', 'native-command-card'), header = el('div', 'native-command-header');
  const language = el('span', 'meta'), code = el('pre'), feedback = el('span', 'meta');
  feedback.setAttribute('role', 'status');
  const copy = button('复制命令', async () => {
    try { await navigator.clipboard.writeText(code.textContent); feedback.textContent = '已复制，请在对应电脑终端执行。'; }
    catch (_) { feedback.textContent = '无法访问剪贴板，请选择命令手动复制。'; }
  });
  header.append(language, copy); card.append(header, code);
  const note = el('p', 'meta');
  function update() {
    feedback.textContent = '';
    const windows = os.value === 'windows';
    language.textContent = windows ? 'PowerShell' : 'Shell';
    code.textContent = windows
      ? `$FleetClient = Join-Path $HOME '.local\\share\\agent-fleet\\client'\n$FleetRelease = Join-Path $FleetClient 'releases\\<selected-version>'\npy -3 -X utf8 "$FleetRelease\\tools\\agf.py" doctor --json\nSet-Location 'C:\\path\\to\\registered\\project'\n& "$FleetRelease\\bin\\agf.cmd" ${agent.value}`
      : `python3 "$HOME/.local/share/agent-fleet/client/current/tools/agf.py" doctor --json\ncd /path/to/registered/project\n"$HOME/.local/share/agent-fleet/client/current/bin/agf" ${agent.value}`;
    note.textContent = windows
      ? '先把 <selected-version> 替换为节点实际选中的客户端版本，并替换项目路径。使用已安装 Fleet 依赖的 Python；如服务使用独立解释器，请设置 AGF_PYTHON。不要假定 Windows 存在 current 链接。'
      : '先替换已登记项目的路径，并确认 current 指向已安装的客户端版本；Python 需要已安装 Fleet 依赖。';
  }
  os.addEventListener('change', update); agent.addEventListener('change', update); update();
  body.append(fields, card, feedback, note,
    el('p', 'meta', '需要启用节点 Supervisor、配置 manifest 目录，并在已登记项目内启动；同一路径匹配多个项目时添加 --project 项目名。local-only / no-capture 会话不会同步到网页。'),
    el('p', 'meta', '活动终端在本机交互，网页仅显示记录和当前允许的生命周期控制。Claude Code / Pi 完成精确原生绑定并结束终端后，是否可续聊以页面权限为准；Codex、ZCode、Hermes 的此类终端暂不支持网页续聊。AGY 请使用网页任务与 Google 账号入口。'));
  guide.append(body); return guide;
}
