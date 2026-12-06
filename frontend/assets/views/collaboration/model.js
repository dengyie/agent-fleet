const ACTIVE = new Set(['queued', 'running', 'waiting_node', 'waiting_external', 'waiting_approval', 'paused']);
export const STATUS = Object.freeze({queued:'排队中', running:'执行中', waiting_node:'等待节点', waiting_external:'等待回执', waiting_approval:'等待授权', paused:'已暂停', cancelling:'正在停止', succeeded:'执行完成', failed:'失败', unknown:'需要核对', cancelled:'已取消', pending:'等待中', passed:'通过', inconclusive:'不确定', accepted:'已接受', rejected:'已退回', awaiting_acceptance:'等待验收', delivered:'已交付', registration_required:'等待可信注册', registration_stale:'注册已过期', dispatch_disabled:'派发已关闭', input_resolution_required:'等待输入解析', executor_missing:'执行器缺失', executor_unavailable:'执行器不可用', executor_unsupported:'执行器不支持'});
export const REASONS = Object.freeze({external_status_unconfirmed:'外部状态尚未确认', external_observation_unavailable:'暂时无法读取外部任务', external_input_required:'等待外部输入', registration_required:'此模板尚未完成可信执行注册'});
export function status(value) { return STATUS[value] || value || '未知'; }
export function active(value) { return ACTIVE.has(value); }
export function timelineStatus(step) { return step.execution_state === 'succeeded' ? 'done' : step.execution_state === 'failed' || step.execution_state === 'unknown' ? 'error' : step.execution_state === 'running' ? 'running' : 'pending'; }
export function isSafeId(value) { return typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:~-]{0,127}$/.test(value); }
