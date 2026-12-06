// Read-only schema-2 DAG rendered by the original Flask/SQLite operator surface.
const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const [origin, workflowId, scope] = process.argv.slice(2);

(async () => {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
    const page = await context.newPage(); page.setDefaultTimeout(12000);
    const errors = [], writes = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      if (request.method() !== 'GET' && /\/api\/platform\/v1\/workflows(?:[/?]|$)/.test(request.url())) {
        writes.push(request.method() + ' ' + request.url());
      }
    });
    await page.addInitScript(({workflowId: selected, scope: identityScope}) => {
      sessionStorage.setItem('fleet.workflow.' + identityScope, JSON.stringify({
        selected,
        eventCursor: 0,
        pending: {type: 'control', workflow: selected, action: 'cancel',
          payload: {expected_revision: 1, client_token: 'fixed-unresolved-fixture-token'}}
      }));
    }, {workflowId, scope});
    await page.goto(origin + '/assistant', {waitUntil: 'domcontentloaded'});
    await page.getByText('就绪', {exact: true}).waitFor();
    await page.getByRole('tab', {name: '流程', exact: true}).click();
    const panel = page.getByRole('region', {name: '工作流', exact: true});
    await panel.locator('[data-workflow-id="' + workflowId + '"][aria-pressed="true"]').waitFor();
    await panel.locator('.assistant-workflow-state').getByText('图执行未开放', {exact: true}).waitFor();
    await panel.getByText('当前仅查看图与已记录事实；图执行和操作尚未开放。', {exact: true}).waitFor();
    await panel.locator('[data-step="n00"]').getByText('前置步骤：无', {exact: true}).waitFor();
    await panel.locator('[data-step="n31"]').getByText('前置步骤：n30', {exact: true}).waitFor();
    assert.equal(await panel.locator('[data-step]').count(), 32);
    assert.equal(await panel.getByRole('button', {name: '重试上次操作', exact: true}).count(), 0,
      'a persisted operation receipt for a DAG must not be replayable');
    for (const name of ['暂停流程', '继续流程', '取消流程', '核对执行', '重试步骤',
      '使此步及后继失效', '接受交付', '退回返工']) {
      assert.equal(await panel.getByRole('button', {name, exact: true}).count(), 0, name + ' is unsupported');
    }
    assert.equal(await panel.getByText('交付摘要：尚不可用', {exact: true}).count(), 1);
    assert.equal(await panel.getByText(/null/, {exact: true}).count(), 0);
    assert.equal(await panel.locator('.assistant-workflow-budget p').filter({hasText: '尚无预算记录'}).count(), 31);
    await panel.getByText('n00 · tokens 用量待结算；已预留 10 · 费用未知', {exact: true}).waitFor();
    await panel.getByText('根预算 · 上限 tokens 1000 / requests 100 · 待核对 tokens 12 / requests 3', {exact: true}).waitFor();

    await page.getByRole('button', {name: '刷新流程', exact: true}).click();
    await panel.locator('.assistant-workflow-step').nth(31).waitFor();
    assert.equal(await page.evaluate(({identityScope}) => JSON.parse(sessionStorage.getItem('fleet.workflow.' + identityScope)).pending.payload.client_token,
      {identityScope: scope}), 'fixed-unresolved-fixture-token');
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.getByText('就绪', {exact: true}).waitFor();
    await page.getByRole('tab', {name: '流程', exact: true}).click();
    await panel.locator('[data-workflow-id="' + workflowId + '"][aria-pressed="true"]').waitFor();
    await panel.locator('.assistant-workflow-state').getByText('图执行未开放', {exact: true}).waitFor();
    assert.equal(await page.evaluate(({identityScope}) => JSON.parse(sessionStorage.getItem('fleet.workflow.' + identityScope)).pending.payload.client_token,
      {identityScope: scope}), 'fixed-unresolved-fixture-token');
    await page.setViewportSize({width: 390, height: 844});
    await page.getByRole('button', {name: '工作面板', exact: true}).click();
    await page.getByRole('tab', {name: '流程', exact: true}).waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false,
      '32-step DAG must not create horizontal overflow on mobile');
    assert.deepEqual(writes, [], 'read, refresh and reload must not issue workflow mutations');
    assert.deepEqual(errors, []);
    const screenshotRoot = process.env.FLEET_SCREENSHOTS;
    if (screenshotRoot) {
      fs.mkdirSync(screenshotRoot, {recursive: true});
      await page.screenshot({path: path.join(screenshotRoot, 'workflow-dag-mobile.png'), fullPage: true});
    }
    await context.close();

    // A selected DAG cannot hide recovery for an unrelated linear creation.
    // Keep production GET/routes/parser behavior and drop only the create reply.
    const recoveryContext = await browser.newContext({viewport: {width: 1440, height: 1000}});
    const recoveryPage = await recoveryContext.newPage(); recoveryPage.setDefaultTimeout(12000);
    const creates = [];
    await recoveryPage.route('**/api/platform/v1/workflows*', async route => {
      const request = route.request(), url = new URL(request.url());
      if (url.pathname !== '/api/platform/v1/workflows') return route.continue();
      if (request.method() === 'POST') {
        creates.push(request.postDataJSON());
        return route.abort('failed');
      }
      if (request.method() === 'GET') {
        const response = await route.fetch();
        const payload = await response.json();
        payload.workflows = payload.workflows.filter(item => item.workflow_id === workflowId);
        payload.next_cursor = null;
        return route.fulfill({response, json: payload});
      }
      return route.continue();
    });
    async function openRecoveryPanel() {
      await recoveryPage.getByText('就绪', {exact: true}).waitFor();
      await recoveryPage.getByRole('tab', {name: '流程', exact: true}).click();
      const region = recoveryPage.getByRole('region', {name: '工作流', exact: true});
      await region.locator('.assistant-workflow-state').getByText('图执行未开放', {exact: true}).waitFor();
      return region;
    }
    await recoveryPage.goto(origin + '/assistant', {waitUntil: 'domcontentloaded'});
    let recoveryPanel = await openRecoveryPanel();
    await recoveryPanel.getByRole('button', {name: '创建流程', exact: true}).click();
    await recoveryPanel.getByText('结果待确认，请重试上次操作。', {exact: true}).waitFor();
    await recoveryPanel.getByRole('button', {name: '重试上次操作', exact: true}).waitFor();
    assert.equal(await recoveryPanel.getByRole('button', {name: '重试上次操作', exact: true}).count(), 1,
      'linear create recovery remains available while the only selected workflow is a DAG');
    const originalCreate = await recoveryPage.evaluate(identityScope =>
      JSON.parse(sessionStorage.getItem('fleet.workflow.' + identityScope)).pending, scope);
    assert.equal(originalCreate.type, 'create');
    assert.equal(creates.length, 1);
    await recoveryPage.reload({waitUntil: 'domcontentloaded'});
    recoveryPanel = await openRecoveryPanel();
    await recoveryPanel.getByRole('button', {name: '重试上次操作', exact: true}).waitFor();
    assert.equal(creates.length, 1, 'reload must not replay a pending creation');
    assert.deepEqual(await recoveryPage.evaluate(identityScope =>
      JSON.parse(sessionStorage.getItem('fleet.workflow.' + identityScope)).pending, scope), originalCreate);
    await recoveryPanel.getByRole('button', {name: '重试上次操作', exact: true}).click();
    await recoveryPanel.getByText('结果待确认，请重试上次操作。', {exact: true}).waitFor();
    await recoveryPanel.getByRole('button', {name: '重试上次操作', exact: true}).waitFor({state: 'visible'});
    assert.equal(creates.length, 2);
    assert.deepEqual(creates[1], creates[0], 'explicit retry keeps the original immutable create request/token');
    await recoveryContext.close();
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
