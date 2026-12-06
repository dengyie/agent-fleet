const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const [origin, scenario] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1280, height: 900}});
    const defaultsResponse = await context.request.get(origin + '/api/platform/v1/defaults');
    assert.equal(defaultsResponse.status(), 200);
    const defaults = await defaultsResponse.json();
    const scope = defaults.workflows?.scope;
    const pending = {type: 'control', workflow: 'workflow-001', action: 'pause', payload: {expected_revision: 1, client_token: 'do-not-replay'}};
    await context.addInitScript(({scope, pending}) => {
      if (scope && !sessionStorage.getItem('fleet.workflow.' + scope)) sessionStorage.setItem('fleet.workflow.' + scope,
        JSON.stringify({selected: 'workflow-001', eventCursor: 99, pending}));
    }, {scope, pending});
    const page = await context.newPage(); page.setDefaultTimeout(10000);
    const errors = [], reads = [], posts = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      if (/\/workflows(?:[/?]|$)|\/workflow-templates/.test(request.url())) {
        (request.method() === 'GET' ? reads : posts).push(request.url());
      }
    });
    let releaseDefaults, fetchedDefaults;
    const defaultsHeld = new Promise(resolve => { fetchedDefaults = resolve; });
    const defaultsRelease = new Promise(resolve => { releaseDefaults = resolve; });
    await page.route('**/api/platform/v1/defaults', async route => {
      const response = await route.fetch(); fetchedDefaults(); await defaultsRelease; await route.fulfill({response});
    }, {times: 1});
    const query = scenario === 'invalid' ? '?workflow=workflow-000%2Fprivate' : '?workflow=workflow-000';
    await page.goto(origin + '/assistant' + query, {waitUntil: 'domcontentloaded'});
    await defaultsHeld;
    assert.deepEqual(reads, [], 'workflow authority must wait for fresh defaults');
    releaseDefaults();
    await page.getByText('就绪', {exact: true}).waitFor();
    if (scenario === 'off') {
      assert.equal(await page.getByRole('tab', {name: '流程', exact: true}).count(), 0);
      assert.deepEqual(reads, []);
    } else if (scenario === 'basic') {
      // Exercise the exact mounting boundary with a shell-verified basic role.
      await page.evaluate(async () => {
        const {mountAssistant} = await import('/assets/views/assistant.js');
        const {createAssistantService} = await import('/assets/views/assistant/service.js');
        const service = createAssistantService(); window.basicWorkflowReads = 0;
        for (const method of ['getWorkflow', 'listWorkflows', 'getWorkflowTemplates']) {
          const original = service[method]; service[method] = (...args) => { window.basicWorkflowReads++; return original(...args); };
        }
        const host = document.createElement('main'); host.className = 'workflow-basic-host'; document.body.appendChild(host);
        window.basicTeardown = mountAssistant(host, {account: {id: 'basic', role: 'user'}, service});
      });
      const basic = page.locator('.workflow-basic-host');
      await basic.getByText('就绪', {exact: true}).waitFor();
      assert.equal(await basic.getByRole('tab', {name: '流程', exact: true}).count(), 0);
      assert.equal(await page.evaluate(() => window.basicWorkflowReads), 0);
    } else {
      const tab = page.getByRole('tab', {name: '流程', exact: true}); await tab.waitFor();
      if (scenario === 'invalid') {
        assert.equal(await tab.getAttribute('aria-selected'), 'false');
        assert.equal(reads.some(url => url.includes('workflow-000')), false);
      } else {
        assert.equal(await tab.getAttribute('aria-selected'), 'true', 'deep link reveals the existing workflow inspector');
        const panel = page.getByRole('region', {name: '工作流', exact: true});
        await panel.locator('[data-workflow-id="workflow-000"][aria-pressed="true"]').waitFor();
        await panel.getByText('版本 1', {exact: true}).waitFor();
        assert.ok(reads.some(url => /\/workflows\/workflow-000$/.test(url)));
        assert.equal(reads.some(url => /\/workflows\/workflow-001$/.test(url)), false, 'explicit id wins over cached selection');
        assert.equal(await panel.getByRole('button', {name: '重试上次操作', exact: true}).count(), 0, 'linked navigation cannot replay retained mutation');
        assert.deepEqual(await page.evaluate(scope => JSON.parse(sessionStorage.getItem('fleet.workflow.' + scope)).pending, scope), pending);
        if (scenario === 'cached') {
          let releaseCached, fetchedCached;
          const cachedHeld = new Promise(resolve => { fetchedCached = resolve; });
          const cachedRelease = new Promise(resolve => { releaseCached = resolve; });
          await page.route('**/api/platform/v1/defaults', async route => {
            const response = await route.fetch(); fetchedCached(); await cachedRelease; await route.fulfill({response});
          }, {times: 1});
          await page.evaluate(() => window.dispatchEvent(new CustomEvent('fleet:navigate', {detail: {path: '/assistant?workflow=workflow-001'}})));
          await Promise.race([cachedHeld, new Promise((_, reject) => setTimeout(() => reject(new Error('cached route did not revalidate defaults')), 3000))]);
          assert.equal(reads.some(url => /\/workflows\/workflow-001$/.test(url)), false);
          releaseCached();
          await panel.locator('[data-workflow-id="workflow-001"][aria-pressed="true"]').waitFor();
          assert.ok(reads.some(url => /\/workflows\/workflow-001$/.test(url)));
          assert.equal(await panel.getByRole('button', {name: '重试上次操作', exact: true}).count(), 0);
        } else if (scenario === 'forbidden' || scenario === 'missing') {
          const status = scenario === 'forbidden' ? 403 : 404;
          await page.route('**/api/platform/v1/workflows/workflow-000', route => route.fulfill({status, json: {ok: false, error: 'workflow_not_found'}}));
          await panel.getByRole('button', {name: '刷新流程', exact: true}).click();
          await panel.getByText('选择一个工作流查看步骤和证据', {exact: true}).waitFor();
          assert.equal(await panel.getByText('版本 1', {exact: true}).count(), 0);
          await panel.getByRole('button', {name: '刷新流程', exact: true}).click();
          await page.waitForTimeout(150);
          assert.equal(reads.some(url => /\/workflows\/workflow-001$/.test(url)), false, 'denied link cannot fall back to an unrelated workflow');
        } else {
          await page.goto(origin + '/assistant', {waitUntil: 'domcontentloaded'});
          await page.getByText('就绪', {exact: true}).waitFor();
          await page.getByRole('tab', {name: '流程', exact: true}).click();
          await page.getByRole('button', {name: '重试上次操作', exact: true}).waitFor();
        }
      }
    }
    assert.deepEqual(posts, [], 'navigation, refresh and restored pending state are read-only');
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
