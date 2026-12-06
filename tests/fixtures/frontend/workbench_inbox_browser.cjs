const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const origin = process.argv[2], settings = JSON.parse(process.env.FLEET_WORKBENCH_INBOX_FIXTURE);
fs.mkdirSync(settings.evidence, {recursive: true});
(async () => {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless: true});
  try {for (const width of [1440, 390]) {
    const expectedRows = width === 1440 ? 2 : 1; // The first viewport revokes its own source before the second starts.
    const context = await browser.newContext({viewport: {width, height: 1000}});
    await context.addCookies([{name: 'fleet_session', value: settings.user_token, url: origin, httpOnly: true, sameSite: 'Lax'}]);
    const page = await context.newPage(), requests = [], errors = [], apiResponses = [];
    page.setDefaultTimeout(12000);
    page.on('request', request => {if (request.url().startsWith(origin + '/api/')) requests.push({method: request.method(), url: request.url(), body: request.postData()});});
    page.on('response', async response => {
      if (/\/api\/workbench\/inbox(?:\?|$)/.test(response.url())) {
        try {apiResponses.push(await response.json());} catch (error) { /* injected transport failure */ }
      }
    });
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(origin + '/__workbench_inbox__');
    await page.evaluate(async ({accountId}) => {
      window.FleetConfig = {apiBaseUrl: '/api'};
      const {mountWorkbenchInbox} = await import('/__inbox_modules__/assets/views/workbench/inbox.js');
      const request = async (path, options = {}) => {
        const response = await fetch('/api/workbench/' + path, {method: 'GET', cache: 'no-store', credentials: 'same-origin', ...options});
        const body = await response.json(); if (!response.ok) throw {status: response.status, code: body.error}; return body;
      };
      window.inboxApi = {
        getWorkbenchInboxCapabilities: options => request('inbox-capabilities', options),
        listWorkbenchInbox: ({limit, cursor, signal}) => request('inbox?limit=' + limit + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''), {signal}),
        markWorkbenchInboxRead: (id, payload, {signal}) => request('inbox/' + id + '/read', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload), signal}),
        openWorkbenchInboxItem: (id, {signal}) => request('inbox/' + id + '/open', {signal}),
      };
      window.inboxOpened = []; window.inboxIdentity = new AbortController();
      window.mountInbox = (enabled = false, initialItemId = null) => mountWorkbenchInbox(document.querySelector('#fixture'), {
        api: inboxApi, identity: {accountId, signal: inboxIdentity.signal}, enabled, initialItemId,
        onOpen: link => inboxOpened.push(link),
      });
      window.inboxCleanup = mountInbox();
    }, {accountId: settings.user_id});
    await page.getByText('收件箱尚未启用', {exact: true}).waitFor();
    assert.equal(requests.length, 0, 'feature-off sends no inbox GET, capabilities or open');
    await page.evaluate(() => inboxCleanup.update({enabled: true}));
    await page.waitForFunction(() => inboxCleanup.getState().loaded && !inboxCleanup.getState().busy);
    assert.equal(await page.locator('.workbench-inbox-card').count(), expectedRows, 'ordinary owner only sees currently authorized metadata rows');
    const state = await page.evaluate(() => inboxCleanup.getState());
    assert.deepEqual(state.kinds, ['platform']);
    assert.ok(state.items.every(row => row.summary === '平台执行失败' && row.resolved === false));
    const targetLink = '/conversation/inbox_conv_user_' + width;
    let targetId;
    for (const row of state.items) {
      const response = await context.request.get(origin + '/api/workbench/inbox/' + row.item_id + '/open');
      if ((await response.json()).deep_link === targetLink) targetId = row.item_id;
    }
    assert.ok(targetId);
    await page.locator('[data-inbox-id="' + targetId + '"] .workbench-inbox-select').click();
    assert.equal(requests.filter(request => request.method === 'POST').length, 0);
    assert.equal(requests.filter(request => request.url.endsWith('/open')).length, 0, 'selection never auto-opens');
    const region = page.getByRole('region', {name: '通知详情', exact: true});
    await region.getByRole('button', {name: '标为已读', exact: true}).click();
    await page.getByText('已标为已读；来源是否解决由原服务核实。', {exact: true}).waitFor();
    const readState = await page.evaluate(id => inboxCleanup.getState().items.find(row => row.item_id === id), targetId);
    assert.equal(readState.state, 'read'); assert.equal(readState.resolved, false);
    assert.equal(await region.getByRole('button', {name: '标为已读', exact: true}).count(), 0);
    await region.getByRole('button', {name: '打开来源', exact: true}).click();
    await page.waitForFunction(link => inboxOpened.includes(link), targetLink);
    const openedCount = await page.evaluate(() => inboxOpened.length);

    await page.route('**/api/workbench/inbox/' + targetId + '/open', route => route.fulfill({status: 503, json: {error: 'inbox_source_unavailable'}}), {times: 1});
    await region.getByRole('button', {name: '打开来源', exact: true}).click();
    await page.getByText(/来源暂时不可用，当前结果仍待核实/).waitFor();
    assert.equal(await page.evaluate(() => inboxOpened.length), openedCount);
    assert.equal(await page.evaluate(id => inboxCleanup.getState().items.find(row => row.item_id === id).resolved, targetId), false);

    await page.route('**/api/workbench/inbox?*', async route => {
      const response = await route.fetch(), body = await response.json();
      await route.fulfill({response, json: {...body, source_status: 'partial', partial_sources: ['platform'], warning_codes: ['scan_incomplete']}});
    }, {times: 1});
    await page.getByRole('button', {name: '刷新收件箱', exact: true}).click();
    await page.getByText(/来源只返回部分摘要/).waitFor();
    assert.equal(await page.locator('.workbench-inbox-card').count(), expectedRows);
    await page.screenshot({path: path.join(settings.evidence, 'inbox-partial-' + width + '.png'), fullPage: false});

    const outsideId = 'wbi_' + 'f'.repeat(32);
    await page.evaluate(id => inboxCleanup.update({initialItemId: id}), outsideId);
    await page.getByText('通知摘要尚未载入', {exact: true}).waitFor();
    assert.equal(await region.getByRole('button', {name: '标为已读', exact: true}).count(), 0);
    const beforeOutside = requests.filter(request => request.url.endsWith('/open')).length;
    await region.getByRole('button', {name: '打开来源', exact: true}).click();
    await page.getByText('通知来源已不可访问，已清除旧摘要。', {exact: true}).waitFor();
    assert.equal(requests.filter(request => request.url.endsWith('/open')).length, beforeOutside + 1);
    assert.equal(await page.evaluate(() => inboxCleanup.getState().selectedId), null);

    await page.locator('[data-inbox-id="' + targetId + '"] .workbench-inbox-select').click();
    const revoke = await context.request.get(origin + '/__inbox_fixture__/revoke/' + width); assert.equal(revoke.status(), 200);
    await region.getByRole('button', {name: '打开来源', exact: true}).click();
    await page.waitForFunction(id => !inboxCleanup.getState().items.some(row => row.item_id === id) && inboxCleanup.getState().selectedId === null, targetId);
    assert.equal(await page.locator('[data-inbox-id="' + targetId + '"]').count(), 0);

    await page.evaluate(async () => {inboxCleanup.suspend(); await inboxCleanup.resume();});
    await page.waitForFunction(() => !inboxCleanup.getState().busy);
    const posts = requests.filter(request => request.method === 'POST');
    assert.equal(posts.length, 1, 'read is the only POST across clicks, refresh, deep links and resume');
    assert.ok(posts[0].url.endsWith('/read'));
    assert.deepEqual(Object.keys(JSON.parse(posts[0].body)), ['request_id']);
    assert.equal(requests.some(request => /\/(turns|acceptance|control|messages|launch|prompt-queue)(?:[/?]|$)/.test(request.url)), false);
    assert.equal(JSON.stringify(apiResponses).includes('PRIVATE'), false);
    assert.equal(JSON.stringify(apiResponses).includes('inbox_conv_'), false);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);

    // Hold a real response, replace the identity, then release the old owner.
    let held, release;
    const blocked = new Promise(resolve => {held = resolve;}), released = new Promise(resolve => {release = resolve;});
    await page.route('**/api/workbench/inbox?*', async route => {const response = await route.fetch(); held(); await released; try {await route.fulfill({response});} catch (error) { /* the identity fence aborts the request */ }}, {times: 1});
    await page.evaluate(() => {window.oldInboxRefresh = inboxCleanup.refresh();}); await blocked;
    await page.evaluate(() => inboxIdentity.abort());
    assert.equal(await page.locator('.workbench-inbox-card').count(), 0);
    release(); await page.evaluate(() => oldInboxRefresh);
    assert.equal(await page.evaluate(() => inboxCleanup.getState().items.length), 0);
    await context.addCookies([{name: 'fleet_session', value: settings.admin_token, url: origin, httpOnly: true, sameSite: 'Lax'}]);
    await page.evaluate(async accountId => {
      window.inboxIdentity = new AbortController(); await inboxCleanup.update({identity: {accountId, signal: inboxIdentity.signal}});
    }, settings.admin_id);
    await page.waitForFunction(() => inboxCleanup.getState().loaded && !inboxCleanup.getState().busy);
    assert.ok((await page.evaluate(() => inboxCleanup.getState().items)).every(row => !state.items.some(prior => prior.item_id === row.item_id)));
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(settings.evidence, 'inbox-requests-' + width + '.json'), JSON.stringify({requests, errors, ownerRows: state.items.length, posts: posts.length}, null, 2));
    await page.evaluate(() => inboxCleanup()); await context.close();
  }
  const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
  const page = await context.newPage(), workflowRequests = [], workflowErrors = [];
  page.on('request', request => {if (request.url().startsWith(settings.workflow_origin + '/api/')) workflowRequests.push({method: request.method(), url: request.url()});});
  page.on('pageerror', error => workflowErrors.push(error.message));
  await page.goto(settings.workflow_origin + '/__workbench_inbox__');
  await page.evaluate(async () => {
    window.FleetConfig = {apiBaseUrl: '/api'};
    const {mountWorkbenchInbox} = await import('/__inbox_modules__/assets/views/workbench/inbox.js');
    const get = async (path, {signal} = {}) => {
      const response = await fetch('/api/workbench/' + path, {signal, cache: 'no-store'});
      if (!response.ok) throw {status: response.status}; return response.json();
    };
    window.workflowInbox = mountWorkbenchInbox(document.querySelector('#fixture'), {enabled: true, identity: {accountId: null},
      api: {getWorkbenchInboxCapabilities: options => get('inbox-capabilities', options),
        listWorkbenchInbox: ({limit, signal}) => get('inbox?limit=' + limit, {signal}),
        openWorkbenchInboxItem: (id, options) => get('inbox/' + id + '/open', options),
        markWorkbenchInboxRead: () => {throw Error('workflow navigation cannot POST');}},
      onOpen: link => location.assign(link),
    });
  });
  await page.waitForFunction(() => workflowInbox.getState().loaded && !workflowInbox.getState().busy);
  const workflowRow = await page.evaluate(() => workflowInbox.getState().items.find(row => row.notice_class === 'workflow_unknown'));
  assert.ok(workflowRow, 'real workflow observer must provide the metadata occurrence');
  await page.locator('[data-inbox-id="' + workflowRow.item_id + '"] .workbench-inbox-select').click();
  await page.getByRole('region', {name: '通知详情', exact: true}).getByRole('button', {name: '打开来源', exact: true}).click();
  await page.waitForURL(settings.workflow_origin + '/assistant?workflow=workflow-a');
  const workflowTab = page.getByRole('tab', {name: '流程', exact: true}); await workflowTab.waitFor();
  assert.equal(await workflowTab.getAttribute('aria-selected'), 'true');
  await page.locator('[data-workflow-id="workflow-a"][aria-pressed="true"]').waitFor();
  await page.waitForFunction(() => document.querySelector('.assistant-workflow-detail')?.textContent.includes('版本'));
  assert.ok(workflowRequests.some(request => request.url.endsWith('/api/platform/v1/workflows/workflow-a')));
  assert.equal(workflowRequests.filter(request => request.method !== 'GET').length, 0, 'workflow inbox-to-source navigation is GET-only');
  assert.deepEqual(workflowErrors, []);
  await page.screenshot({path: path.join(settings.evidence, 'inbox-workflow-source-1440.png'), fullPage: false});
  fs.writeFileSync(path.join(settings.evidence, 'inbox-workflow-requests.json'), JSON.stringify({requests: workflowRequests, errors: workflowErrors}, null, 2));
  await context.close();
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
