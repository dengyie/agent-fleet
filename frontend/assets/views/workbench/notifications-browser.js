// No browser mutation runs until prepare()/subscribe() is called by a click.
const failure = code => Object.assign(new Error(code), {code});
function serverKey(value) {
  if (typeof value !== 'string' || !/^[A-Za-z0-9_-]+$/.test(value)) throw failure('notification_browser_unavailable');
  return Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - value.length % 4) % 4)), ch => ch.charCodeAt(0));
}
function activated(registration, timeoutMs) {
  if (registration.active?.state === 'activated') return Promise.resolve(registration);
  const worker = registration.installing || registration.waiting || registration.active;
  if (!worker) return Promise.reject(failure('notification_worker_unavailable'));
  return new Promise((resolve, reject) => {
    const finish = error => {clearTimeout(timer); worker.removeEventListener('statechange', change); error ? reject(error) : resolve(registration);};
    const change = () => {if (worker.state === 'activated') finish(); else if (worker.state === 'redundant') finish(failure('notification_worker_unavailable'));};
    const timer = setTimeout(() => finish(failure('notification_worker_unavailable')), timeoutMs);
    worker.addEventListener('statechange', change); change();
  });
}
export function createWorkbenchNotificationsBrowser({Notification = globalThis.Notification, navigator = globalThis.navigator,
  PushManager = globalThis.PushManager, isSecureContext = globalThis.isSecureContext, timeoutMs = 10000} = {}) {
  let registration = null, preparing = null;
  const supported = !!(isSecureContext && Notification && navigator?.serviceWorker && PushManager);
  const snapshot = () => Object.freeze({supported, permission: supported ? Notification.permission : 'unsupported',
    registered: !!registration?.active && registration.active.state === 'activated'});
  return {
    snapshot,
    prepare({signal} = {}) {
      if (!supported) return Promise.reject(failure('notification_browser_unavailable'));
      if (signal?.aborted) return Promise.reject(failure('notification_browser_unavailable'));
      if (preparing) return preparing;
      // requestPermission must be invoked before the first async boundary.
      let permission;
      try {permission = Notification.permission === 'default' ? Notification.requestPermission() : Promise.resolve(Notification.permission);}
      catch (_) {return Promise.reject(failure('notification_browser_unavailable'));}
      const task = Promise.resolve(permission).then(async granted => {
        if (signal?.aborted) throw failure('notification_browser_unavailable');
        if (granted !== 'granted') return snapshot();
        if (!registration?.active || registration.active.state !== 'activated') registration = await activated(await navigator.serviceWorker.register('/workbench-notification-sw.js',
          {scope: '/workbench', type: 'module', updateViaCache: 'none'}), timeoutMs);
        if (signal?.aborted) throw failure('notification_browser_unavailable');
        return snapshot();
      }).catch(() => {throw failure('notification_worker_unavailable');});
      preparing = task;
      task.finally(() => {if (preparing === task) preparing = null;}).catch(() => {});
      return task;
    },
    subscribe(publicKey) {
      if (!supported || Notification.permission !== 'granted' || !registration?.active || registration.active.state !== 'activated') {
        return Promise.reject(failure('notification_browser_unavailable'));
      }
      try {
        // Calling getSubscription() first would cross an async boundary and
        // lose user activation in browsers that require it for subscribe().
        return registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: serverKey(publicKey)})
          .then(subscription => subscription.toJSON())
          .then(value => ({endpoint: value.endpoint, keys: {p256dh: value.keys.p256dh, auth: value.keys.auth}}))
          .catch(() => {throw failure('notification_subscription_unavailable');});
      } catch (_) {return Promise.reject(failure('notification_subscription_unavailable'));}
    },
  };
}
