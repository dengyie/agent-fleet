import {el, button} from './dom.js';

// Public session states only. A running session is not evidence of node health.
const ACTIVITIES = [
  {id:'all', label:'全部状态', matches:() => true},
  {id:'attention', label:'等待处理', matches:row => ['waiting_for_user', 'waiting_for_approval'].includes(row.current_state)},
  {id:'running', label:'运行中', matches:row => row.current_state === 'running'},
  {id:'failed', label:'执行失败', matches:row => row.current_state === 'failed'},
  {id:'resting', label:'已结束或空闲', matches:row => ['idle', 'completed', 'stopped'].includes(row.current_state)},
  {id:'unknown', label:'状态未知', matches:row => !row.current_state || row.current_state === 'unknown'},
];

export function matchesActivity(row, activity) {
  return (ACTIVITIES.find(item => item.id === activity) || ACTIVITIES[0]).matches(row);
}

export function createSessionOverview({onActivityChange, onMachineChange}) {
  const element = el('section', 'native-directory-overview');
  element.setAttribute('aria-label', '已载入会话概览');
  const heading = el('div', 'native-directory-overview-heading'), copy = el('div');
  const scope = el('span', 'meta');
  copy.append(el('strong', null, '会话收件箱'), scope); heading.append(copy);
  const summary = el('div', 'native-directory-summary');
  summary.setAttribute('role', 'group'); summary.setAttribute('aria-label', '会话状态');
  const metrics = ACTIVITIES.map(item => {
    const control = button('', () => onActivityChange(item.id), 'native-directory-metric');
    const count = el('strong', null, '0');
    control.dataset.activity = item.id;
    control.append(el('span', 'meta', item.label), count);
    summary.append(control); return {item, control, count};
  });
  const machines = el('div', 'native-directory-machine-list');
  machines.setAttribute('role', 'group'); machines.setAttribute('aria-label', '按节点定位');
  const allMachines = button('全部电脑', () => onMachineChange(''), 'native-directory-machine');
  machines.append(allMachines);
  const chips = new Map();
  element.append(heading, summary, machines);
  return {element, update({rows, activity, machine, busy, hasMore, readError}) {
    // Patch controls in place so counts and async metadata do not steal focus.
    scope.textContent = busy ? '正在读取目录，计数暂为已载入记录。'
      : readError ? '目录读取中断，仍显示上次已载入记录。'
      : hasMore ? '当前目录尚有未载入记录，统计仅含已载入会话。'
      : '统计仅含当前目录已载入会话；状态以最近同步为准。';
    for (const {item, control, count} of metrics) {
      count.textContent = String(rows.filter(item.matches).length);
      control.setAttribute('aria-pressed', String(item.id === activity));
      control.disabled = busy && !rows.length;
    }
    allMachines.setAttribute('aria-pressed', String(!machine));
    // Keep the selected chip while its server-filtered snapshot is loading.
    if (!rows.length && busy) return;
    const counts = new Map();
    for (const row of rows) if (row.machine_id) counts.set(row.machine_id, (counts.get(row.machine_id) || 0) + 1);
    if (machine && !counts.has(machine)) counts.set(machine, 0);
    for (const [name, count] of counts) {
      let chip = chips.get(name);
      if (!chip) {
        const control = button('', () => onMachineChange(name), 'native-directory-machine');
        control.dataset.machine = name;
        const label = el('strong', null, name), total = el('small');
        control.append(label, total); machines.append(control);
        chip = {control, total}; chips.set(name, chip);
      }
      chip.total.textContent = String(count) + ' 个会话';
      chip.control.setAttribute('aria-pressed', String(name === machine));
    }
    for (const [name, chip] of chips) if (!counts.has(name)) { chip.control.remove(); chips.delete(name); }
  }};
}
