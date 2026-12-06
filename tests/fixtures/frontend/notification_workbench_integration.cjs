const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const [origin, scenario] = process.argv.slice(2), fixture = JSON.parse(fs.readFileSync(0, 'utf8'));
const notificationPath = /^\/api\/workbench\/notification-/;
const workbench = (off = false) => '/workbench?kind=platform&ref=' + (off ? fixture.off_ref : fixture.ref);
const settings = page => page.getByRole('region', {name: '浏览器通知设置', exact: true});
const pane = page => page.locator('.workbench-pane');
const mutations = log => log.requests.filter(row => notificationPath.test(row.path) && row.method === 'POST');
const notificationRequests = log => log.requests.filter(row => notificationPath.test(row.path));
const navigate = (page, destination) => page.evaluate(destination => window.dispatchEvent(
  new CustomEvent('fleet:navigate', {detail: {path: destination}})), destination);
fs.mkdirSync(fixture.evidence, {recursive: true});

async function cookie(context, base, user) {
  await context.addCookies([{name: 'fleet_session', value: user.token, url: base,
    httpOnly: true, sameSite: 'Lax'}]);
}
function observe(page, base) {
  const log = {requests: [], responses: [], errors: []};
  page.on('pageerror', error => log.errors.push(error.message));
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.origin === base && url.pathname.startsWith('/api/')) log.requests.push({method: request.method(),
      path: url.pathname, query: Object.fromEntries(url.searchParams),
      expectedOperator: request.headers()['x-expected-operator'] || null,
      body: request.postData() ? JSON.parse(request.postData()) : null});
  });
  page.on('response', async response => {
    const url = new URL(response.url());
    if (url.origin === base && notificationPath.test(url.pathname)) {
      try {log.responses.push({method: response.request().method(), path: url.pathname,
        status: response.status(), body: await response.json()});} catch (_) { /* aborted read */ }
    }
  });
  return log;
}
async function browserBoundary(context) {
  await context.addInitScript(() => {
    window.__notificationPermissionCalls = 0;
    if (globalThis.Notification) {
      const original = Notification.requestPermission.bind(Notification);
      Notification.requestPermission = (...args) => {window.__notificationPermissionCalls++; return original(...args);};
    }
  });
}
async function shellReady(page, {enabled = true} = {}) {
  await page.getByRole('heading', {level: 1, name: 'Agent 工作台', exact: true}).waitFor();
  await settings(page).waitFor();
  if (enabled) {
    await page.waitForFunction(() => document.querySelector('.workbench-notifications')?.dataset.state === 'ready'
      && !document.querySelector('.workbench-notifications input[name="timezone"]').disabled);
  } else {
    await settings(page).locator('empty-state:not([hidden])').waitFor();
  }
  await page.waitForFunction(() => document.querySelectorAll('.workbench-pane').length === 1
    && !document.querySelector('.workbench-pane textarea').disabled
    && document.querySelector('.workbench-pane .assistant-messages').textContent.includes('Original source transcript owner_0'));
  assert.equal(await page.locator('h1:visible').count(), 1);
}
async function overflow(page) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true,
    'the original shell, pane, inbox and notification controls fit the viewport');
}
async function screenshot(page, filename, {notifications = false} = {}) {
  await (notifications ? settings(page) : page.locator('#page-heading')).scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(fixture.evidence, filename), fullPage: false});
}
async function readPreferences(page, user) {
  return page.evaluate(async id => {
    const api = await import('/assets/api/client.js');
    return api.getWorkbenchNotificationPreferences({accountId: id});
  }, user.id);
}
async function assertPassive(page, log, user) {
  assert.deepEqual(mutations(log), [], 'mount/cache/resume must not auto POST notification state');
  assert.ok(notificationRequests(log).length >= 3);
  assert.ok(notificationRequests(log).every(row => row.method === 'GET' && row.expectedOperator === user.id));
  assert.equal(await page.evaluate(() => window.__notificationPermissionCalls), 0, 'mount does not ask browser permission');
  assert.equal(await page.evaluate(async () => (await navigator.serviceWorker.getRegistrations()).length), 0,
    'mount does not register a worker');
}
async function gateOff(browser, width) {
  const context = await browser.newContext({viewport: {width, height: 1000}, reducedMotion: 'reduce'});
  await browserBoundary(context); await cookie(context, fixture.off_origin, fixture.off_user);
  const page = await context.newPage(), log = observe(page, fixture.off_origin);
  try {
    await page.goto(fixture.off_origin + workbench(true)); await shellReady(page, {enabled: false});
    await navigate(page, '/assistant'); await page.getByLabel('给助手的任务', {exact: true}).waitFor();
    await navigate(page, workbench(true)); await shellReady(page, {enabled: false}); await overflow(page);
    const reads = notificationRequests(log);
    assert.ok(reads.length >= 1);
    assert.ok(reads.every(row => row.method === 'GET' && row.path === '/api/workbench/notification-capabilities'
      && row.expectedOperator === fixture.off_user.id), 'gate off probes capabilities only');
    assert.deepEqual(mutations(log), []); assert.deepEqual(log.errors, []);
    assert.equal(await page.evaluate(() => window.__notificationPermissionCalls), 0);
    assert.equal(await page.evaluate(async () => (await navigator.serviceWorker.getRegistrations()).length), 0);
    await screenshot(page, 'notification-shell-gate-off-' + width + '.png', {notifications: true});
    return log;
  } finally {await context.close();}
}
async function workerActivation(page) {
  const response = await page.request.get(origin + '/workbench-notification-sw.js');
  assert.equal(response.status(), 200);
  assert.match(response.headers()['content-type'], /(?:application|text)\/javascript/);
  assert.equal(response.headers()['cache-control'], 'no-cache');
  assert.equal(response.headers()['x-content-type-options'], 'nosniff');
  assert.equal(await response.text(), fs.readFileSync(path.join(process.cwd(), 'frontend/workbench-notification-sw.js'), 'utf8'));
  // Dispatch remains off, so the real UI correctly disables browser setup.
  // Exercise its original adapter separately with only permission injected;
  // ServiceWorkerContainer, module dependency evaluation and activation are real.
  const actual = await page.evaluate(async () => {
    const {createWorkbenchNotificationsBrowser} = await import('/assets/views/workbench/notifications-browser.js');
    const adapter = createWorkbenchNotificationsBrowser({Notification: {permission: 'granted'},
      navigator, isSecureContext, PushManager, timeoutMs: 5000});
    await adapter.prepare();
    const registration = await navigator.serviceWorker.getRegistration('/workbench');
    const value = {state: adapter.snapshot(), scope: registration.scope,
      script: registration.active.scriptURL, active: registration.active.state};
    await registration.unregister(); return value;
  });
  assert.equal(actual.active, 'activated'); assert.equal(actual.state.registered, true);
  assert.equal(actual.scope, origin + '/workbench'); assert.equal(actual.script, origin + '/workbench-notification-sw.js');
  return actual;
}
async function identity(browser, width) {
  const off = await gateOff(browser, width), [owner, replacement] = fixture.users;
  const context = await browser.newContext({viewport: {width, height: 1000}, reducedMotion: 'reduce'});
  await browserBoundary(context); await cookie(context, origin, owner);
  const page = await context.newPage(), log = observe(page, origin);
  page.setDefaultTimeout(12000);
  try {
    await page.goto(origin + workbench()); await shellReady(page);
    await page.evaluate(() => {window.__notificationShellRoot = document.querySelector('.workbench-view');});
    await assertPassive(page, log, owner); await overflow(page);
    await screenshot(page, 'notification-shell-workspace-' + width + '.png');
    await screenshot(page, 'notification-shell-settings-' + width + '.png', {notifications: true});
    assert.equal(await settings(page).getByRole('button', {name: '授权并注册浏览器通知', exact: true}).isDisabled(), true);
    assert.equal(await settings(page).getByRole('button', {name: '订阅并绑定当前账号', exact: true}).isDisabled(), true);
    await navigate(page, '/assistant'); await page.getByLabel('给助手的任务', {exact: true}).waitFor();
    await navigate(page, workbench()); await shellReady(page);
    assert.equal(await page.evaluate(() => window.__notificationShellRoot === document.querySelector('.workbench-view')), true,
      'notification integration uses the original cached workbench');
    await assertPassive(page, log, owner);
    const before = await readPreferences(page, owner), changed = width === 1440 ? 'Asia/Singapore' : 'Europe/London';
    await settings(page).locator('input[name="timezone"]').fill(changed);
    await settings(page).getByRole('button', {name: '保存当前账号偏好', exact: true}).click();
    await settings(page).getByText('当前账号的通知偏好已保存。', {exact: true}).waitFor();
    const saved = await readPreferences(page, owner);
    assert.equal(saved.timezone, changed); assert.equal(saved.revision, String(BigInt(before.revision) + 1n));
    assert.equal(saved.owner_id, owner.id); assert.equal(mutations(log).length, 1);
    assert.equal(mutations(log)[0].body.expected_revision, before.revision);
    assert.equal(mutations(log)[0].expectedOperator, owner.id);
    await page.reload(); await shellReady(page);
    assert.equal(await settings(page).locator('input[name="timezone"]').inputValue(), changed,
      'the original shell reload reads the committed SQLite preference');
    assert.equal(mutations(log).length, 1, 'reload does not replay confirmed mutation');
    const worker = await workerActivation(page);
    assert.equal(mutations(log).length, 1, 'native worker activation never binds, saves or dispatches');
    assert.equal(await page.evaluate(() => window.__notificationPermissionCalls), 0);
    await cookie(context, origin, replacement);
    const foreignBefore = await readPreferences(page, replacement);
    await settings(page).locator('input[name="timezone"]').fill('Pacific/Auckland');
    await settings(page).getByRole('button', {name: '保存当前账号偏好', exact: true}).click();
    await page.waitForFunction(() => document.querySelector('.workbench-notifications')?.dataset.state === 'revoked'
      || document.querySelector('.workbench-view')?.textContent === '');
    if (await settings(page).count()) {
      assert.equal(await settings(page).locator('.workbench-notifications-content').isHidden(), true);
      assert.equal(await settings(page).locator('input[name="timezone"]').inputValue(), '', 'old owner form values clear');
      assert.equal(await settings(page).getByRole('button', {name: '刷新通知状态', exact: true}).isDisabled(), true);
    } else {
      assert.equal(await page.locator('.workbench-view').textContent(), '',
        'the shared original account journal can revoke and clear the complete old workbench');
    }
    const foreignAfter = await readPreferences(page, replacement);
    assert.deepEqual(foreignAfter, foreignBefore, 'silent cookie switch cannot persist old intent under the new owner');
    const posts = mutations(log); assert.equal(posts.length, 2);
    const stale = log.responses.find(row => row.method === 'POST' && row.status === 409);
    assert.equal(stale?.body.error, 'notification_identity_changed');
    assert.ok(posts.every(row => row.expectedOperator === owner.id));
    assert.equal(posts[1].body.expected_revision, saved.revision);
    assert.deepEqual(log.errors, []); await overflow(page);
    await screenshot(page, 'notification-shell-revoked-' + width + '.png');
    return {width, off, log, worker, savedRevision: saved.revision, replacementRevision: foreignAfter.revision};
  } catch (error) {
    fs.writeFileSync(path.join(fixture.evidence, 'notification-shell-FAILED-' + width + '.json'), JSON.stringify({log,
      workbenchText: await page.locator('.workbench-view').textContent().catch(() => null)}, null, 2));
    await page.screenshot({path: path.join(fixture.evidence, 'notification-shell-FAILED-' + width + '.png')}).catch(() => {});
    throw error;
  } finally {await context.close();}
}
async function resume(browser, width) {
  const context = await browser.newContext({viewport: {width, height: 1000}, reducedMotion: 'reduce'});
  await browserBoundary(context); await cookie(context, origin, fixture.users[0]);
  const page = await context.newPage(), log = observe(page, origin);
  let release, held = false;
  const blocked = new Promise(resolve => {release = resolve;});
  try {
    await page.goto(origin + workbench()); await shellReady(page);
    const originalDraft = 'Keep original source draft ' + width;
    await pane(page).locator('textarea').fill(originalDraft); await pane(page).locator('textarea').dispatchEvent('input');
    await navigate(page, '/assistant'); await page.getByLabel('给助手的任务', {exact: true}).waitFor();
    await page.route('**/api/workbench/notification-capabilities', async route => {
      held = true; await blocked; await route.continue().catch(() => {});
    });
    const before = log.requests.length;
    await navigate(page, workbench());
    await page.waitForFunction(() => !!document.querySelector('.workbench-view'));
    const started = Date.now();
    while (!held && Date.now() - started < 2000) await page.waitForTimeout(20);
    assert.equal(held, true, 'the delayed endpoint is the real original client notification capability request');
    let independent = true;
    try {await page.waitForFunction(draft => document.querySelector('.workbench-pane textarea')?.value === draft
      && document.querySelector('.workbench-pane .assistant-messages')?.textContent.includes('Original source transcript owner_0'),
    originalDraft, {timeout: 1800});} catch (_) {independent = false;}
    const report = {width, independent, elapsedMs: Date.now() - started, held,
      requestsWhileNotificationHeld: log.requests.slice(before),
      visibleDraft: await pane(page).locator('textarea').inputValue(),
      transcriptVisible: (await pane(page).locator('.assistant-messages').innerText()).includes('Original source transcript owner_0')};
    fs.writeFileSync(path.join(fixture.evidence, 'notification-resume-' + width + '.json'), JSON.stringify(report, null, 2));
    assert.equal(independent, true, 'slow optional notification capability GET must not block original pane authorization/transcript/draft restoration: ' + JSON.stringify(report));
    assert.ok(report.requestsWhileNotificationHeld.some(row => row.path === '/api/workbench/capabilities'));
    assert.ok(report.requestsWhileNotificationHeld.some(row => row.path.endsWith('/open')));
    release(); await page.unroute('**/api/workbench/notification-capabilities'); await shellReady(page);
    await assertPassive(page, log, fixture.users[0]); assert.deepEqual(log.errors, []); await overflow(page);
    await screenshot(page, 'notification-shell-resume-' + width + '.png'); return report;
  } finally {release(); await context.close();}
}
(async () => {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless: true});
  try {
    const results = [];
    for (const width of [1440, 390]) results.push(await ({identity, resume}[scenario])(browser, width));
    fs.writeFileSync(path.join(fixture.evidence, 'notification-integration-' + scenario + '.json'), JSON.stringify(results, null, 2));
    console.log(JSON.stringify({passed: true, scenario, widths: [1440, 390], evidence: fixture.evidence,
      boundary: 'Real Hub, original shell/client, account cookies, SQLite CAS and native module Service Worker activation; dispatch off, no real push delivery'}));
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
