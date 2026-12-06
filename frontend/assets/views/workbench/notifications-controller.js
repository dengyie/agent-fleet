import {parseNotificationCapabilities, parseNotificationPreferences, parseNotificationDevices, notificationPreferencesBody,
  notificationSubscription, notificationRequestDigest, verifyNotificationReceipt} from '../../api/workbench-notification-contracts.js';
import {createWorkbenchNotificationJournal, createWorkbenchNotificationRecovery} from './notification-journal.js';
import {createWorkbenchNotificationsBrowser} from './notifications-browser.js';
import {createWorkbenchNotificationDeviceStore} from './notifications-device.js';

const clone = value => value == null ? value : JSON.parse(JSON.stringify(value));
const unresolved = operation => operation && operation.state !== 'confirmed' ? operation : null;
const failureText = error => error?.code === 'notification_subscription_conflict'
  ? '此浏览器订阅仍绑定其他设备或账号。请登录原账号显式解除绑定，再回到当前账号绑定。'
  : error?.code === 'notification_changed' ? '设备或偏好版本已变化。原操作保留，请只读核对回执。'
  : error?.code === 'notification_device_storage_unavailable' ? '本地持久存储不可用，无法安全绑定此浏览器。'
  : error?.code?.startsWith('notification_browser') || error?.code === 'notification_worker_unavailable'
    ? '浏览器通知尚未就绪，请检查权限与安全连接后重试授权。'
    : error?.code === 'notification_subscription_unavailable' ? '浏览器未能创建订阅，请检查通知权限后再次点击。'
    : '通知服务暂时无法核对结果。已发出的原操作会保留，请使用原标识只读查证。';

export function createWorkbenchNotificationsController({api, identity = {}, identitySignal = identity.signal,
  apiOrigin = globalThis.window?.FleetConfig?.apiBaseUrl || '/api', journalOptions, journal: suppliedJournal,
  browser = createWorkbenchNotificationsBrowser(), deviceStore: suppliedStore, onChange = () => {}} = {}) {
  const accountId = identity.accountId || null;
  const journal = suppliedJournal || createWorkbenchNotificationJournal({...journalOptions, apiOrigin, accountId, identitySignal});
  const deviceStore = suppliedStore || (accountId ? createWorkbenchNotificationDeviceStore({...journalOptions, apiOrigin, accountId}) : null);
  let disposed = false, suspended = false, generation = 0, loading = null;
  const aborters = new Set();
  const state = {loaded: false, enabled: false, dispatchEnabled: false, capabilities: null, preferences: null, device: null,
    deviceId: null, browser: browser.snapshot(), pending: null, busy: false, writing: false, preparing: false,
    durable: journal.status().durable === true, revoked: !accountId || identitySignal?.aborted === true, error: '', notice: ''};
  const snapshot = () => Object.freeze(clone(state));
  const active = version => !disposed && !suspended && !state.revoked && !identitySignal?.aborted && generation === version && !journal.status().revoked;
  const publish = () => {if (!disposed && (!suspended || state.revoked)) onChange(snapshot());};
  const options = controller => ({accountId, signal: controller.signal});
  function request() {const controller = new AbortController(); aborters.add(controller); return controller;}
  function stop() {generation++; for (const controller of aborters) controller.abort(); aborters.clear(); loading = null; state.busy = false; state.writing = false; state.preparing = false;}
  function revokeIdentity() {
    if (state.revoked) return;
    stop(); state.revoked = true;
    Object.assign(state, {loaded: false, enabled: false, dispatchEnabled: false, capabilities: null, preferences: null, device: null,
      deviceId: null, pending: null, durable: false, error: '账号身份已变化，请重新打开通知设置。', notice: ''});
    Promise.resolve(journal.clearAccount?.()).catch(() => {}); publish();
  }
  function failure(error) {
    if ([401, 403].includes(error?.status) || error?.code === 'notification_identity_changed') {revokeIdentity(); return;}
    state.error = failureText(error);
  }
  const recovery = createWorkbenchNotificationRecovery({api: {async lookupWorkbenchNotificationOperation(token, query) {
    try {return await api.lookupWorkbenchNotificationOperation(token, query);}
    catch (error) {
      if ([401, 403].includes(error?.status) || error?.code === 'notification_identity_changed') revokeIdentity();
      throw error;
    }
  }}, journal, accountId, identitySignal});
  const unsubscribe = journal.subscribe?.(revokeIdentity);
  identitySignal?.addEventListener('abort', revokeIdentity, {once: true});

  async function readPending(version) {
    const saved = await journal.readPending();
    if (!active(version)) return;
    state.durable = saved.ok === true && journal.status().durable === true;
    state.pending = clone(unresolved(saved.operation));
  }
  async function refresh() {
    const version = generation;
    if (!active(version) || state.writing || state.preparing) return;
    if (loading) return loading;
    const controller = request(); state.busy = true; state.error = ''; state.notice = ''; publish();
    const task = (async () => {
      try {
        const caps = parseNotificationCapabilities(await api.getWorkbenchNotificationCapabilities(options(controller)));
        if (!active(version)) return;
        state.capabilities = caps; state.enabled = caps.enabled; state.dispatchEnabled = caps.dispatch_enabled;
        if (!caps.enabled) {state.loaded = true; state.preferences = null; state.device = null; return;}
        const [preferences, devices, deviceId] = await Promise.all([
          api.getWorkbenchNotificationPreferences(options(controller)), api.listWorkbenchNotificationDevices(options(controller)),
          deviceStore?.resolve().catch(() => null),
        ]);
        if (!active(version)) return;
        state.preferences = parseNotificationPreferences(preferences, accountId);
        const rows = parseNotificationDevices(devices).devices;
        state.deviceId = deviceId || null; state.device = clone(rows.find(row => row.device_id === deviceId) || null);
        await readPending(version);
        if (!active(version)) return;
        state.loaded = true;
        if (!deviceId) state.error = '本地设备标识无法持久保存，已禁用绑定与写入。';
      } catch (error) {
        if (active(version)) {
          state.loaded = false;
          if (error?.status === 404) {state.enabled = false; state.capabilities = null; state.preferences = null; state.device = null; state.error = '通知服务尚未启用。';}
          else failure(error);
        }
      } finally {aborters.delete(controller); if (active(version)) {state.busy = false; state.browser = browser.snapshot(); publish();}}
    })();
    loading = task;
    try {return await task;} finally {if (loading === task) loading = null;}
  }
  async function recover() {
    const version = generation;
    if (!active(version) || state.writing || state.preparing || state.busy) return;
    state.busy = true; state.error = ''; publish();
    try {await recovery.recover(); await readPending(version);}
    finally {if (active(version)) {state.busy = false; publish();}}
    if (active(version) && !state.pending) await refresh();
  }
  function writable() {
    return active(generation) && state.loaded && state.enabled && !!state.deviceId && state.durable && journal.status().durable === true &&
      !state.busy && !state.writing && !state.preparing && !state.pending;
  }
  async function dispatch(kind, payload) {
    const version = generation;
    if (!active(version)) return;
    let body = payload;
    const token = crypto.randomUUID();
    body = {...body, client_token: token};
    const intent = {kind, deviceId: kind === 'preferences' ? null : state.deviceId, clientToken: token,
      expectedRevision: body.expected_revision, requestDigest: await notificationRequestDigest(kind, body), createdAt: Date.now()};
    if (!active(version)) return;
    const reserved = await journal.reserve(intent);
    if (!active(version)) return;
    state.pending = clone(unresolved(reserved.operation));
    if (!reserved.dispatch) {state.durable = journal.status().durable === true; state.error = '原操作尚未核实或持久记录不可用，未发出新请求。'; return;}
    const controller = request(); publish();
    try {
      const response = kind === 'bind' ? await api.bindWorkbenchNotificationDevice(intent.deviceId, body, options(controller))
        : kind === 'revoke' ? await api.revokeWorkbenchNotificationDevice(intent.deviceId, body, options(controller))
          : await api.saveWorkbenchNotificationPreferences(body, options(controller));
      if (!active(version)) return;
      const receipt = await verifyNotificationReceipt(response, intent, accountId);
      if (!active(version)) return;
      const saved = await journal.recordLookup(token, 'confirmed', receipt);
      if (!active(version)) return;
      if (!saved.ok) {state.error = '服务端回执已返回，但本地确认尚未持久保存，请只读查证原操作。'; return;}
      state.pending = null;
      if (kind === 'preferences') state.preferences = clone(receipt.preferences); else state.device = clone(receipt.device);
      state.notice = kind === 'bind' ? '当前账号的设备绑定已确认。通知偏好需单独保存。'
        : kind === 'revoke' ? '当前账号的设备绑定已解除。浏览器共享订阅保持可用。' : '当前账号的通知偏好已保存。';
    } catch (error) {if (active(version)) failure(error);}
    finally {body = null; payload = null; aborters.delete(controller);}
  }
  function prepareBrowser() {
    const version = generation;
    if (!active(version) || state.busy || state.writing || state.preparing || !state.enabled || !state.dispatchEnabled) return Promise.resolve();
    state.preparing = true; state.error = ''; publish();
    const controller = request();
    // This call is deliberately outside an async continuation.
    let task; try {task = browser.prepare({signal: controller.signal});} catch (error) {task = Promise.reject(error);}
    return Promise.resolve(task).then(() => {
      if (!active(version)) return;
      state.browser = browser.snapshot();
      state.notice = state.browser.permission === 'granted' && state.browser.registered ? '浏览器通知已就绪，请点击订阅并绑定当前账号。' : '';
      if (state.browser.permission === 'denied') state.error = '浏览器已拒绝通知。请在浏览器站点设置中修改权限。';
    }).catch(error => {if (active(version)) failure(error);})
      .finally(() => {aborters.delete(controller); if (active(version)) {state.preparing = false; publish();}});
  }
  function subscribeAndBind() {
    const version = generation;
    if (!writable() || !state.dispatchEnabled || state.browser.permission !== 'granted' || !state.browser.registered) return Promise.resolve();
    state.writing = true; state.error = ''; state.notice = ''; publish();
    // PushManager.subscribe starts directly in this click handler. No storage,
    // capability fetch, or revision lookup may precede it through an await.
    let task; try {task = browser.subscribe(state.capabilities.public_key);} catch (error) {task = Promise.reject(error);}
    return Promise.resolve(task).then(async raw => {
      if (!active(version)) return;
      let subscription = notificationSubscription(raw);
      try {await dispatch('bind', {expected_revision: state.device?.revision || null, subscription});}
      finally {subscription = null; raw = null;}
    }).catch(error => {if (active(version)) failure(error);})
      .finally(() => {if (active(version)) {state.writing = false; state.browser = browser.snapshot(); publish();}});
  }
  async function mutate(kind, value, expectedRevision) {
    const version = generation;
    if (!writable() || kind === 'revoke' && !state.device?.enabled) return;
    if (kind === 'preferences' && expectedRevision !== undefined && expectedRevision !== state.preferences.revision) {
      state.error = '已保存偏好在编辑期间发生变化，请先还原已保存偏好后重新编辑。'; publish(); return;
    }
    state.writing = true; state.error = ''; state.notice = ''; publish();
    try {
      await dispatch(kind, kind === 'preferences' ? {expected_revision: state.preferences.revision, preferences: notificationPreferencesBody(value)}
        : {expected_revision: state.device.revision});
    } catch (error) {if (active(version)) failure(error);}
    finally {if (active(version)) {state.writing = false; publish();}}
  }
  return {
    getState: snapshot,
    async mount() {await refresh(); if (state.pending) await recover();}, refresh, recover, prepareBrowser, subscribeAndBind,
    save: (value, {expectedRevision} = {}) => mutate('preferences', value, expectedRevision), revoke: () => mutate('revoke'),
    suspend() {if (disposed) return; suspended = true; stop(); recovery.suspend(); journal.suspend();},
    async resume() {if (disposed || state.revoked || identitySignal?.aborted) return; suspended = false; journal.resume(); await recovery.resume(); await refresh();},
    dispose() {if (disposed) return; disposed = true; stop(); unsubscribe?.(); recovery.dispose(); journal.dispose(); deviceStore?.dispose(); identitySignal?.removeEventListener('abort', revokeIdentity);},
  };
}
