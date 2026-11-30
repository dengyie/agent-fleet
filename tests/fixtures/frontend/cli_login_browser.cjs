const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const fs = require('node:fs');
const [origin, grant] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless:true});
  try {
    const context = await browser.newContext({viewport:{width:390,height:844}});
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(origin + '/api/accounts/cli/authorize?grant=' + encodeURIComponent(grant));
    await page.getByText('请先在 Fleet 网页登录，再返回此页。').waitFor();
    const [login] = await Promise.all([context.waitForEvent('page'),page.getByRole('link',{name:'打开 Fleet 网页登录'}).click()]);
    await login.waitForLoadState();
    // Use real account API in the disposable browser; the existing login page
    // has its own acceptance tests. This page must never collect a password.
    const response = await context.request.post(origin + '/api/accounts/login', {
      headers:{Origin:origin}, data:{email:'cli@example.test',password:'fixture-password-123!'}});
    assert.equal(response.status(),200);
    await page.bringToFront();
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await page.getByText('当前 Fleet 账号：cli@example.test').waitFor();
    assert.equal(await page.getByRole('link',{name:'打开 Fleet 网页登录'}).count(),0);
    assert.equal(await page.getByRole('button',{name:/cli@example.test/}).count(),1);
    if (process.env.FLEET_SCREENSHOTS) {
      fs.mkdirSync(process.env.FLEET_SCREENSHOTS,{recursive:true});
      await page.screenshot({path:process.env.FLEET_SCREENSHOTS+'/cli-accounts-mobile.png',fullPage:true});
    }
    await page.getByRole('button',{name:/cli@example.test/}).click();
    if (process.env.FLEET_SCREENSHOTS) {
      fs.mkdirSync(process.env.FLEET_SCREENSHOTS,{recursive:true});
      await page.screenshot({path:process.env.FLEET_SCREENSHOTS+'/cli-login-mobile.png',fullPage:true});
    }
    await page.getByText('已授权 cli@example.test，请返回终端。此页面可以关闭。').waitFor();
    assert.equal(await page.locator('input').count(),0);
    assert.equal(errors.length,0,errors.join('\n'));
    await page.setViewportSize({width:1280,height:900});
    if (process.env.FLEET_SCREENSHOTS) await page.screenshot({path:process.env.FLEET_SCREENSHOTS+'/cli-login-desktop.png',fullPage:true});
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exit(1)});
