import {createReviewCommentBody, editReviewCommentBody, deliverReviewCommentsBody, selectReviewLines,
  parseResultReviewFiles, parseReviewCommentList, parseReviewCommentMutation, parseReviewCommentDelivery,
  parseReviewCommentLookup, freezeReview} from '../../api/result-review-contracts.js';
import {createResultReviewJournal} from './result-review-journal.js';
import {el, button, errorText} from './dom.js';
import '../../ui/AgentStepTimeline.js';

const newId = () => globalThis.crypto?.randomUUID?.() || 'review-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
const emptyDraft = () => ({body: '', selection: null, commentId: null, revision: null});
const clone = value => JSON.parse(JSON.stringify(value));
const selectionFields = ['result_digest', 'file_key', 'hunk_digest', 'side', 'start_line', 'end_line'];
const coordinates = value => Object.fromEntries(selectionFields.map(key => [key, value[key]]));
const unresolved = operation => operation && operation.status !== 'resolved' && !operation.acknowledged;
const concreteRejections = new Set(['review_changed','review_result_changed','review_selection_changed','invalid_review_selection',
  'review_target_changed','review_target_unverified','review_already_delivered','review_delivery_too_large','review_capacity']);
const sameSelection = (left, right) => selectionFields.every(key => left?.[key] === right?.[key]);

// No timer or transcript reader. Opening/refreshing this saved result can only
// recover the original token. A separate click is required to retry its POST.
export function createResultReviewController({sessionId, commandId, accountId, review, service, journal,
  identitySignal, newToken = newId, onChange = () => {}, isOnline = () => globalThis.navigator?.onLine !== false}) {
  let projection = parseResultReviewFiles(review);
  const owner = accountId ? {owner_id: accountId} : {};
  const expected = {...owner, session_id: sessionId, command_id: commandId, result_digest: projection.result_digest};
  const state = {review: projection, comments: [], hasMore: false, draft: emptyDraft(), operation: null,
    saving: false, reading: false, revoked: false, error: '', lookupError: '', draftConflict: false, storageWarning: ''};
  let disposed = false, suspended = false, epoch = 0, mounted, reading = null;
  const aborters = new Set();
  const current = version => !disposed && !suspended && !state.revoked && !identitySignal?.aborted && version === epoch;
  const snapshot = () => {const status = journal.status(); return freezeReview({...clone(state), ...status, revoked: state.revoked || status.revoked});};
  const publish = () => {if (!disposed) onChange(snapshot());};
  function stop() {epoch++; for (const controller of aborters) controller.abort(); aborters.clear(); reading = null; state.saving = false; state.reading = false;}
  function revoke(clearAccount = true) {
    if (state.revoked) return;
    stop(); state.revoked = true; if (clearAccount) journal.clearAccount?.(); state.comments = []; state.review = null; projection = null; state.draft = emptyDraft(); state.operation = null;
    state.error = ''; state.lookupError = ''; publish();
  }
  const unsubscribe = journal.subscribe?.(() => revoke(false));
  identitySignal?.addEventListener('abort', revoke, {once: true}); if (identitySignal?.aborted) revoke();
  async function request(action) {
    const controller = new AbortController(); aborters.add(controller);
    try {return await action({signal: controller.signal});} finally {aborters.delete(controller);}
  }
  function notice(result) {
    if (result?.durable === false) state.storageWarning = '原请求仅保存在当前页面内存；刷新或关闭后无法恢复。';
  }
  async function persistDraft(version) {
    const saved = await journal.setDraft(state.draft);
    if (!current(version)) return false;
    notice(saved);
    if (!saved.ok) {state.draftConflict = true; state.error = '草稿已在其他页面变化；保留当前输入，请先刷新核对。'; publish(); return false;}
    return true;
  }
  function restoreSelection(draft) {
    if (!draft.selection) return {...draft, selection: null};
    const selection = selectReviewLines(projection, Object.fromEntries(selectionFields.filter(key => key !== 'result_digest').map(key => [key, draft.selection[key]])));
    return {...draft, selection};
  }
  async function readComments(version) {
    const value = parseReviewCommentList(await request(options => service.readResultReviewComments(sessionId, commandId, expected, options)), expected);
    if (!current(version)) return false;
    // A stale list cannot make an already observed immutable revision go back.
    if (value.comments.some(row => state.comments.some(old => old.comment_id === row.comment_id && BigInt(row.revision) < BigInt(old.revision)))) throw new Error('review_revision_conflict');
    state.comments = value.comments; state.hasMore = value.has_more; return true;
  }
  async function hydrateConfirmed(version) {
    const operation = state.operation;
    if (!operation?.proof || !['create','edit'].includes(operation.kind)) return;
    const metadata = operation.proof.operation;
    const found = state.comments.find(row => row.comment_id === metadata.comment_id && row.revision === metadata.revision);
    const original = operation.kind === 'create' ? operation.body : operation.target;
    if (!found || found.state === 'body_unavailable' || found.body !== operation.body.body || !sameSelection(found, original)) {
      state.lookupError = '原操作元数据已确认；正文或更新版本需要通过刷新批注核对。'; return;
    }
    // Only clear the exact editor submitted by this operation. New typing must
    // survive a late lookup, even when the old operation was saved successfully.
    if (state.draft.body !== operation.body.body || !sameSelection(state.draft.selection, original) ||
        (operation.kind === 'edit' && state.draft.commentId !== operation.commentId)) return;
    const editorKey = JSON.stringify(state.draft);
    const saved = await journal.clearDraft();
    if (!current(version)) return;
    if (saved.ok && JSON.stringify(state.draft) === editorKey) {state.draft = emptyDraft(); state.draftConflict = false;}
    else state.draftConflict = true;
  }
  function proofExpected(operation) {
    return {kind: operation.kind, ...(operation.kind === 'create' ? {revision: '1'} : {}),
      ...(operation.kind === 'edit' ? {comment_id: operation.commentId, revision: String(BigInt(operation.body.expected_revision) + 1n)} : {}),
      ...(operation.kind === 'deliver' ? {comments: operation.body.comments,
        queue: operation.proof?.queue, delivery_id: operation.proof?.operation.delivery_id, item_id: operation.proof?.operation.item_id} : {})};
  }
  async function accept(operation, value, version) {
    if (!current(version)) return false;
    const proof = parseReviewCommentLookup(value, proofExpected(operation));
    const saved = await journal.resolve(operation.clientToken, proof);
    if (!current(version)) return false;
    if (!saved.ok) throw new Error('review_operation_conflict');
    state.operation = saved.operation; state.lookupError = ''; state.error = ''; notice(saved);
    await readComments(version); if (!current(version)) return false;
    await hydrateConfirmed(version); publish(); return true;
  }
  async function lookup(operation, version) {
    if (!operation || !current(version) || !isOnline()) return false;
    try {
      const proof = await request(options => service.lookupResultReviewOperation(sessionId, commandId,
        {client_token: operation.clientToken}, proofExpected(operation), options));
      return await accept(operation, proof, version);
    } catch (error) {
      if (!current(version)) return false;
      if ([401,403].includes(error?.status)) {revoke(); return false;}
      if (error?.status === 404 && state.operation?.status !== 'resolved') {
        const saved = await journal.noteNotFound(operation.clientToken);
        if (!current(version)) return false;
        if (saved.operation) state.operation = saved.operation;
        if (saved.operation?.status === 'resolved') {publish(); return true;}
        state.lookupError = '尚未查到原操作。可明确重试同一操作，或继续查询；不会自动重新提交。';
      } else state.lookupError = '原操作仍待核对，请继续查询。不会自动重新提交。';
      publish(); return false;
    }
  }
  async function dispatch(operation, retry = false) {
    if (!current(epoch) || state.saving || !isOnline() || state.draftConflict || !retry && unresolved(state.operation)) return false;
    const version = epoch; state.saving = true; state.error = ''; state.lookupError = ''; publish();
    try {
      const saved = retry ? await journal.claimRetry(operation.clientToken) : await journal.reserve(operation);
      if (!current(version)) return false;
      notice(saved);
      if (saved.operation) state.operation = saved.operation;
      if (!saved.ok || saved.dispatch === false) {state.error = '原请求已经冻结或有其他操作待核对；本页没有重新提交。'; publish(); return false;}
      operation = saved.operation;
      if (!current(version)) return false;
      let proof;
      if (operation.kind === 'deliver') {
        const value = parseReviewCommentDelivery(await request(options => service.deliverResultReviewComments(sessionId, commandId, operation.body, proofExpected(operation), options)), {comments: operation.body.comments});
        proof = {operation: {kind: 'deliver', ...value.delivery}, queue: value.queue, replayed: true, request_id: value.request_id};
      } else {
        const original = operation.kind === 'create' ? operation.body : operation.target;
        const context = {...expected, ...coordinates(original), body: operation.body.body,
          ...(operation.kind === 'edit' ? {comment_id: operation.commentId, revision: String(BigInt(operation.body.expected_revision) + 1n)} : {revision: '1'})};
        const value = parseReviewCommentMutation(await request(options => operation.kind === 'create'
          ? service.createResultReviewComment(sessionId, commandId, operation.body, context, options)
          : service.editResultReviewComment(sessionId, commandId, operation.commentId, operation.body, context, options)), context);
        const trusted = selectReviewLines(projection, Object.fromEntries(selectionFields.filter(key => key !== 'result_digest').map(key => [key, original[key]])));
        if (value.comment.quoted_text !== trusted.quote) throw new Error('review_quote_conflict');
        if (!current(version)) return false;
        // Mutation DTO timestamps describe a comment, not the operation. Read
        // the original-token metadata rather than fabricating lookup proof.
        return await lookup(operation, version);
      }
      return await accept(operation, proof, version);
    } catch (error) {
      if (!current(version)) return false;
      if ([401,403].includes(error?.status)) {revoke(); return false;}
      if ([400,409,429].includes(error?.status) && concreteRejections.has(error.code)) {
        const saved = await journal.reject(operation.clientToken, error.code);
        if (!current(version)) return false;
        if (saved.ok) state.operation = saved.operation;
        state.error = '原操作已明确拒绝（' + error.code + '）；输入已保留。请刷新核对后，显式结束此失败操作。';
        await readComments(version); publish(); return false;
      }
      state.error = '操作结果待核对，正在查询原令牌。'; publish(); await lookup(operation, version); return false;
    } finally {if (current(version)) {state.saving = false; publish();}}
  }
  async function refresh() {
    if (!current(epoch) || state.saving) return false;
    if (reading) return reading;
    const version = epoch; state.reading = true;
    const job = (async () => {
      try {
        const saved = await journal.read();
        if (!current(version)) return false;
        if (!saved.ok) {state.error = '本地原请求无法读取，请保留当前页面并核对。'; publish(); return false;}
        notice(saved); state.operation = saved.operation;
        if (!state.draftConflict) {
          try {state.draft = restoreSelection(saved.draft);} catch (_) {state.draft = {...saved.draft, selection: null}; state.error = '保存的选区已不可批注；正文已保留。';}
        }
        if (state.operation?.status !== 'rejected' && unresolved(state.operation) || state.operation?.kind === 'deliver' && state.operation.status === 'resolved') return await lookup(state.operation, version);
        await readComments(version); if (!current(version)) return false;
        await hydrateConfirmed(version); publish(); return true;
      } catch (error) {
        if (current(version)) {[401,403].includes(error?.status) ? revoke() : state.error = '批注读取失败：' + errorText(error); publish();}
        return false;
      } finally {if (reading === job) reading = null; if (current(version)) {state.reading = false; publish();}}
    })(); reading = job; return job;
  }
  return {
    snapshot, revoke,
    mount() {mounted ??= refresh(); return mounted;},
    select(value) {
      if (!current(epoch) || state.saving || unresolved(state.operation)) return false;
      try {
        const selected = selectReviewLines(projection, value);
        state.draft = {body: state.draft.body, selection: selected, commentId: null, revision: null}; state.error = ''; publish();
        persistDraft(epoch); return true;
      } catch (_) {state.error = '选区必须属于同一可信 hunk 和同一侧，且最多 50 行。'; publish(); return false;}
    },
    async setDraft(body) {
      if (!current(epoch) || typeof body !== 'string' || [...body].length > 2000 || new TextEncoder().encode(body).length > 8000) return false;
      state.draft = {...state.draft, body}; state.error = ''; publish(); return persistDraft(epoch);
    },
    beginEdit(commentId) {
      if (!current(epoch) || state.saving || unresolved(state.operation)) return false;
      const comment = state.comments.find(row => row.comment_id === commentId);
      if (!comment || comment.state === 'body_unavailable') return false;
      try {state.draft = restoreSelection({body: comment.body, selection: coordinates(comment), commentId, revision: comment.revision});}
      catch (_) {state.error = '该保存结果目前只读，无法创建新批注版本。'; publish(); return false;}
      publish(); persistDraft(epoch); return true;
    },
    clearSelection() {
      if (!current(epoch) || state.saving || unresolved(state.operation)) return false;
      state.draft = {...state.draft, selection: null, commentId: null, revision: null}; publish(); persistDraft(epoch); return true;
    },
    save() {
      if (!current(epoch) || state.saving || unresolved(state.operation) || state.draftConflict || !state.draft.selection) return Promise.resolve(false);
      try {
        const clientToken = newToken(), editing = !!state.draft.commentId;
        const operation = {kind: editing ? 'edit' : 'create', clientToken, createdAt: Date.now(), status: 'pending',
          body: editing ? editReviewCommentBody({client_token: clientToken, expected_revision: state.draft.revision, body: state.draft.body})
            : createReviewCommentBody({client_token: clientToken, ...coordinates(state.draft.selection), body: state.draft.body}),
          ...(editing ? {commentId: state.draft.commentId, target: coordinates(state.draft.selection)} : {})};
        return dispatch(operation);
      } catch (_) {state.error = '批注正文须为 1–2000 字，且不可包含控制字符。'; publish(); return Promise.resolve(false);}
    },
    deliver(members) {
      if (!current(epoch) || state.saving || unresolved(state.operation) || !Array.isArray(members)) return Promise.resolve(false);
      const comments = members.map(member => {
        if (!member || typeof member !== 'object' || Array.isArray(member)) return null;
        const row = state.comments.find(value => value.comment_id === member.comment_id && value.revision === member.revision);
        return row?.state === 'draft' && !row.reason_code ? row : null;
      });
      if (!comments.length || comments.some(row => !row) || new Set(members.map(row => row?.comment_id)).size !== members.length) {
        state.error = '仅可显式回送仍为目标已验证状态的冻结批注版本；版本变化后请重新选择。'; publish(); return Promise.resolve(false);
      }
      try {
        const body = deliverReviewCommentsBody({client_token: newToken(), comments: members.map(row => ({comment_id: row.comment_id, revision: row.revision}))});
        return dispatch({kind: 'deliver', clientToken: body.client_token, body, createdAt: Date.now(), status: 'pending'});
      } catch (_) {state.error = '回送批注必须为 1–50 个不同版本。'; publish(); return Promise.resolve(false);}
    },
    async finishRejected() {
      if (!current(epoch) || state.saving || state.operation?.status !== 'rejected') return false;
      const version = epoch, saved = await journal.acknowledgeRejected(state.operation.clientToken);
      if (!current(version) || !saved.ok) return false;
      state.operation = saved.operation; state.error = '失败操作已结束；输入保留，请选择或载入当前批注版本后再保存。'; publish(); return true;
    },
    refresh, lookup() {if (state.saving) return Promise.resolve(false); return lookup(state.operation, epoch);},
    retry() {return state.operation?.status === 'not_found' ? dispatch(state.operation, true) : Promise.resolve(false);},
    suspend() {if (suspended) return; suspended = true; stop();},
    resume() {if (!suspended || disposed || state.revoked) return; suspended = false; return refresh();},
    dispose() {if (disposed) return; disposed = true; stop(); state.comments = []; state.review = null; projection = null; state.draft = emptyDraft(); state.operation = null;
      unsubscribe?.(); identitySignal?.removeEventListener('abort', revoke); journal.dispose();},
  };
}

// Safe DOM only. Paths are display metadata; line coordinates come exclusively
// from the trusted server projection, never a live file or a raw-patch parser.
export function mountResultReview(host, {sessionId, commandId, service, apiOrigin = '/api', accountId = null, identitySignal}) {
  const root = el('section', 'native-result-review'); root.setAttribute('aria-label', '不可变结果审查');
  const header = el('div', 'native-result-review-header'), status = el('p', 'meta'); status.setAttribute('role', 'status');
  const files = el('div', 'native-result-review-files'), savedComments = el('section', 'native-result-review-comments');
  const editor = el('section', 'native-result-review-editor'), feedback = el('p', 'native-notice'); feedback.hidden = true;
  const mobile = globalThis.matchMedia?.('(max-width: 767px)');
  const warning = el('p', 'native-notice'); warning.hidden = true;
  header.append(el('h3', null, '保存结果审查')); root.append(header, status, warning, feedback, files, savedComments, editor); host.append(root);
  let controller, requested = false, disposed = false, suspended = false, epoch = 0, aborter = new AbortController(), latest = null;
  let projection = null, anchor = null, confirmation = null, selected = new Map(), commentsKey = '';
  const lineButtons = [];
  const isMobile = () => mobile?.matches === true || globalThis.innerWidth <= 767;
  const current = version => !disposed && !suspended && !identitySignal?.aborted && version === epoch;
  const editorHeading = el('h4', null, '编写批注'), selectionLabel = el('p', 'meta'), quote = el('pre', 'native-result-review-quote');
  const input = el('textarea', 'native-queue-edit'); input.rows = 3; input.setAttribute('aria-label', '结果审查批注正文');
  input.placeholder = '选择同一侧可信行后，填写审查意见（最多 2000 字）';
  const save = button('保存批注', () => controller?.save()), clear = button('清除选区', () => {anchor = null; controller?.clearSelection();});
  const actions = el('div', 'native-queue-actions'); actions.append(save, clear);
  const deliver = button('回送选中批注', () => {
    confirmation = [...selected].map(([comment_id, revision]) => ({comment_id, revision})); paint(latest);
  });
  const deliveryConfirm = el('div', 'native-result-review-confirm'); deliveryConfirm.hidden = true;
  const operationHost = el('div', 'native-result-review-operation');
  const operationTimeline = document.createElement('agent-step-timeline');
  operationTimeline.setAttribute('aria-label', '批注回送操作轨迹');
  editor.append(editorHeading, selectionLabel, quote, input, actions, deliver, deliveryConfirm, operationHost);
  const start = button('查看可信行与批注', () => load());
  const refresh = button('刷新批注与原操作', () => controller?.refresh()); refresh.hidden = true; header.append(start, refresh);
  input.addEventListener('input', () => {
    if ([...input.value].length > 2000) input.value = [...input.value].slice(0,2000).join('');
    controller?.setDraft(input.value);
  });
  function renderFiles(review) {
    projection = review; files.replaceChildren(); lineButtons.length = 0;
    const intro = el('p', 'meta', isMobile() ? '手机屏幕先提供只读 diff 与批注查看；请在桌面选择可信行和回送。'
      : '点击一行开始选区，再点同一 hunk、同一侧的另一行选择范围；最多 50 行。');
    intro.className += ' native-result-review-help'; files.append(intro);
    if (review.read_only_reason) files.append(el('p', 'native-notice', '保存结果只读：' + review.read_only_reason));
    if (!review.files.length) files.append(el('p', 'meta', '没有可信文本行。原始 diff 仍可在上方查看。'));
    for (const file of review.files) {
      const detail = el('details', 'native-result-detail native-result-review-file');
      detail.append(el('summary', null, [file.status, file.path || '路径未确认', file.old_path && file.old_path !== file.path ? '原路径 ' + file.old_path : ''].filter(Boolean).join(' · ')));
      if (!file.commentable || file.reason_code) detail.append(el('p', 'meta', '文件只读：' + (file.reason_code || '无可信文本 hunk')));
      for (const hunk of file.hunks) {
        const hunkRoot = el('div', 'native-result-review-hunk');
        hunkRoot.append(el('p', 'meta', `@@ -${hunk.old_start},${hunk.old_count} +${hunk.new_start},${hunk.new_count} @@`));
        if (!hunk.commentable || hunk.reason_code) hunkRoot.append(el('p', 'meta', '此 hunk 只读：' + (hunk.reason_code || '坐标未验证')));
        for (const line of hunk.lines) {
          const row = el('div', 'native-result-review-line'); row.dataset.side = line.side;
          const label = (line.side === 'old' ? '旧 ' : '新 ') + line.number;
          const choose = button(label, () => {
            if (isMobile()) return;
            if (!anchor || anchor.file_key !== file.file_key || anchor.hunk_digest !== hunk.hunk_digest || anchor.side !== line.side) {
              anchor = {file_key: file.file_key, hunk_digest: hunk.hunk_digest, side: line.side, number: line.number};
            }
            controller?.select({file_key: file.file_key, hunk_digest: hunk.hunk_digest, side: line.side,
              start_line: Math.min(anchor.number, line.number), end_line: Math.max(anchor.number, line.number)});
          });
          choose.setAttribute('aria-label', '选择' + (line.side === 'old' ? '旧版' : '新版') + '第 ' + line.number + ' 行');
          const selectable = !review.read_only_reason && file.commentable && hunk.commentable;
          choose.disabled = !selectable || isMobile();
          lineButtons.push({choose, file, hunk, line, selectable});
          row.append(choose, el('code', null, line.text));
          if (line.no_newline) row.append(el('span', 'meta native-result-review-no-newline', '文件末尾无换行符'));
          hunkRoot.append(row);
        }
        detail.append(hunkRoot);
      }
      files.append(detail);
    }
  }
  function renderComments(state) {
    const key = JSON.stringify([state.comments, isMobile()]);
    if (commentsKey === key) return;
    commentsKey = key; savedComments.replaceChildren(el('h4', null, '已保存批注'));
    if (!state.comments.length) savedComments.append(el('p', 'meta', '尚无已保存批注。'));
    for (const comment of state.comments) {
      const card = el('article', 'native-result-review-comment');
      const file = state.review.files.find(value => value.file_key === comment.file_key);
      const title = `${file?.path || comment.file_key} · ${comment.side === 'old' ? '旧版' : '新版'} ${comment.start_line}–${comment.end_line} · v${comment.revision}`;
      const label = el('label', 'native-result-review-member'), check = el('input'); check.type = 'checkbox';
      const eligible = comment.state === 'draft' && !comment.reason_code && !isMobile();
      check.disabled = !eligible; check.checked = eligible && selected.get(comment.comment_id) === comment.revision;
      check.setAttribute('aria-label', '选择回送 ' + title);
      check.addEventListener('change', () => {
        if (check.checked) selected.set(comment.comment_id, comment.revision); else selected.delete(comment.comment_id);
        confirmation = null; paint(latest);
      });
      label.append(check, el('strong', null, title)); card.append(label);
      const stateText = {draft: '已保存，尚未回送', delivered: '此版本已关联原队列项', body_unavailable: '正文或引用已不可用'}[comment.state];
      card.append(el('p', 'meta', stateText + (comment.delivery_item_id ? ' · ' + comment.delivery_item_id : '')),
        el('pre', 'native-result-review-quote', comment.quoted_text === null ? '引用正文不可用' : comment.quoted_text),
        el('p', 'native-result-review-body', comment.body === null ? '批注正文不可用' : comment.body));
      if (comment.reason_code === 'review_target_unverified') card.append(el('p', 'native-notice',
        'review_target_unverified：仅保存；不能升级改投、自动启动或接力。'));
      else if (comment.reason_code) card.append(el('p', 'meta', comment.reason_code));
      if (comment.state !== 'body_unavailable' && !isMobile()) card.append(button('编辑此批注的新版本', () => {
        confirmation = null; anchor = null; controller?.beginEdit(comment.comment_id); input.focus();
      }));
      savedComments.append(card);
    }
    if (state.hasMore) savedComments.append(el('p', 'native-notice', '仅展示本次有界返回的批注；未显示项不会被自动选入回送。'));
  }
  function paint(state) {
    if (!state || disposed) return;
    latest = state;
    if (state.revoked) {latest = null; projection = null; commentsKey = ''; lineButtons.length = 0; selected.clear(); confirmation = null; anchor = null; root.replaceChildren(); return;}
    status.textContent = state.saving ? '正在冻结并核对原审查操作…' : state.reading ? '正在读取批注与原操作…' : '批注绑定此份不可变保存结果。';
    warning.hidden = state.durable || !state.reason;
    warning.textContent = state.reason === 'account_identity_unavailable' ? '没有稳定账号标识；草稿和原请求仅在本页内存保留。'
      : '本地恢复记录不可用；请保留当前页面并核对原操作。';
    feedback.textContent = [state.error, state.lookupError, state.storageWarning].filter(Boolean).join(' '); feedback.hidden = !feedback.textContent;
    for (const [id, revision] of selected) if (!state.comments.some(row => row.comment_id === id && row.revision === revision && row.state === 'draft' && !row.reason_code)) {selected.delete(id); confirmation = null;}
    renderComments(state);
    const selection = state.draft.selection;
    for (const row of lineButtons) {
      row.choose.disabled = isMobile() || !row.selectable || state.saving || !!unresolved(state.operation);
      row.choose.setAttribute('aria-pressed', String(selection?.file_key === row.file.file_key && selection?.hunk_digest === row.hunk.hunk_digest && selection.side === row.line.side && row.line.number >= selection.start_line && row.line.number <= selection.end_line));
    }
    editor.hidden = isMobile();
    selectionLabel.textContent = selection ? `${state.review.files.find(file => file.file_key === selection.file_key)?.path || selection.file_key} · ${selection.side === 'old' ? '旧版' : '新版'} ${selection.start_line}–${selection.end_line}` : '尚未选择可信行。';
    quote.textContent = selection?.quote || ''; quote.hidden = !selection;
    if (input.value !== state.draft.body) input.value = state.draft.body;
    save.textContent = state.draft.commentId ? '保存新的不可变版本' : '保存批注';
    save.disabled = state.saving || !!unresolved(state.operation) || state.draftConflict || !selection || !state.draft.body.trim();
    clear.disabled = state.saving || !!unresolved(state.operation); deliver.disabled = state.saving || !!unresolved(state.operation) || !selected.size;
    refresh.disabled = state.saving || state.reading;
    deliveryConfirm.replaceChildren(); deliveryConfirm.hidden = !confirmation;
    if (confirmation) {
      const members = confirmation.map(value => value.comment_id + ' / v' + value.revision).join('\n');
      deliveryConfirm.append(el('p', 'meta', '将以下冻结版本显式回送原会话的待发队列。入队不代表执行完成。'), el('pre', null, members),
        button('确认回送这些版本', () => {
          const frozen = confirmation; confirmation = null;
          if (!frozen.every(member => selected.get(member.comment_id) === member.revision)) return;
          controller?.deliver(frozen);
        }), button('取消回送', () => {confirmation = null; paint(latest);}));
    }
    operationHost.replaceChildren();
    operationTimeline.steps = reviewOperationSteps(state.operation, commandId);
    operationHost.append(operationTimeline);
    if (state.operation) {
      const operation = state.operation;
      if (operation.status === 'resolved') {
        const proof = operation.proof;
        operationHost.append(el('p', 'meta', operation.kind === 'deliver' ? '已关联原队列项 · ' + proof.operation.item_id + ' · ' + proof.queue.state
          : '原操作已确认 · ' + proof.operation.comment_id + ' / v' + proof.operation.revision));
      } else if (operation.status === 'rejected') {
        operationHost.append(el('p', 'meta', '原操作明确拒绝：' + operation.reason));
        if (!operation.acknowledged) operationHost.append(button('保留输入并结束失败操作', () => controller?.finishRejected()));
      } else {
        const query = button('查询原审查操作', () => controller?.lookup()); query.disabled = state.saving;
        operationHost.append(el('p', 'meta', '原操作尚待确认；刷新只查询原令牌。'), query);
        if (operation.status === 'not_found') {
          const retry = button('明确重试同一审查操作', () => controller?.retry()); retry.disabled = state.saving; operationHost.append(retry);
        }
      }
    }
  }
  const onResize = () => {if (projection) {renderFiles(projection); if (latest) paint(latest);}};
  mobile?.addEventListener('change', onResize);
  const onIdentity = () => {epoch++; aborter.abort(); controller?.revoke(); controller?.dispose(); latest = null; projection = null; commentsKey = ''; lineButtons.length = 0; selected.clear(); confirmation = null; anchor = null; root.replaceChildren();};
  identitySignal?.addEventListener('abort', onIdentity, {once: true});
  async function load() {
    if (disposed || suspended || identitySignal?.aborted || start.disabled) return;
    requested = true; start.disabled = true;
    const version = epoch; status.textContent = '正在读取可信文件行…';
    try {
      const review = parseResultReviewFiles(await service.readResultReviewFiles(sessionId, commandId, {signal: aborter.signal}));
      if (!current(version)) return;
      start.hidden = true; refresh.hidden = false;
      renderFiles(review);
      const journal = createResultReviewJournal({apiOrigin, accountId, sessionId, commandId, resultDigest: review.result_digest, identitySignal});
      controller = createResultReviewController({sessionId, commandId, accountId, review, service, journal, identitySignal, onChange: paint});
      await controller.mount();
    } catch (error) {
      if (!current(version)) return;
      status.textContent = error?.status === 404 ? '该保存结果暂未开放批注。原始 diff 仍可查看。' : '结果审查读取失败：' + errorText(error);
      editor.hidden = true; start.textContent = '重新读取可信行与批注';
    } finally {if (current(version)) start.disabled = false;}
  }
  editor.hidden = true; status.textContent = '按需读取保存结果的可信坐标和版本化批注。';
  return {
    suspend() {if (suspended) return; suspended = true; epoch++; aborter.abort(); controller?.suspend();},
    resume() {if (!suspended || disposed) return; suspended = false; start.disabled = false; aborter = new AbortController(); if (controller) controller.resume(); else if (requested) load();},
    dispose() {if (disposed) return; disposed = true; epoch++; aborter.abort(); controller?.dispose(); mobile?.removeEventListener('change', onResize); identitySignal?.removeEventListener('abort', onIdentity); root.remove();},
  };
}

function reviewOperationSteps(operation, commandId) {
  const steps = [{status: 'done', title: '保存结果已固定', description: '原命令 ' + commandId + '；审查坐标来自保存的结果。'}];
  if (!operation) return steps;
  if (operation.kind === 'deliver') {
    const frozen = operation.body.comments.map(member => member.comment_id + ' / v' + member.revision).join('、');
    steps.push({status: 'done', title: '批注版本已冻结', description: frozen});
    const proof = operation.proof;
    const state = operation.status === 'resolved' ? 'done' : operation.status === 'rejected' ? 'error'
      : operation.status === 'pending' ? 'running' : 'error';
    const association = proof?.operation;
    const queue = proof?.queue;
    const description = operation.status === 'resolved'
      ? '原队列项 ' + association.item_id + '；回送记录时状态 ' + queue.state + '。状态仅表示队列进度，不表示执行完成。'
      : operation.status === 'rejected' ? '原回送操作明确拒绝：' + operation.reason
      : operation.status === 'not_found' ? '尚未查到原队列关联；只能查询或显式重试同一令牌。'
      : '回送结果待核对；刷新只查询原令牌，不会再次提交。';
    steps.push({status: state, title: operation.status === 'resolved' ? '已关联原队列项'
      : operation.status === 'rejected' ? '原回送操作被拒绝' : '核对原队列关联', description});
    return steps;
  }
  const proof = operation.proof?.operation;
  const state = operation.status === 'resolved' ? 'done' : operation.status === 'rejected' ? 'error'
    : operation.status === 'pending' ? 'running' : 'error';
  steps.push({status: state,
    title: operation.status === 'resolved' ? '批注版本已确认 · ' + proof.comment_id + ' / v' + proof.revision
      : operation.status === 'rejected' ? '批注写入明确拒绝' : '核对原批注操作',
    description: operation.status === 'resolved' ? '批注已保存在此结果的审查历史中；尚未回送队列。'
      : operation.status === 'rejected' ? '原操作明确拒绝：' + operation.reason
      : operation.status === 'not_found' ? '尚未查到原操作；刷新只查询原令牌。'
      : '原请求已冻结；刷新只查询原令牌，不会再次提交。'});
  return steps;
}
