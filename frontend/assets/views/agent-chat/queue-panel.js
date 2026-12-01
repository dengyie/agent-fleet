import {el,button} from './dom.js';
import {queueItemLabel} from './prompt-queue.js';
import {queueOperationKey} from './queue-journal.js';

// Uses the existing pane/status-card/button vocabulary. The chat keeps its one composer.
export function mountPromptQueuePanel(host,{controller}) {
  const root = el('section','native-prompt-queue');root.setAttribute('aria-label','待发队列');host.append(root);
  let signature = '',editing = null,editDraft = '',historyOpen = false,disposed = false;
  function update(state) {
    if (disposed) return;
    root.hidden = !state.supported && !state.revoked;
    const next = JSON.stringify([state.snapshot,state.operations,state.history,state.historyLoaded,state.hasMoreHistory,
      state.historyLoading,Date.now() >= state.retryAt,state.error,state.readError,state.storageWarning,state.loading,state.writing,state.available,state.revoked]);
    if (next === signature) return;signature = next;
    render(state);
  }
  function render(state) {
    const focus = root.contains(document.activeElement) ? document.activeElement?.dataset.queueFocus : null;
    if (state.revoked) {editing = null;editDraft = '';historyOpen = false;}
    root.replaceChildren();
    const heading = el('div','native-queue-heading');
    heading.append(el('strong',null,'待发队列'),el('span','meta',state.snapshot ? state.snapshot.items.length + ' 条待发' : '正在读取…'));
    const refresh = button('刷新队列',() => controller.refresh());refresh.disabled = state.loading || state.revoked;heading.append(refresh);root.append(heading);
    const notice = el('div','native-queue-status');notice.setAttribute('role','status');notice.setAttribute('aria-live','polite');root.append(notice);
    for (const text of [state.error,state.readError,state.storageWarning]) if (typeof text === 'string' && text) notice.append(el('p','meta',text));
    if (state.revoked) return;
    const snapshot = state.snapshot;
    if (snapshot?.barrier) {
      const labels = {session_busy:'Agent 正在处理当前回合，新消息将留在待发队列。',command_unknown:'原命令结果未知，后续消息已阻塞。',unknown:'原命令结果未知，后续消息已阻塞。',
        review_required:'上一回合失败，请核对原命令后明确解除屏障。',queue_target_changed:'会话目标已变化，待发消息不会自动转移。'};
      const barrier = el('p','native-queue-barrier',labels[snapshot.barrier.code] || '队列暂时阻塞：' + snapshot.barrier.code);notice.append(barrier);
      if (snapshot.barrier.code === 'review_required' && snapshot.capabilities.acknowledge_failure) {
        const confirm = button('已核对失败，继续队列',() => controller.mutate({type:'acknowledge_failure',command_id:snapshot.barrier.command_id}));
        confirm.disabled = !state.available || state.writing || !!state.operations.length;notice.append(confirm);
      }
    }
    if (snapshot?.active) root.append(renderItem(snapshot.active,state,-1));
    const list = el('div','native-queue-items');list.setAttribute('aria-label','待发消息列表');
    for (const [index,row] of (snapshot?.items || []).entries()) list.append(renderItem(row,state,index));
    if (snapshot && !snapshot.items.length && !snapshot.active) list.append(el('p','meta','没有待发消息。确认入队后，消息会在原会话空闲且状态明确时依次发送。'));
    root.append(list);
    for (const op of state.operations) {
      const card = el('article','native-delivery-card native-queue-operation');
      card.append(el('strong',null,({submitting:'正在确认原提交',unknown:'原操作结果未知',not_found:'尚未查到原操作',conflict:'原操作发生冲突',retryable:'原提交暂未接受，正文已保留'}[op.status] || '正在核对原操作')),
        el('p','native-delivery-text',op.body.text || op.body.action?.text || '队列操作：' + (op.body.action?.type || '待确认')));
      if (op.error) card.append(el('p','meta',op.error));
      if (op.status !== 'conflict') {
        const query = button('查询原操作',() => controller.lookup(queueOperationKey(op)));query.disabled = state.writing;card.append(query);
      }
      if (['not_found','retryable'].includes(op.status)) {const retry = button('重试相同原请求',() => controller.retry(queueOperationKey(op)));
        const permitted = op.kind === 'mutation' && op.body.action?.type === 'cancel' ? state.snapshot?.capabilities.cancel === true : state.available;
        retry.disabled = !permitted || state.writing || Date.now() < state.retryAt;card.append(retry);}
      root.append(card);
    }
    const history = el('details','native-queue-history');history.open = historyOpen;history.append(el('summary',null,'已处理的队列消息'));
    history.addEventListener('toggle',() => {historyOpen = history.open;});
    if (!state.historyLoaded || state.hasMoreHistory) {
      const more = button(state.historyLoading ? '正在读取队列历史…' : state.historyLoaded ? '加载更早队列记录' : '读取队列历史',() => controller.loadHistory());more.disabled = state.historyLoading;history.append(more);
    }
    for (const row of state.history) history.append(renderItem(row,state,-1));
    if (state.historyLoaded && !state.history.length) history.append(el('p','meta','暂无已处理记录。'));
    root.append(history);
    if (focus) root.querySelector('[data-queue-focus="' + focus + '"]')?.focus();
  }
  function renderItem(row,state,index) {
    const card = el('article','native-queue-item');card.dataset.itemId = row.item_id;card.dataset.state = row.state;
    card.append(el('strong','native-queue-item-status',queueItemLabel(row)),el('p','native-delivery-text',row.text ?? '正文暂不可读取，待发消息已保留。'));
    if (row.command_id) card.append(el('p','meta','原命令：' + row.command_id));
    if (editing === row.item_id && row.allowed_actions.includes('edit')) {
      const editor = el('textarea','native-queue-edit');editor.value = editDraft;editor.rows = 3;
      editor.setAttribute('aria-label','编辑待发消息');editor.dataset.queueFocus = 'edit-' + row.item_id;
      editor.addEventListener('input',() => {editDraft = editor.value;});
      const save = button('保存修改',async () => {
        await controller.mutate({type:'edit',item_id:row.item_id,text:editDraft});
        const current = controller.getState().snapshot?.items.find(item => item.item_id === row.item_id);
        if (current?.text === editDraft) {editing = null;signature = '';update(controller.getState());}
      });save.disabled = !state.available || state.writing || !!state.operations.length;
      const cancel = button('放弃编辑',() => {editing = null;signature = '';update(controller.getState());});
      card.append(editor,save,cancel);return card;
    }
    const actions = el('div','native-queue-actions'), allowed = row.allowed_actions;
    const add = (name,action,key,disabled = false,permitted = state.available) => {
      const control = button(name,action);control.dataset.queueFocus = (key || name) + '-' + row.item_id;
      control.disabled = disabled || !permitted || state.writing || !!state.operations.length;actions.append(control);
    };
    if (allowed.includes('edit')) add('编辑',() => {editing = row.item_id;editDraft = row.text;signature = '';update(controller.getState());root.querySelector('.native-queue-edit')?.focus();},'edit');
    if (allowed.includes('pause')) add('暂停',() => controller.mutate({type:'pause',item_id:row.item_id}));
    if (allowed.includes('resume')) add('恢复',() => controller.mutate({type:'resume',item_id:row.item_id}));
    if (allowed.includes('move') && index >= 0) {
      add('上移',() => controller.mutate({type:'move',item_id:row.item_id,before_id:state.snapshot.items[index-1]?.item_id || null}),'up',index === 0);
      add('下移',() => controller.mutate({type:'move',item_id:row.item_id,before_id:state.snapshot.items[index+2]?.item_id || null}),'down',index === state.snapshot.items.length-1);
    }
    if (allowed.includes('cancel')) add('取消待发',() => controller.mutate({type:'cancel',item_id:row.item_id}),null,false,state.snapshot.capabilities.cancel === true);
    if (actions.childNodes.length) card.append(actions);
    return card;
  }
  return {update,dispose(){disposed = true;root.remove();}};
}
