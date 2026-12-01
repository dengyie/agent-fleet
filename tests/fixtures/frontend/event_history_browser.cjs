const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const [origin, conversation, state] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless: true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    const finalPage = (requiredHistoryReads = 1) => {
      let historyReads = 0;
      return page.waitForResponse(response => {
        const url = new URL(response.url());
        if (!url.pathname.endsWith('/events') || response.status() !== 200) return false;
        if (url.searchParams.get('after') === '0') historyReads += 1;
        return historyReads >= requiredHistoryReads && url.searchParams.get('after') === '106';
      });
    };
    // A live empty poll can precede the final full history rebuild. Its
    // terminal page only counts after the second after=0 history request.
    const loaded = finalPage(state === 'running' ? 2 : 1);
    await page.goto(origin + '/conversation/' + conversation, {waitUntil: 'domcontentloaded'});
    await page.locator('[data-command-id="pagination-104"]').waitFor({state: 'attached'});
    if (state === 'running') {
      assert.equal((await page.request.post(origin + '/_fixture/finish')).status(), 200);
    }
    // The live poll can render run_finished before the full history refresh
    // clears and rebuilds the list. Wait for its final empty page as well.
    await loaded;
    await page.waitForFunction(() => document.querySelector('.assistant-run-status')?.textContent === '已完成');
    await page.waitForFunction(() => document.querySelector('.assistant-events')?.textContent.includes('运行结束'));
    assert.equal(await page.locator('.assistant-events tool-call-badge').count(), 105);
    const reloaded = finalPage();
    await page.reload({waitUntil: 'domcontentloaded'});
    await reloaded;
    await page.locator('[data-command-id="pagination-104"]').waitFor({state: 'attached'});
    assert.equal(await page.locator('.assistant-events tool-call-badge').count(), 105);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
