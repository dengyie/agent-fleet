const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const origin = process.argv[2], fixture = JSON.parse(process.env.FLEET_WORKBENCH_INBOX_INTEGRATION_FIXTURE);
const inboxPattern = /^\/api\/workbench\/inbox(?:-capabilities|\/|$)/;
const route = id => '/workbench?inbox=' + id;
const navigate = (page, destination) => page.evaluate(destination => window.dispatchEvent(
  new CustomEvent('fleet:navigate', {detail: {path: destination}})), destination);
const inbox = page => page.getByRole('region', {name: '工作台收件箱', exact: true});
const detail = page => inbox(page).getByRole('region', {name: '通知详情', exact: true});
const tick = page => page.waitForTimeout(90);
const writes = requests => requests.filter(request => !['GET', 'HEAD'].includes(request.method));
const opens = requests => requests.filter(request => inboxPattern.test(request.path) && request.path.endsWith('/open'));
const evidence = [];
fs.mkdirSync(fixture.evidence, {recursive: true});

async function login(context, base, token) {
  await context.addCookies([{name: 'fleet_session', value: token, url: base, httpOnly: true, sameSite: 'Lax'}]);
}
function observe(page, base) {
  const requests = [], errors = [], pages = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.origin === base && url.pathname.startsWith('/api/')) requests.push({method: request.method(), path: url.pathname,
      query: Object.fromEntries(url.searchParams), body: request.postData()});
  });
  page.on('pageerror', error => errors.push(error.message));
  page.on('response', async response => {
    const url = new URL(response.url());
    if (url.origin === base && url.pathname === '/api/workbench/inbox') {
      try { pages.push(await response.json()); } catch (error) { /* cancelled read */ }
    }
  });
  return {requests, errors, pages};
}
async function ready(page) {
  await inbox(page).waitFor();
  await page.waitForFunction(() => document.querySelector('.workbench-inbox')?.getAttribute('aria-busy') === 'false'
    && document.querySelectorAll('.workbench-inbox-card').length === 16);
  assert.equal(await page.locator('h1:visible').count(), 1, 'the real shell owns one visible main heading');
  await page.getByRole('heading', {level: 1, name: 'Agent 工作台', exact: true}).waitFor();
}
async function outside(page, id) {
  await ready(page);
  await detail(page).getByRole('heading', {level: 3, name: '通知摘要尚未载入', exact: true}).waitFor();
  assert.equal(await inbox(page).locator('[data-inbox-id="' + id + '"]').count(), 0, 'the link is outside the bounded page');
  assert.equal(await detail(page).getByRole('button', {name: '标为已读', exact: true}).count(), 0);
  assert.equal(await detail(page).getByRole('button', {name: '打开来源', exact: true}).isEnabled(), true);
}
async function overflow(page) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true,
    'the real shell and inbox must fit the viewport horizontally');
}
async function screenshot(page, filename) {
  await detail(page).scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(fixture.evidence, filename), fullPage: false});
}

async function gateOff(browser, width, target) {
  const context = await browser.newContext({viewport: {width, height: 1000}});
  await login(context, fixture.off_origin, fixture.off_token);
  const page = await context.newPage(), log = observe(page, fixture.off_origin);
  try {
    await page.goto(fixture.off_origin + route(target.outside_id));
    await inbox(page).locator('empty-state[title="收件箱尚未启用"]').waitFor();
    assert.equal(await page.locator('h1:visible').count(), 1);
    await navigate(page, '/assistant'); await page.getByLabel('给助手的任务', {exact: true}).waitFor();
    await navigate(page, route(target.item_id));
    await inbox(page).locator('empty-state[title="收件箱尚未启用"]').waitFor();
    await tick(page); await overflow(page);
    assert.deepEqual(log.requests.filter(request => inboxPattern.test(request.path)), [],
      'independent inbox gate off sends zero capabilities/list/read/open requests, including cached routes');
    assert.deepEqual(writes(log.requests), []); assert.deepEqual(log.errors, []);
    return log;
  } finally { await context.close(); }
}

(async () => {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless: true});
  try {
    for (const width of [1440, 390]) {
      const target = fixture.targets[String(width)], off = await gateOff(browser, width, target);
      const context = await browser.newContext({viewport: {width, height: 1000}});
      await login(context, origin, fixture.user_token);
      const page = await context.newPage(), log = observe(page, origin);
      page.setDefaultTimeout(12000);
      try {
        await page.goto(origin + route(target.outside_id)); await outside(page, target.outside_id);
        await page.evaluate(() => { window.__inboxIntegrationRoot = document.querySelector('.workbench-view'); });
        assert.equal(opens(log.requests).length, 0, 'direct canonical page-external link does not automatically open');
        assert.deepEqual(writes(log.requests), [], 'direct canonical link does not mark anything read');
        assert.ok(log.pages.length > 0);
        assert.ok(log.pages.every(result => result.items.length <= 16 && result.items.every(item =>
          fixture.owner_item_ids.includes(item.item_id) && item.source_kind === 'platform'
          && item.notice_class === 'platform_failed' && item.summary === '平台执行失败' && !item.resolved)),
        'an ordinary account sees only actual occurrences owned by that account');
        const metadata = JSON.stringify(log.pages);
        for (const privateValue of ['Private ', 'shell_inbox_conversation_', 'run_owner_', 'run_foreign_', 'private_token_'])
          assert.equal(metadata.includes(privateValue), false, 'inbox metadata does not expose source bodies/IDs/titles');
        await overflow(page); await screenshot(page, 'shell-inbox-outside-' + width + '.png');

        await navigate(page, route(target.item_id)); await ready(page);
        await inbox(page).locator('[data-inbox-id="' + target.item_id + '"] [aria-pressed="true"]').waitFor();
        await detail(page).getByRole('heading', {level: 3, name: '平台执行失败', exact: true}).waitFor();
        assert.equal(await page.evaluate(() => window.__inboxIntegrationRoot === document.querySelector('.workbench-view')), true,
          'changing canonical inbox intent updates the existing cached Workbench');
        assert.equal(opens(log.requests).length, 0); assert.deepEqual(writes(log.requests), []);
        await detail(page).getByRole('button', {name: '标为已读', exact: true}).click();
        await inbox(page).getByText('已标为已读；来源是否解决由原服务核实。', {exact: true}).waitFor();
        const card = inbox(page).locator('[data-inbox-id="' + target.item_id + '"]');
        await card.getByText('已读', {exact: true}).waitFor();
        await card.getByText('来源未解决', {exact: true}).waitFor();
        assert.equal(await detail(page).getByRole('button', {name: '标为已读', exact: true}).count(), 0);
        assert.equal(writes(log.requests).length, 1); assert.ok(writes(log.requests)[0].path.endsWith('/read'));
        assert.deepEqual(Object.keys(JSON.parse(writes(log.requests)[0].body)), ['request_id']);
        await overflow(page); await screenshot(page, 'shell-inbox-read-' + width + '.png');

        await navigate(page, route(target.outside_id)); await outside(page, target.outside_id);
        await navigate(page, route(target.item_id)); await ready(page);
        await inbox(page).locator('[data-inbox-id="' + target.item_id + '"] [aria-pressed="true"]').waitFor();
        assert.equal(opens(log.requests).length, 0); assert.equal(writes(log.requests).length, 1);
        await detail(page).getByRole('button', {name: '打开来源', exact: true}).click();
        await page.waitForURL(origin + target.source_link);
        await page.locator('.assistant-heading h1').filter({hasText: target.source_title}).waitFor();
        await page.locator('.assistant-messages').getByText(target.source_body, {exact: true}).waitFor();
        assert.ok(log.requests.some(request => request.path === '/api/platform/v1/conversations/' + target.source_link.split('/').at(-1)),
          'explicit open navigates to the actual source conversation reader');
        assert.equal(opens(log.requests).length, 1); await overflow(page);
        await page.screenshot({path: path.join(fixture.evidence, 'shell-inbox-source-' + width + '.png'), fullPage: false});

        const capBefore = log.requests.filter(request => request.path === '/api/workbench/capabilities').length;
        await navigate(page, route(target.outside_id)); await outside(page, target.outside_id);
        assert.equal(await page.evaluate(() => window.__inboxIntegrationRoot === document.querySelector('.workbench-view')), true,
          'returning from the actual source resumes the same Workbench instance');
        assert.ok(log.requests.filter(request => request.path === '/api/workbench/capabilities').length > capBefore,
          'cached restoration freshly checks the independent capability gate');
        const refreshBefore = log.requests.filter(request => request.path === '/api/workbench/inbox').length;
        await page.evaluate(() => { window.dispatchEvent(new Event('offline')); window.dispatchEvent(new Event('online')); });
        await page.waitForFunction(() => document.querySelector('.workbench-inbox')?.getAttribute('aria-busy') === 'false'
          && !document.querySelector('.workbench-directory select')?.disabled);
        await outside(page, target.outside_id);
        assert.ok(log.requests.filter(request => request.path === '/api/workbench/inbox').length > refreshBefore,
          'online restoration re-reads metadata while retaining the explicit page-external selection');
        await page.reload(); await outside(page, target.outside_id); await tick(page);
        assert.equal(opens(log.requests).length, 1, 'cached routes, connectivity restoration and reload never reopen a source');
        const posts = writes(log.requests);
        assert.equal(posts.length, 1, 'the explicit read marker is the only POST across the complete shell lifecycle');
        assert.equal(posts[0].path, '/api/workbench/inbox/' + target.item_id + '/read');
        assert.deepEqual(log.errors, []); await overflow(page);
        await screenshot(page, 'shell-inbox-restored-' + width + '.png');
        const result = {width, gateOff: off, gateOn: log}; evidence.push(result);
        fs.writeFileSync(path.join(fixture.evidence, 'shell-inbox-requests-' + width + '.json'), JSON.stringify(result, null, 2));
      } catch (error) {
        await page.screenshot({path: path.join(fixture.evidence, 'shell-inbox-FAILED-' + width + '.png'), fullPage: false}).catch(() => {});
        throw error;
      } finally { await context.close(); }
    }
    console.log(JSON.stringify({ok: true, viewports: evidence.map(result => result.width), evidence: fixture.evidence,
      boundary: 'Real shell, account cookies, Flask and SQLite failed Runs; one explicit read POST per viewport; no source business writes'}));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
