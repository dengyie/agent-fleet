import {el, button} from './dom.js';

const queueLabels = {pending: '待发送', paused: '已暂停', blocked: '等待解除阻塞', committed: '已提交',
  received: '节点已接收', running: '执行中', unknown: '执行结果待确认', succeeded: '已完成', failed: '执行失败',
  cancelled: '已取消', expired: '已过期', rejected: '队列已拒绝'};

export function appendRuntimeFallback(card, controller, operation, {enabled = true, onSettled = () => {}} = {}) {
  const state = controller.getState();
  const fallback = state.fallbackOperations.find(value => value.body.parent_request_id === operation.receipt?.request_id);
  const action = (label, run, allowed = true) => {
    const node = button(label, async () => {await run(); onSettled();});
    node.disabled = !enabled || !allowed; card.append(node);
  };
  if (fallback) {
    card.append(el('p', 'meta', fallback.result ? '已转入待发队列 · ' + queueLabels[fallback.result.queue.state]
      : fallback.recoveryState === 'not_found' ? '尚未查到原转队操作' : '转队是否送达尚未确认'));
    action('查询原转队操作', () => controller.lookupQueueFallback(fallback.body.client_token), !state.writing);
    if (!fallback.result) {
      if (fallback.recoveryState === 'not_found') action('重试同一转队操作', () => controller.retryQueueFallback(fallback.body.client_token),
        controller.canRetryFallback(fallback.body.client_token));
    }
    return;
  }
  if (state.confirmationToken === operation.body.client_token) {
    card.append(el('p', 'meta', '将原补充加入下一轮待发队列，内容保持原样。'));
    action('确认转入队列', () => controller.queueFallback(operation.body.client_token), controller.canQueueFallback(operation.body.client_token));
    action('取消转队', () => controller.cancelQueueFallback());
  } else if (controller.canQueueFallback(operation.body.client_token)) {
    action('转入待发队列', () => controller.prepareQueueFallback(operation.body.client_token));
  }
}
