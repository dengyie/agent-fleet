import {parseNotificationPushPayload, notificationInboxUrl, NOTIFICATION_GENERIC_BODY} from './assets/api/workbench-notification-contracts.js';

// Module SW registration is an explicit O5b user action. This worker never
// fetches credentials, stores account identity, or calls a business endpoint.
if (typeof self !== 'undefined' && typeof self.addEventListener === 'function') self.addEventListener('push', event => {
  let payload;
  try {
    const raw = event.data?.text();
    if (typeof raw !== 'string' || new TextEncoder().encode(raw).length > 4096) return;
    payload = parseNotificationPushPayload(JSON.parse(raw));
  } catch (_) {return;}
  // The worker can outlive account changes. Without current page authority it
  // displays only generic copy, including when a former account chose preview.
  event.waitUntil(self.registration.showNotification('Agent Fleet', {body: NOTIFICATION_GENERIC_BODY,
    tag: payload.notification_id, renotify: false, data: {url: payload.url}}));
});

if (typeof self !== 'undefined' && typeof self.addEventListener === 'function') self.addEventListener('notificationclick', event => {
  event.notification.close();
  let url;
  try {url = new URL(notificationInboxUrl(event.notification.data?.url), self.location.origin).href;} catch (_) {return;}
  event.waitUntil((async () => {
    const clients = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    for (const client of clients) {
      let current; try {current = new URL(client.url);} catch (_) {continue;}
      if (current.origin !== self.location.origin || !['http:', 'https:'].includes(current.protocol)) continue;
      if (typeof client.navigate === 'function') {await client.navigate(url); await client.focus(); return;}
    }
    await self.clients.openWindow(url);
  })());
});
