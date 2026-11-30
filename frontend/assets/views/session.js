/* frontend/assets/views/session.js — 受控会话时间线详情视图（Task 11）
 *
 * 只按授权 API（/api/sessions/<id>、<id>/events、<id>/policy-signals）经过
 * api/contracts.js 校验的公开模型渲染。不直接发起任何 HTTP 长连接或页面跳转，
 * 不访问全局运行时配置；完整源记录通过 source_record 字符串展示——
 * 所有动态文本一律 textContent。
 *
 * 显式布局：
 *   - 头部：session_id + managed / capture_quality / control_capability 徽章；
 *   - 事件时间线：逐 kind 展开该 kind 的公开字段（session_metadata /
 *     user_message / assistant_message / tool_call / tool_result /
 *     process_spawn / process_exit / step_start / step_end / session_close /
 *     quality / gap / supervisor 状态跃迁）；
 *   - 采集缺口（capture_gap）专属渲染：缺口即降级，不使用成功态样式；
 *   - 控制状态（queued / executing / succeeded / already_finished / failed /
 *     expired / rejected）经显式白名单映射 + 文本呈现，绝不把状态名拼进 class；
 *   - 策略信号面板（有界）；空态 / 加载态 / 错误态明确。
 *
 * 边界：
 *   - MAX_EVENT_RENDER / MAX_SIGNAL_RENDER / MAX_TEXT_RENDER 三段有界；
 *   - 每个事件 payload 只拼契约白名单字段，嵌套容器直接丢弃；
 *   - navigation 一律 pagePath(...) 编码。
 */

import { pagePath } from '../routes.js';
import { uiIcon } from '../routes.js';
import { renderSourceControl } from '../ui/source-control.js';
import { mountHandoffPanel } from './session-handoff.js';
import { renderQuestions, disposeQuestions, suspendQuestions } from './session-questions.js';
import { sessionAccessLabel } from '../ui/session-labels.js';
import { sessionControls, sessionProvenance } from '../ui/session-capabilities.js';

var MSG_LOADING = '加载中…';
var MSG_ERROR = '加载失败：';
var MSG_NO_EVENTS = '暂无事件';
var MSG_NO_SIGNALS = '暂无策略信号';
var MSG_NO_CONTROL = '无控制记录';
var MSG_NO_SESSION = '会话不存在或已过期';
var MSG_CONTROL_UNAVAILABLE = '无可用控制动作';
var FIVE_CONTROL_ACTIONS = [
  'pause_session', 'resume_session', 'terminate_session',
  'quarantine_session', 'cancel_attempt',
];
var MAX_TURN_TEXT = 2000;
var MAX_VISIBLE_PROFILES = 32;
var MAX_EVENT_RENDER = 300;  // 每会话事件展示上限（按时间线有界）
var MAX_SIGNAL_RENDER = 50;
var MAX_TEXT_RENDER = 2000; // 单条消息文本展示边界
var MAX_RESULT_RENDER = 4000;

/* -- 事件 kind → 可见文案标签（与 session_schema.EVENT_KINDS 对齐） ---------- */

var KIND_LABELS = {
  source_record: '源事件记录',
  session_start: '会话开始',
  session_metadata: '会话元数据',
  user_message: '用户消息',
  assistant_message: '助手消息',
  tool_call: '工具调用',
  tool_result: '工具结果',
  process_spawn: '进程启动',
  process_exit: '进程退出',
  step_start: '步骤开始',
  step_end: '步骤结束',
  session_close: '会话关闭',
  capture_quality_changed: '采集质量变化',
  capture_gap: '采集缺口',
  policy_signal: '策略信号',
  supervisor_state_changed: '监督状态变化',
  agent_state_changed: 'Agent 状态变化',
  interaction_request: '问题请求',
  interaction_response: '问题回答',
};
var AGENT_STATE_LABELS = {running: '运行中', waiting_for_user: '等待用户回答',
  waiting_for_approval: '等待审批', idle: '空闲', completed: '已完成',
  failed: '失败', stopped: '已停止', unknown: '未知'};
var KIND_FALLBACK_LABEL = '会话事件';

/* -- 控制状态白名单：状态名永远不进 class，只进 textContent ------------------ */

var CONTROL_STATE_CLASS = {
  'queued': 'st-queued',
  'delivered': 'st-running',
  'accepted': 'st-running',
  'executing': 'st-running',
  'succeeded': 'st-succeeded',
  'already_finished': 'st-succeeded',
  'failed': 'st-failed',
  'rejected': 'st-failed',
  'expired': 'st-expired',
};
var CONTROL_STATE_FALLBACK_CLASS = 'st-unknown';

function controlStateClass(stateText) {
  var key = String(stateText);
  if (Object.prototype.hasOwnProperty.call(CONTROL_STATE_CLASS, key)) {
    return CONTROL_STATE_CLASS[key];
  }
  return CONTROL_STATE_FALLBACK_CLASS;
}

/* -- 采集质量档位（三档枚举，绝不虚标高档） ------------------------------------- */

function qualityLabel(quality) {
  var q = String(quality || '');
  if (q === 'exact') {
    return '精确';
  }
  if (q === 'structured') {
    return '结构化';
  }
  return '略采样'; // exact/structured 以外的未知值一律显示略采样
}

/* -- DOM 安全写入 ------------------------------------------------------------ */

function h(tag, className, text) {
  var el = document.createElement(tag);
  if (className) {
    el.setAttribute('class', className);
  }
  if (text !== undefined && text !== null && String(text) !== '') {
    el.textContent = String(text);
  }
  return el;
}

function removeAllChildren(el) {
  while (el.firstChild) {
    el.removeChild(el.firstChild);
  }
}

function firstBoundTaskId(events) {
  if (!Array.isArray(events)) {
    return '';
  }
  for (var i = 0; i < events.length; i += 1) {
    var ev = events[i];
    var payload = ev && ev.payload;
    if (payload && typeof payload.task_id === 'string' && payload.task_id) {
      return payload.task_id;
    }
  }
  return '';
}

function ellipsis(v, limit) {
  if (typeof v !== 'string') {
    return null;
  }
  var s = v.slice(0, limit);
  if (v.length > limit) {
    s = s + '…';
  }
  return s;
}

function fullText(text, previewLimit) {
  if (text.length <= previewLimit) {
    return h('pre', 'session-event-text', text);
  }
  var details = h('details', 'session-full-text');
  details.appendChild(h('summary', null, text.slice(0, previewLimit) + '… 展开全文（' + text.length + ' 字符）'));
  details.appendChild(h('pre', 'session-event-text', text));
  return details;
}

function metaTime(ts) {
  // RFC3339 高度敏感：直接展示截断字符串，绝不格式化数字。
  if (typeof ts !== 'string' || !ts) {
    return '';
  }
  return ts.slice(0, 23);
}

function sessionHeading(sessionId) {
  var heading = h('h1', 'session-heading');
  heading.appendChild(uiIcon('terminal', { size: 20 }));
  heading.appendChild(h('span', null, '会话 ' + String(sessionId)));
  return heading;
}

function toolCallTone(kind, status) {
  var raw = (typeof status === 'string') ? status.trim().toLowerCase() : '';
  if (raw === 'error' || raw === 'failed' || raw === 'fail' ||
      raw === 'timeout' || raw === 'timed_out' || raw === 'cancelled' ||
      raw === 'canceled') {
    return 'error';
  }
  if (raw === 'ok' || raw === 'completed' || raw === 'success' ||
      raw === 'succeeded' || raw === 'done') {
    return 'success';
  }
  if (raw === 'started' || raw === 'running' || raw === 'in_progress' ||
      raw === 'pending') {
    return 'running';
  }
  if (kind === 'tool_call' && !raw) {
    return 'running';
  }
  return 'unknown';
}

/* -- 头部徽标 ---------------------------------------------------------------- */

function renderBadges(host, session) {
  var badges = h('div', 'session-badges');
  badges.appendChild(h('span', 'badge ' +
    (session.managed ? 'badge-managed' : 'badge-unmanaged'),
    sessionAccessLabel(session)));
  badges.appendChild(h('span', 'badge badge-quality',
    '采集 ' + qualityLabel(session.capture_quality)));
  if (session.managed || session.adoption_status) {
    badges.appendChild(h('span', 'badge badge-control ' +
      controlStateClass(session.control_capability),
      session.control_capability === 'available' ? '可控制' : '控制不可用'));
  }
  if (typeof session.status === 'string' && session.status) {
    badges.appendChild(h('span', 'badge badge-status', session.status));
  }
  var provenance = sessionProvenance(session);
  if (provenance.origin) {
    badges.appendChild(h('span', 'badge badge-provenance', provenance.origin));
  }
  if (provenance.terminal) {
    badges.appendChild(h('span', 'badge badge-provenance', provenance.terminal));
  }
  if (provenance.identity) {
    host.appendChild(h('p', 'meta session-provenance-note', provenance.identity));
  }
  host.appendChild(badges);
  host.appendChild(h('p', 'session-agent-state',
    'Agent：' + (AGENT_STATE_LABELS[session.current_state] || '未知') +
    ' · 来源 ' + (session.state_source || 'unknown') + ' · 置信度 ' + (session.state_confidence || 'low')));
  if (session.current_state === 'waiting_for_user') {
    host.appendChild(h('p', 'meta', '请查看问题卡片或追加用户回合。'));
  }
  if (session.current_state === 'waiting_for_approval') {
    host.appendChild(h('p', 'meta', '请检查对应审批请求后决定；状态展示不会自动放行。'));
  }
}

/* -- 事件时间线（有界） ------------------------------------------------------ */

function renderEventList(host, events) {
  var all = Array.isArray(events) ? events : [];
  var shown = all.slice(0, MAX_EVENT_RENDER);
  if (shown.length === 0) {
    host.appendChild(h('p', 'empty', MSG_NO_EVENTS));
    return;
  }
  var list = h('ul', 'session-timeline');
  var sequences = new Set();
  for (var i = 0; i < shown.length; i += 1) {
    var row = renderEventRow(shown[i]);
    if (sequences.has(String(shown[i].sequence))) row.id += '-cursor-' + shown[i].cursor;
    sequences.add(String(shown[i].sequence));
    list.appendChild(row);
  }
  host.appendChild(list);
  if (all.length > MAX_EVENT_RENDER) {
    host.appendChild(h('p', 'meta', '仅显示最近 ' +
      String(MAX_EVENT_RENDER) + ' 条事件'));
  }
}

function renderEventRow(ev) {
  var li = h('li', 'session-event');
  li.id = 'session-event-' + ev.sequence;
  li.tabIndex = -1;
  var kindName = KIND_LABELS[ev.kind] || KIND_FALLBACK_LABEL;
  var left = h('span', 'session-event-kind', kindName);
  li.appendChild(left);

  var seqEl = (typeof ev.sequence === 'number' || typeof ev.sequence === 'string') ?
    h('span', 'session-event-seq', '#' + String(ev.sequence)) : null;
  if (seqEl) {
    li.appendChild(seqEl);
  }
  if (typeof ev.emitted_at === 'string' && ev.emitted_at) {
    li.appendChild(h('span', 'session-event-time', metaTime(ev.emitted_at)));
  }

  var quality = qualityLabel(ev.capture_quality);
  if (ev.capture_quality === 'exact' || ev.capture_quality === 'structured') {
    li.appendChild(h('span', 'session-event-q', quality));
  }

  var body = renderPayloadBody(ev);
  if (body) {
    var wrap = h('div', 'session-event-body');
    for (var b = 0; b < body.length; b += 1) {
      wrap.appendChild(body[b]);
    }
    li.appendChild(wrap);
  }
  return li;
}

/* -- 载荷渲染：逐 kind 白名单 --------------------------------------------- */

function renderPayloadBody(ev) {
  var kind = ev.kind;
  var p = ev.payload || {};
  if (p === null || typeof p !== 'object') {
    return null;
  }
  var nodes = [];
  if (kind === 'agent_state_changed') {
    return [h('p', null, (AGENT_STATE_LABELS[p.state] || '未知') +
      ' · ' + p.source + ' · ' + p.confidence + ' · ' + p.reason)];
  }
  if (kind === 'interaction_request') return [h('p', null, p.prompt)];
  if (kind === 'interaction_response') return [h('p', null, '回答 ' + p.request_id +
    ' · ' + (Array.isArray(p.selected) ? p.selected.join(', ') : p.selected || '') + ' ' + (p.text || ''))];
  function textNode(text) {
    var s = ellipsis(text, MAX_TEXT_RENDER);
    if (s) {
      nodes.push(fullText(text, MAX_TEXT_RENDER));
    }
  }
  function resultNode(text) {
    var s = ellipsis(text, MAX_RESULT_RENDER);
    if (s) {
      nodes.push(fullText(text, MAX_RESULT_RENDER));
    }
  }

  if (kind === 'source_record') {
    var source = h('details', 'session-source-record');
    source.appendChild(h('summary', null, '查看源事件' + (p.is_complete === false ? '（续片）' : '')));
    source.appendChild(h('pre', 'session-event-text', p.text || ''));
    nodes.push(source);
    return nodes;
  }
  if (kind === 'user_message' || kind === 'assistant_message') {
    textNode(p.text);
    return nodes;
  }
  if (kind === 'tool_call' || kind === 'tool_result') {
    var toolStatus = toolCallTone(kind, p.status);
    var badgeClass = 'tool-call-badge tool-call-running';
    if (toolStatus === 'success') {
      badgeClass = 'tool-call-badge tool-call-success';
    } else if (toolStatus === 'error' || toolStatus === 'unknown') {
      badgeClass = 'tool-call-badge tool-call-error';
    }
    var badge = h('div', badgeClass);
    var head = h('div', 'tool-call-head');
    var iconWrap = h('span', 'tool-call-icon');
    iconWrap.appendChild(uiIcon('tool', { size: 13 }));
    head.appendChild(iconWrap);
    var line = '';
    if (typeof p.tool_name === 'string') {
      line = p.tool_name;
    }
    if (typeof p.call_id === 'string') {
      line = line ? line + ' · ' + p.call_id : p.call_id;
    }
    head.appendChild(h('span', 'tool-name', line || 'tool'));
    var statusWrap = h('span', 'tool-call-status');
    var rawStatus = (typeof p.status === 'string' && p.status) ? p.status : '';
    if (toolStatus === 'success') {
      statusWrap.appendChild(uiIcon('check-circle', { size: 12 }));
      statusWrap.appendChild(document.createTextNode(' Success' +
        (rawStatus ? ' · ' + rawStatus : '')));
    } else if (toolStatus === 'error') {
      statusWrap.appendChild(uiIcon('circle-x', { size: 12 }));
      statusWrap.appendChild(document.createTextNode(' Failed' +
        (rawStatus ? ' · ' + rawStatus : '')));
    } else if (toolStatus === 'unknown') {
      statusWrap.appendChild(uiIcon('alert-triangle', { size: 12 }));
      statusWrap.appendChild(document.createTextNode(' 未知' +
        (rawStatus ? ' · ' + rawStatus : '')));
    } else {
      statusWrap.appendChild(uiIcon('loader', { size: 12, className: 'spin' }));
      statusWrap.appendChild(document.createTextNode(' Running' +
        (rawStatus ? ' · ' + rawStatus : '')));
    }
    head.appendChild(statusWrap);
    badge.appendChild(head);
    if (typeof p.arguments === 'string' && p.arguments) {
      var argsBlock = fullText(p.arguments, MAX_TEXT_RENDER);
      badge.appendChild(argsBlock);
    }
    if (typeof p.result === 'string' && p.result) {
      var outBlock = fullText(p.result, MAX_RESULT_RENDER);
      badge.appendChild(outBlock);
    }
    nodes.push(badge);
    return nodes;
  }
  if (kind === 'capture_gap') {
    var gap = '采集缺口';
    if (typeof p.start_sequence === 'number' &&
        typeof p.end_sequence === 'number') {
      gap += ' seq ' + String(p.start_sequence) + '…' +
        String(p.end_sequence);
    }
    if (typeof p.reason === 'string' && p.reason) {
      gap += ' · ' + p.reason;
    }
    nodes.push(h('div', 'gap', gap));
    return nodes;
  }
  if (kind === 'capture_quality_changed') {
    var change = '采集质量 ' + qualityLabel(p.old_quality) + ' → ' +
      qualityLabel(p.new_quality);
    nodes.push(h('div', 'quality-change', change));
    return nodes;
  }
  if (kind === 'process_spawn' || kind === 'process_exit') {
    var parts = [];
    if (typeof p.process_family === 'string') {
      parts.push(p.process_family);
    }
    if (kind === 'process_exit' && typeof p.exit_code === 'number') {
      parts.push('exit ' + String(p.exit_code));
    }
    if (typeof p.reason === 'string' && p.reason) {
      parts.push(p.reason);
    }
    if (parts.length) {
      nodes.push(h('div', 'process-line', parts.join(' · ')));
    }
    return nodes;
  }
  if (kind === 'step_start' || kind === 'step_end') {
    var parts2 = [];
    if (typeof p.step_name === 'string') {
      parts2.push(p.step_name);
    }
    if (kind === 'step_end' && typeof p.status === 'string') {
      parts2.push(p.status);
    }
    if (parts2.length) {
      nodes.push(h('div', 'step-line', parts2.join(' · ')));
    }
    return nodes;
  }
  if (kind === 'session_start' || kind === 'session_metadata') {
    var parts3 = [];
    if (typeof p.agent_family === 'string') {
      parts3.push(p.agent_family);
    }
    if (typeof p.adapter === 'string') {
      parts3.push(p.adapter);
    }
    if (parts3.length) {
      nodes.push(h('div', 'session-meta-line', parts3.join(' · ')));
    }
    return nodes;
  }
  if (kind === 'session_close') {
    var parts4 = [];
    if (typeof p.exit_code === 'number') {
      parts4.push('exit ' + String(p.exit_code));
    }
    if (typeof p.reason === 'string' && p.reason) {
      parts4.push(p.reason);
    }
    if (parts4.length) {
      nodes.push(h('div', 'session-close-line', parts4.join(' · ')));
    }
    return nodes;
  }
  if (kind === 'policy_signal') {
    var tag = (typeof p.severity === 'string') ? p.severity : 'info';
    var s = (typeof p.policy === 'string') ? p.policy : '';
    if (typeof p.reason === 'string' && p.reason) {
      s = s ? s + ' · ' + p.reason : p.reason;
    }
    if (s) {
      var sig = h('span', 'signal-severity ' + severityCssToken(tag), tag);
      var text = h('span', 'signal-text', s);
      var row = h('div', 'signal-row');
      row.appendChild(sig);
      row.appendChild(text);
      nodes.push(row);
    }
    return nodes;
  }
  if (kind === 'supervisor_state_changed') {
    var oldS = (typeof p.old_state === 'string') ? p.old_state : '';
    var newS = (typeof p.new_state === 'string') ? p.new_state : '';
    if (newS) {
      var span = h('span', 'state-node ' + controlStateClass(newS),
        oldS ? (oldS + ' → ' + newS) : newS);
      nodes.push(span);
    }
    return nodes;
  }
  return nodes;
}

function severityCssToken(level) {
  if (level === 'critical' || level === 'high') {
    return 'signal-critical';
  }
  if (level === 'warn') {
    return 'signal-warn';
  }
  return 'signal-info';
}

function controlFeatures(store) {
  var status = store && typeof store.getState === 'function'
    ? store.getState().status : null;
  var features = (status && status.features && typeof status.features === 'object')
    ? status.features : {};
  return {
    append_user_turn: features.append_user_turn === true,
    apply_local_profile: features.apply_local_profile === true,
  };
}

function enqueueControl(clientMethods, viewState, paint, sid, action, payload) {
  if (viewState.disposed || viewState.controlBusy) {
    return;
  }
  viewState.controlBusy = true;
  viewState.controlError = null;
  viewState.controlNotice = '正在入队…';
  paint();
  var request = action === 'append_user_turn' && typeof clientMethods.sendSessionMessage === 'function'
    ? clientMethods.sendSessionMessage(sid, payload.text)
    : (payload && typeof payload === 'object')
    ? clientMethods.controlSession(sid, action, 'operator_requested', payload)
    : clientMethods.controlSession(sid, action, 'operator_requested');
  request.then(function (result) {
    if (viewState.disposed) {
      return;
    }
    viewState.controlBusy = false;
    var statusText = (result && result.status) ? String(result.status) : 'pending';
    var cmd = (result && result.command_id) ? String(result.command_id) : '';
    viewState.controlNotice = '已入队 ' + statusText +
      (cmd ? (' · ' + cmd) : '') + '（未执行）';
    viewState.controlError = null;
    paint();
    if (cmd && typeof clientMethods.getControlReceipt === 'function') {
      pollControlReceipt(clientMethods, viewState, paint, cmd, 0);
    }
    if (typeof clientMethods.getSessionEvents !== 'function') {
      paint();
      return;
    }
    var afterCursor = viewState.pageStarts[viewState.pageStarts.length - 1];
    var pageDepth = viewState.pageStarts.length;
    return clientMethods.getSessionEvents(sid, {limit: 100, afterCursor})
      .then(function (events) {
        if (viewState.disposed || viewState.pageStarts.length !== pageDepth ||
            viewState.pageStarts[pageDepth - 1] !== afterCursor) {
          return;
        }
        if (events && Array.isArray(events.events)) {
          viewState.hasNextPage = events.has_more;
          viewState.nextCursor = events.next_cursor;
          viewState.events = events.events;
        }
        paint();
      }).catch(function () {
        // Admission already succeeded. A failed read must not invite a duplicate command.
        if (viewState.disposed) return;
        viewState.controlError = '事件刷新失败，命令已入队；请查看控制回执。';
        paint();
      });
  }).catch(function (err) {
    if (viewState.disposed) {
      return;
    }
    viewState.controlBusy = false;
    viewState.controlNotice = null;
    viewState.controlError = (err && (err.detail || err.code)) ?
      String(err.detail || err.code) : '控制失败';
    paint();
  });
}

function pollControlReceipt(clientMethods, viewState, paint, commandId, attempt) {
  if (viewState.disposed || !commandId ||
      typeof clientMethods.getControlReceipt !== 'function') {
    return;
  }
  var pending = {commandId: commandId, attempt: attempt};
  viewState.receiptPending = pending;
  clearTimeout(viewState.receiptTimer);
  viewState.receiptTimer = null;
  if (viewState.suspended) return;
  function current() {
    return !viewState.disposed && !viewState.suspended &&
      viewState.receiptPending === pending;
  }
  function retry() {
    if (!current()) return;
    pending.attempt = attempt + 1;
    viewState.receiptTimer = setTimeout(function () {
      viewState.receiptTimer = null;
      if (current()) pollControlReceipt(clientMethods, viewState, paint, commandId, attempt + 1);
    }, attempt < 12 ? 1000 : 5000);
  }
  Promise.resolve()
    .then(function () {
      return clientMethods.getControlReceipt(commandId);
    })
    .then(function (receipt) {
      if (!current()) return;
      if (!receipt || typeof receipt.status !== 'string') { retry(); return; }
      var status = receipt.status;
      var reason = (typeof receipt.reason === 'string' && receipt.reason)
        ? (' · ' + receipt.reason) : '';
      viewState.controlNotice = '控制回执：' + status + reason;
      viewState.controlError = null;
      paint();
      if (['queued', 'delivered', 'accepted', 'executing'].indexOf(status) !== -1) {
        retry();
      } else viewState.receiptPending = null;
    })
    .catch(function () {
      // Retrying this read cannot re-submit or execute the command.
      if (!current()) return;
      viewState.controlNotice = '命令已入队，回执暂不可用，正在重新查询。';
      paint();
      retry();
    });
}

function renderFollowUpTurn(host, session, viewState, clientMethods, paint) {
  if (!session) {
    return;
  }
  var wrap = h('div', 'follow-up');
  wrap.appendChild(h('h3', null, '追加用户回合'));
  wrap.appendChild(h('p', 'meta', '入队不等于执行；不会写入正在运行的进程 stdin。'));
  var box = document.createElement('textarea');
  box.setAttribute('rows', '3');
  box.setAttribute('maxlength', String(MAX_TURN_TEXT));
  box.setAttribute('data-role', 'follow-up');
  box.value = viewState.followUpText || '';
  box.addEventListener('input', function () {
    viewState.followUpText = String(box.value || '').slice(0, MAX_TURN_TEXT);
  });
  wrap.appendChild(box);
  var btn = document.createElement('button');
  btn.setAttribute('type', 'button');
  btn.textContent = '入队追加回合';
  btn.addEventListener('click', function () {
    var text = String(box.value || '').trim();
    if (!text || text.length > MAX_TURN_TEXT) {
      viewState.controlError = '文本为空或超长';
      paint();
      return;
    }
    viewState.followUpText = text;
    enqueueControl(clientMethods, viewState, paint, session.session_id,
      'append_user_turn', { text: text });
  });
  wrap.appendChild(btn);
  host.appendChild(wrap);
}

function renderLocalProfilePicker(host, session, profiles, viewState,
                                  clientMethods, paint) {
  var rows = Array.isArray(profiles) ? profiles.slice(0, MAX_VISIBLE_PROFILES) : [];
  var family = (session && typeof session.agent_family === 'string')
    ? session.agent_family : '';
  var matched = [];
  for (var i = 0; i < rows.length; i += 1) {
    var row = rows[i];
    if (!row || typeof row.profile_id !== 'string' || !row.profile_id) {
      continue;
    }
    if (family && row.family && row.family !== family) {
      continue;
    }
    matched.push(row);
  }
  var wrap = h('div', 'local-profile');
  wrap.appendChild(h('h3', null, '本机配置'));
  wrap.appendChild(h('p', 'meta', '只下发本机已登记的 profile_id，不下发密钥。'));
  if (matched.length === 0) {
    wrap.appendChild(h('p', 'empty', '无匹配的本机配置'));
    host.appendChild(wrap);
    return;
  }
  var select = document.createElement('select');
  select.setAttribute('data-role', 'local-profile');
  for (var j = 0; j < matched.length; j += 1) {
    var opt = document.createElement('option');
    opt.setAttribute('value', matched[j].profile_id);
    opt.textContent = String(matched[j].label || matched[j].profile_id) +
      (matched[j].current ? '（当前）' : '');
    select.appendChild(opt);
  }
  wrap.appendChild(select);
  var applyBtn = document.createElement('button');
  applyBtn.setAttribute('type', 'button');
  applyBtn.textContent = '切换本机配置';
  applyBtn.addEventListener('click', function () {
    var profileId = String(select.value || '');
    if (!profileId) {
      return;
    }
    enqueueControl(clientMethods, viewState, paint, session.session_id,
      'apply_local_profile', { profile_id: profileId });
  });
  wrap.appendChild(applyBtn);
  host.appendChild(wrap);
}


/* -- 控制状态面板（adopted + available 才接线五动作；queued ≠ executed） --- */

function renderControlPanel(host, events, session, viewState, clientMethods, redraw, store) {
  host.appendChild(h('h3', 'control-heading', '控制状态'));
  var paint = (typeof redraw === 'function') ? redraw : function () {};
  var controls = sessionControls(session, controlFeatures(store));
  var actions = controls.actions;
  var canControl = controls.canControl && typeof clientMethods.controlSession === 'function';
  if (controls.deliveryLabel) host.appendChild(h('p', 'meta', controls.deliveryLabel));
  if (canControl) {
    var source = {
      session_id: session.session_id,
      status: session.adoption_status || 'managed',
      actions: actions,
    };
    host.appendChild(renderSourceControl(source, actions.filter(action => FIVE_CONTROL_ACTIONS.includes(action)),
      function (action, sid) {
        enqueueControl(clientMethods, viewState, paint, sid, action);
      }));
    if (controls.appendUserTurn) {
      renderFollowUpTurn(host, session, viewState, clientMethods, paint);
    }
    if (controls.applyLocalProfile) {
      renderLocalProfilePicker(host, session, viewState.localProfiles || [],
        viewState, clientMethods, paint);
    }
  } else {
    host.appendChild(h('p', 'empty', MSG_CONTROL_UNAVAILABLE));
  }
  if (viewState.controlNotice) {
    host.appendChild(h('p', 'meta', viewState.controlNotice));
  }
  if (viewState.controlError) {
    host.appendChild(h('p', 'err', viewState.controlError));
  }
  if (typeof clientMethods.revokeAdoption === 'function' &&
      session && ['pending', 'adopted'].includes(session.adoption_status) &&
      typeof session.session_id === 'string' && session.session_id) {
    var revokeBtn = document.createElement('button');
    revokeBtn.setAttribute('type', 'button');
    revokeBtn.textContent = '撤销纳管';
    revokeBtn.addEventListener('click', function () {
      if (viewState.controlBusy) {
        return;
      }
      viewState.controlBusy = true;
      viewState.controlError = null;
      viewState.controlNotice = '正在撤销纳管…';
      paint();
      clientMethods.revokeAdoption(session.session_id)
        .then(function () {
          viewState.controlBusy = false;
          viewState.controlNotice = '纳管已请求撤销（不发进程信号）';
          if (typeof clientMethods.getSession !== 'function') {
            paint();
            return;
          }
          return clientMethods.getSession(session.session_id)
            .then(function (detail) {
              if (detail && detail.session) {
                viewState.session = detail.session;
              }
              paint();
            });
        })
        .catch(function (err) {
          viewState.controlBusy = false;
          viewState.controlNotice = null;
          viewState.controlError = (err && (err.detail || err.code)) ?
            String(err.detail || err.code) : '撤销失败';
          paint();
        });
    });
    host.appendChild(revokeBtn);
  }
  var receipts = [];
  if (Array.isArray(events)) {
    for (var i = 0; i < events.length; i += 1) {
      var ev = events[i];
      if (ev && ev.kind === 'supervisor_state_changed' &&
          ev.payload && typeof ev.payload.new_state === 'string') {
        receipts.push(ev.payload.new_state);
      }
    }
  }
  if (receipts.length === 0) {
    host.appendChild(h('p', 'empty', MSG_NO_CONTROL));
    return;
  }
  var last = receipts[receipts.length - 1];
  host.appendChild(h('span', 'state-node ' + controlStateClass(last), last));
}

/* -- 策略信号面板（有界） ----------------------------------------------------- */

function renderSignalPanel(host, signals) {
  host.appendChild(h('h3', 'signals-heading', '策略信号（' +
    String(Array.isArray(signals) ? signals.length : 0) + '）'));
  var shown = Array.isArray(signals) ? signals.slice(0, MAX_SIGNAL_RENDER) : [];
  if (shown.length === 0) {
    host.appendChild(h('p', 'empty', MSG_NO_SIGNALS));
    return;
  }
  var list = h('ul', 'signal-list');
  for (var i = 0; i < shown.length; i += 1) {
    var sig = shown[i];
    var li = h('li', 'signal-item');
    li.appendChild(h('span', 'badge badge-' +
      severityCssToken(sig.severity), (typeof sig.severity === 'string' &&
      sig.severity) ? sig.severity : 'info'));
    if (typeof sig.emitted_at === 'string') {
      li.appendChild(h('span', 'signal-time', metaTime(sig.emitted_at)));
    }
    var reason = (typeof sig.reason === 'string') ? sig.reason : '';
    if (reason) {
      li.appendChild(h('span', 'signal-text', ellipsis(reason, MAX_TEXT_RENDER)));
    }
    list.appendChild(li);
  }
  host.appendChild(list);
}

/* -- 视图组合 ---------------------------------------------------------------- */

function noop() {}

function normalizeSequence(value) {
  var sequence = typeof value === 'string' ? value : '';
  return /^[1-9][0-9]{0,18}$/.test(sequence) &&
    BigInt(sequence) <= 9223372036854775807n ? sequence : '';
}

/**
 * @param {Element} root      挂载点
 * @param {string}  sessionId 会话 id（URL 已解码的 opaque 标识）
 * @param {FleetStore} store  状态存储（须含 subscribe）
 * @param {object}  client    注入客户端（须含 getSession / getSessionEvents /
 *                            getSessionSignals）
 * @returns {function} teardown
 */
export function mountSession(root, sessionId, store, client, routeSequence) {
  if (!root || !store || typeof sessionId !== 'string' || !sessionId) {
    return noop;
  }
  var clientMethods = (client && typeof client === 'object') ? client : {};
  if (typeof clientMethods.getSession !== 'function' ||
      typeof clientMethods.getSessionEvents !== 'function' ||
      typeof clientMethods.getSessionSignals !== 'function') {
    return noop;
  }

  var disposed = false;
  var sequenceParam = routeSequence === undefined
    ? new URLSearchParams(window.location.search).get('sequence') : routeSequence;
  var targetSequence = normalizeSequence(sequenceParam);
  var jumpPending = Boolean(targetSequence);
  var handoffHost = h('section', 'panel session-handoff-host');
  var disposeHandoff = mountHandoffPanel(handoffHost, {api: clientMethods, sessionId: sessionId});
  var viewState = {
    disposed: false,
    loading: true,
    error: null,
    session: null,   // parseSession 模型 { session }
    events: [],      // parseSessionEvents 模型事件列表
    signals: [],     // parseSessionSignals 模型信号列表
    controlBusy: false,
    controlNotice: null,
    controlError: null,
    suspended: false,
    receiptPending: null,
    receiptTimer: null,
    localProfiles: [],
    followUpText: '',
    pageStarts: ['0'],
    eventAnchor: targetSequence || undefined,
    nextCursor: '0',
    hasNextPage: false,
  };

  function applyEventPage(page) {
    viewState.events = page.events;
    viewState.hasNextPage = page.has_more;
    viewState.nextCursor = page.next_cursor;
    viewState.pageStarts[viewState.pageStarts.length - 1] = page.after_cursor;
    viewState.eventAnchor = undefined;
  }

  var lastSummaryKey = '';
  var summaryRefreshInFlight = false;
  var summaryRefreshPending = false;
  var pageGeneration = 0;

  function refreshFromSummary() {
    if (viewState.disposed || typeof store.getState !== 'function') {
      return;
    }
    if (viewState.suspended) {
      summaryRefreshPending = true;
      return;
    }
    if (summaryRefreshInFlight) {
      summaryRefreshPending = true;
      return;
    }
    var state = store.getState();
    var summary = state && state.sessionSummaries
      ? state.sessionSummaries[sessionId] : null;
    if (!summary) {
      return;
    }
    var key = String(summary.event_seq || '') + ':' +
      String(summary.sequence || '') + ':' + String(summary.status || '');
    if (!key || key === lastSummaryKey) {
      summaryRefreshPending = false;
      return;
    }
    lastSummaryKey = key;
    summaryRefreshInFlight = true;
    var generation = pageGeneration;
    var afterCursor = viewState.pageStarts[viewState.pageStarts.length - 1];
    var jobs = [];
    if (typeof clientMethods.getSessionEvents === 'function') {
      jobs.push(clientMethods.getSessionEvents(sessionId, {limit: 100, afterCursor, atSequence: afterCursor === '0' ? viewState.eventAnchor : undefined}).then(function (events) {
        if (!viewState.disposed && generation === pageGeneration && events && Array.isArray(events.events)) {
          applyEventPage(events);
        }
      }));
    }
    if (typeof clientMethods.getSession === 'function') {
      jobs.push(clientMethods.getSession(sessionId).then(function (detail) {
        if (!viewState.disposed && generation === pageGeneration && detail && detail.session) {
          viewState.session = detail.session;
        }
      }));
    }
    Promise.all(jobs).then(function () {
      if (!viewState.disposed && generation === pageGeneration) {
        render();
      }
    }).catch(function () {
      // Keep the last durable view; the next newer summary retries.
    }).then(function () {
      summaryRefreshInFlight = false;
      if (summaryRefreshPending && !viewState.disposed && !viewState.suspended) {
        summaryRefreshPending = false;
        refreshFromSummary();
      }
    });
  }

  function onStoreChange() {
    if (viewState.disposed) {
      return;
    }
    render();
    refreshFromSummary();
  }
  var unsubscribe = store.subscribe(onStoreChange);

  function render() {
    if (disposed) {
      return;
    }
    var targetId = targetSequence ? 'session-event-' + targetSequence : '';
    var focusedTarget = targetId && document.activeElement &&
      document.activeElement.id === targetId;
    removeAllChildren(root);
    if (viewState.error) {
      root.appendChild(sessionHeading(sessionId));
      root.appendChild(h('p', 'err', MSG_ERROR));
      root.appendChild(h('p', 'err-detail', ellipsis(viewState.error, 200) || ''));
      var retry = h('button', null, '重试');
      retry.setAttribute('data-action', 'load');
      retry.addEventListener('click', function () {
        viewState.error = null;
        viewState.loading = true;
        render();
        loadSync();
      });
      root.appendChild(retry);
      return;
    }
    if (viewState.loading) {
      root.appendChild(sessionHeading(sessionId));
      root.appendChild(h('p', 'meta', '加载中…'));
      return;
    }

    var session = viewState.session;
    if (!session) {
      root.appendChild(sessionHeading(sessionId));
      root.appendChild(h('p', 'empty', MSG_NO_SESSION));
      return;
    }

    root.appendChild(sessionHeading(session.session_id));

    var meta = h('p', 'meta');
    if (typeof session.machine_id === 'string' && session.machine_id) {
      meta.appendChild(h('span', null, '机器 ' + String(session.machine_id)));
    }
    if (typeof session.process_group_id === 'string' &&
        session.process_group_id) {
      meta.appendChild(h('span', null,
        ' · 进程组 ' + String(session.process_group_id)));
    }
    if (typeof session.started_at === 'string') {
      meta.appendChild(h('span', null, ' · ' + metaTime(session.started_at)));
    }
    if (typeof session.finished_at === 'string' && session.finished_at) {
      meta.appendChild(h('span', null, ' · 结束 ' + metaTime(session.finished_at)));
    }
    root.appendChild(meta);

    renderBadges(root, session);
    root.appendChild(handoffHost);
    renderQuestions(root, {events: viewState.events, session: session, api: clientMethods,
      state: viewState, paint: render, enabled: controlFeatures(store).append_user_turn});

    if (typeof session.machine_id === 'string' && session.machine_id) {
      var link = h('a', 'machine-link',
        '查看机器 ' + String(session.machine_id));
      var machinePath = pagePath('machine', session.machine_id);
      if (typeof machinePath === 'string') {
        link.setAttribute('href', machinePath);
      }
      root.appendChild(link);
    }

    var boundTaskId = firstBoundTaskId(viewState.events);
    if (boundTaskId) {
      var taskLink = h('a', 'task-link', '查看任务 ' + boundTaskId);
      taskLink.setAttribute('href', pagePath('task', boundTaskId));
      root.appendChild(taskLink);
    }

    var timelinePanel = h('section', 'panel');
    var timelineTitle = h('h2');
    timelineTitle.appendChild(uiIcon('activity', { size: 16 }));
    timelineTitle.appendChild(document.createTextNode('事件时间线'));
    timelinePanel.appendChild(timelineTitle);
    renderEventList(timelinePanel, viewState.events);
    var pages = h('div', 'session-pagination');
    var previous = h('button', null, '上一页');
    previous.disabled = viewState.pageStarts.length < 2;
    previous.addEventListener('click', function () {
      viewState.pageStarts.pop();
      pageGeneration += 1;
      viewState.loading = true; render(); loadSync();
    });
    var next = h('button', null, '下一页');
    next.disabled = !viewState.hasNextPage;
    next.addEventListener('click', function () {
      viewState.pageStarts.push(viewState.nextCursor);
      pageGeneration += 1;
      viewState.loading = true; render(); loadSync();
    });
    pages.appendChild(previous);
    pages.appendChild(h('span', 'meta', ' 第 ' + viewState.pageStarts.length + ' 页 '));
    pages.appendChild(next);
    timelinePanel.appendChild(pages);
    root.appendChild(timelinePanel);

    var controlPanel = h('section', 'panel');
    var controlTitle = h('h2');
    controlTitle.appendChild(uiIcon('shield', { size: 16 }));
    controlTitle.appendChild(document.createTextNode('控制'));
    controlPanel.appendChild(controlTitle);
    renderControlPanel(controlPanel, viewState.events, session, viewState,
      clientMethods, render, store);
    root.appendChild(controlPanel);

    var signalsPanel = h('section', 'panel');
    renderSignalPanel(signalsPanel, viewState.signals);
    root.appendChild(signalsPanel);
    if (targetSequence) {
      var target = document.getElementById(targetId);
      if (target) {
        target.classList.add('session-event-match');
        if (jumpPending || focusedTarget) {
          target.focus();
          if (jumpPending) target.scrollIntoView({block: 'center'});
          jumpPending = false;
        }
      }
    }
  }

  function loadSync() {
    var generation = pageGeneration;
    var jobs = [
      clientMethods.getSession(sessionId),
      clientMethods.getSessionEvents(sessionId, {limit: 100, afterCursor: viewState.pageStarts[viewState.pageStarts.length - 1], atSequence: viewState.pageStarts.length === 1 ? viewState.eventAnchor : undefined}),
      clientMethods.getSessionSignals(sessionId),
    ];
    if (typeof clientMethods.getStatus === 'function' &&
        typeof store.setStatus === 'function') {
      jobs.push(clientMethods.getStatus().then(function (status) {
        store.setStatus(status);
        return status;
      }).catch(function () {
        return null;
      }));
    }
    Promise.all(jobs)
      .then(function (results) {
        if (disposed || generation !== pageGeneration) {
          return;
        }
        var detail = results[0] || null;
        var events = results[1] || null;
        var signals = results[2] || null;
        if (detail && detail.session) {
          viewState.session = detail.session;
        }
        applyEventPage(events);
        viewState.signals = (signals && Array.isArray(signals.signals)) ?
          signals.signals : [];
        viewState.loading = false;
        viewState.error = null;
        var flags = controlFeatures(store);
        var machineId = viewState.session && viewState.session.machine_id;
        if (flags.apply_local_profile && typeof machineId === 'string' &&
            machineId && typeof clientMethods.getMachine === 'function') {
          return clientMethods.getMachine(machineId).then(function (machine) {
            if (disposed || generation !== pageGeneration) {
              return;
            }
            if (typeof store.setMachine === 'function') {
              store.setMachine(machine);
            }
            var current = machine && machine.current;
            viewState.localProfiles = (current && Array.isArray(current.local_profiles))
              ? current.local_profiles : [];
            render();
          }).catch(function () {
            if (disposed || generation !== pageGeneration) {
              return;
            }
            viewState.localProfiles = [];
            render();
          });
        }
        render();
      })
      .catch(function (err) {
        if (disposed || generation !== pageGeneration) {
          return;
        }
        viewState.loading = false;
        viewState.error = (err && err.detail) ? err.detail : '未知错误';
        render();
      });
  }

  function updateSequence(value) {
    var nextSequence = normalizeSequence(value);
    if (nextSequence === targetSequence) return;
    targetSequence = nextSequence;
    jumpPending = Boolean(nextSequence);
    var currentMatch = root.querySelector('.session-event-match');
    if (currentMatch) currentMatch.classList.remove('session-event-match');
    viewState.pageStarts = ['0'];
    viewState.eventAnchor = nextSequence || undefined;
    pageGeneration += 1;
    viewState.loading = true;
    viewState.error = null;
    render();
    loadSync();
  }

  // 首帧即渲染（loading 态），随后异步拉取数据。
  render();
  loadSync();

  function teardown() {
    disposed = true;
    viewState.disposed = true;
    disposeHandoff();
    disposeQuestions(viewState);
    if (viewState.receiptTimer) {
      clearTimeout(viewState.receiptTimer);
      viewState.receiptTimer = null;
    }
    viewState.receiptPending = null;
    if (unsubscribe) unsubscribe();
    unsubscribe = null;
    removeAllChildren(root);
  }
  teardown.suspend = function () {
    viewState.suspended = true;
    suspendQuestions(viewState);
    if (viewState.receiptTimer) {
      clearTimeout(viewState.receiptTimer);
      viewState.receiptTimer = null;
    }
    if (unsubscribe) unsubscribe();
    unsubscribe = null;
  };
  teardown.resume = function () {
    if (disposed || !viewState.suspended) return;
    viewState.suspended = false;
    unsubscribe = store.subscribe(onStoreChange);
    render();
    refreshFromSummary();
    if (viewState.receiptPending) {
      pollControlReceipt(clientMethods, viewState, render, viewState.receiptPending.commandId,
        viewState.receiptPending.attempt);
    }
  };
  teardown.updateSequence = updateSequence;
  return teardown;
}
