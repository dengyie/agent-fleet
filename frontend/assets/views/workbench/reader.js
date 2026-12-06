import {createNativeChatService} from '../agent-chat/service.js';
import {mergeNativeEvents, nativeCaptureNotice, sessionTitle} from '../agent-chat/state.js';
import {sessionControls} from '../../ui/session-capabilities.js';

export const WORKBENCH_EVENT_LIMIT = 500;
export const WORKBENCH_EVENT_BYTES = 1048576;
const encoder = new TextEncoder();

// History is a sliding window too: loading older pages discards the newest
// edge, never raises the cap or starts a hidden drain-all-history loop.
export function boundWorkbenchEvents(events, {older = false} = {}) {
  const retained = [], source = older ? events : [...events].reverse();
  let bytes = 0, trimmed = false;
  for (const event of source) {
    const size = encoder.encode(JSON.stringify(event)).length;
    if (retained.length >= WORKBENCH_EVENT_LIMIT || bytes + size > WORKBENCH_EVENT_BYTES) {trimmed = true; break;}
    retained.push(event); bytes += size;
  }
  return {events: older ? retained : retained.reverse(), bytes, trimmed};
}

export function mergeWorkbenchEvents(current, incoming, options) {
  const merged = mergeNativeEvents(current, incoming, current.length + incoming.length);
  return boundWorkbenchEvents(merged.events, options);
}

export function createWorkbenchSourceReader(api, handle, {museSource} = {}) {
  const native = handle.kind === 'native' ? createNativeChatService(api) : null;
  let museCapabilities = handle.kind === 'muse' ? handle.capabilities : null;
  return {
    async read({summary = false, older = false, before = null, cursor = null, anchorCursor = null, signal} = {}) {
      if (handle.kind === 'muse') {
        if (!museSource) throw new Error('Muse source unavailable');
        if (summary) {
          const result = await museSource.open({signal});
          museCapabilities = result.capabilities;
          return {title: 'Muse 会话', state: 'unknown', canSend: result.capabilities.message,
            canControl: result.capabilities.control, events: [], captureNotice: 'Muse 活动状态以原来源为准。'};
        }
        const pageCursor = older ? before : null;
        const result = await museSource.read({cursor: pageCursor, signal});
        if (typeof museSource.getCapabilities === 'function') museCapabilities = museSource.getCapabilities();
        return {title: 'Muse 会话', state: 'unknown', canSend: museCapabilities?.message === true,
          canControl: museCapabilities?.control === true, pageCursor, cursor: null,
          captureNotice: result.source_status === 'ok' ? '' : 'Muse 返回有界部分记录，不代表完整会话或执行结果。',
          events: result.events.map(event => ({cursor: event.sequence, stream_id: 'muse',
            kind: event.role === 'system' ? 'source_record' : event.role + '_message',
            payload: {message_id: event.event_ref, content_mode: 'snapshot', is_complete: event.status !== 'running',
              text: event.text + event.cards.map(card => '\n' + [card.title, card.site_host,
                card.status === 'unknown' ? '状态未知' : card.status,
                card.step_count === null ? null : String(card.step_count) + ' 步'].filter(Boolean).join(' · ')).join('')}})),
          history: {hasMore: result.older_cursor !== null, before: result.older_cursor}};
      }
      if (handle.kind === 'platform') return api.readWorkbenchPlatformPane(handle, {
        summary, beforeSequence: older ? before : null, signal,
      });
      const statusJob = api.getStatus({signal});
      if (summary) {
        const [detail, status] = await Promise.all([api.getSession(handle.sourceId, {signal}), statusJob]);
        if (detail.session?.session_id !== handle.sourceId) throw new Error('会话响应与当前窗格不一致');
        return nativePage(detail.session, status.features, null, true);
      }
      const position = anchorCursor !== null ? {afterCursor: String(BigInt(anchorCursor) - 1n)}
        : older ? {beforeCursor: before} : cursor === null ? {tail: true} : {afterCursor: cursor};
      const [result, status] = await Promise.all([native.readSession(handle.sourceId, {position, signal}), statusJob]);
      if (!result.authorityVerified || !result.cursorSafe || result.error || !result.page) throw result.error || new Error('来源暂时无法确认读取权限');
      if (result.page.events.length > 100) throw new Error('来源返回的单页记录超出上限');
      const page = nativePage(result.session, status.features, result.page, false);
      // An anchored page is read forwards so the saved row has visible
      // context below it. Its forward has_more is not an older-history flag.
      if (anchorCursor !== null) page.history = {hasMore: BigInt(result.page.before_cursor) > 1n, before: result.page.before_cursor};
      return page;
    },
  };
}

function nativePage(session, features, page, summary) {
  const controls = sessionControls(session, features);
  return {title: sessionTitle(session), state: session.current_state || 'unknown',
    runtimeInput: session.runtime_input || null,
    queueInput: session.input_capabilities?.queue || null,
    canSend: controls.appendUserTurn, deliveryLabel: controls.deliveryLabel || (!controls.appendUserTurn ? '来源未授权发送，当前只可阅读。' : ''),
    captureNotice: nativeCaptureNotice(session), events: summary ? [] : page.events,
    cursor: page?.next_cursor ?? null,
    history: page ? {hasMore: page.has_more, before: page.before_cursor} : null};
}
