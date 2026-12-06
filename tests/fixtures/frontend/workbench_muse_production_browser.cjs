const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const origin = process.argv[2], fixture = JSON.parse(process.argv[3]);
const output = process.env.FLEET_WORKBENCH_MUSE_PRODUCTION_EVIDENCE;
fs.mkdirSync(output, {recursive: true});
const sha = value => createHash('sha256').update(value).digest('hex');
const stable = value => Array.isArray(value) ? value.map(stable) : value && typeof value === 'object'
  ? Object.fromEntries(Object.keys(value).sort().map(key => [key, stable(value[key])])) : value;
const write = (name, value) => fs.writeFileSync(path.join(output, name), JSON.stringify(value, null, 2) + '\n');

async function accountIsolation() {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless: true});
  const context = await browser.newContext({viewport: {width: fixture.width, height: 980}, reducedMotion: 'reduce'});
  const page = await context.newPage(), requests = [], responses = [], errors = [];
  page.setDefaultTimeout(15000);
  const aHistory = 'Source A original private history', bHistory = 'Source B independent private history';
  const newHistory = 'Source A reimported new history';
  const aDraft = 'A original account draft 🌲', bDraft = 'B independent account draft 🌻';
  let holdNextA = false, releaseHistory, historyHeld, historyDone;
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.origin === origin && url.pathname.startsWith('/api/')) requests.push({method: request.method(),
      path: url.pathname, query: Object.fromEntries(url.searchParams), body: request.postData() ? request.postDataJSON() : null});
  });
  page.on('response', response => {
    const url = new URL(response.url());
    if (url.origin === origin && url.pathname.startsWith('/api/workbench/muse/')) responses.push({
      path: url.pathname, status: response.status(), cacheControl: response.headers()['cache-control']});
  });
  await page.route(url => url.origin === origin && url.pathname.endsWith('/' + fixture.main.id + '/history'), async route => {
    if (!holdNextA) {await route.continue(); return;}
    holdNextA = false;
    const response = await route.fetch();
    assert.equal(response.status(), 200);
    assert.equal((await response.json()).events[0].text, aHistory);
    historyHeld();
    await new Promise(resolve => {releaseHistory = resolve;});
    try {await route.fulfill({response});} catch (_) {}
    historyDone();
  });
  const panel = ref => page.locator(".workbench-pane[data-pane-key='" + JSON.stringify(['muse', ref.id]) + "']");
  const ready = ref => page.waitForFunction(ref => {
    const node = [...document.querySelectorAll('.workbench-pane')].find(value => value.dataset.paneKey === JSON.stringify(['muse', ref.id]));
    return node?.getAttribute('aria-busy') === 'false' && !node.querySelector('textarea').disabled;
  }, ref);
  const activate = async ref => {
    await page.evaluate(value => cleanup.updateRoute({kind: 'muse', ref: value.id}), ref);
    await ready(ref);
  };
  const drafts = () => page.evaluate(() => new Promise((resolve, reject) => {
    const request = indexedDB.open('fleet-workbench-v1', 1);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => {
      const db = request.result, tx = db.transaction('drafts', 'readonly'), read = tx.objectStore('drafts').getAll();
      tx.oncomplete = () => {db.close(); resolve(read.result);};
      tx.onerror = () => {db.close(); reject(tx.error);};
    };
  }));
  try {
    await page.goto(origin + '/__workbench_muse_production__');
    await page.evaluate(async value => {
      document.body.dataset.page = 'workbench'; window.FleetConfig = {apiBaseUrl: '/api'};
      window.api = await import('/assets/api/client.js');
      const {mountWorkbench} = await import('/assets/views/workbench.js'); window.identity = new AbortController();
      window.cleanup = mountWorkbench(document.querySelector('#target'), {api, account: {id: value.owner},
        apiOrigin: location.origin + '/api', identitySignal: identity.signal, kind: 'muse', ref: value.main.id});
    }, fixture);
    await ready(fixture.main);
    assert.ok((await panel(fixture.main).textContent()).includes(aHistory));
    assert.ok(!(await panel(fixture.main).textContent()).includes(bHistory));
    await panel(fixture.main).locator('textarea').fill(aDraft);
    await page.getByRole('button', {name: '显示会话目录', exact: true}).click();
    await page.getByRole('combobox', {name: 'Muse 账号', exact: true}).selectOption(fixture.account_b);
    const bCard = page.locator('.workbench-muse-directory a').filter({hasText: 'Local main'});
    await bCard.waitFor();
    assert.ok((await bCard.getAttribute('href')).endsWith(fixture.other.id));
    await bCard.click(); await ready(fixture.other);
    assert.equal(await panel(fixture.other).locator('textarea').inputValue(), '');
    assert.ok((await panel(fixture.other).textContent()).includes(bHistory));
    assert.ok(!(await panel(fixture.other).textContent()).includes(aHistory));
    await panel(fixture.other).locator('textarea').fill(bDraft);
    await activate(fixture.main);
    assert.equal(await panel(fixture.main).locator('textarea').inputValue(), aDraft);
    await activate(fixture.other);
    assert.equal(await panel(fixture.other).locator('textarea').inputValue(), bDraft);
    const before = await drafts();
    assert.equal(before.find(row => row.ref?.id === fixture.main.id).text, aDraft);
    assert.equal(before.find(row => row.ref?.id === fixture.other.id).text, bDraft);
    await page.screenshot({path: path.join(output, 'two-accounts-same-native-id.png')});

    const held = new Promise(resolve => {historyHeld = resolve;});
    const finished = new Promise(resolve => {historyDone = resolve;});
    holdNextA = true;
    await page.evaluate(() => {cleanup.suspend(); window.staleResume = cleanup.resume();});
    await held;
    const imported = await context.request.post(origin + '/__workbench_muse_production_reimport__');
    assert.equal(imported.status(), 200); assert.deepEqual(await imported.json(), {reimported: true});
    // Invalidate the cached view while the old revision's actual response is
    // still held. The new authority check must reject that old binding.
    await page.evaluate(() => {cleanup.suspend(); window.freshResume = cleanup.resume();});
    await page.evaluate(async () => {await freshResume;});
    const stale = panel(fixture.main);
    assert.equal(await stale.locator('textarea').inputValue(), '');
    assert.equal(await stale.locator('textarea').isDisabled(), true);
    assert.ok(!(await stale.textContent()).includes(aHistory));
    releaseHistory(); await finished;
    await page.evaluate(async () => {await staleResume; await new Promise(requestAnimationFrame);});
    assert.equal(await stale.locator('textarea').inputValue(), '');
    assert.ok(!(await stale.textContent()).includes(aHistory), 'old revision response cannot restore stale history');
    assert.ok((await panel(fixture.other).textContent()).includes(bHistory));
    assert.equal(await panel(fixture.other).locator('textarea').inputValue(), bDraft);
    const probe = async suffix => {
      const response = await context.request.get(origin + suffix);
      assert.equal(response.headers()['cache-control'], 'no-store');
      assert.ok(!(await response.text()).includes(aHistory));
      return response.status();
    };
    const oldCatalog = await probe('/api/workbench/muse/catalog?account_ref=' + fixture.account_a);
    const oldOpen = await probe('/api/workbench/muse/sessions/' + fixture.main.id + '/open');
    const oldHistory = await probe('/api/workbench/muse/sessions/' + fixture.main.id + '/history');
    assert.equal(oldCatalog, 409); assert.equal(oldOpen, 409); assert.equal(oldHistory, 409);
    const accountResponse = await context.request.get(origin + '/api/workbench/muse/accounts');
    const accounts = (await accountResponse.json()).accounts;
    const newAccount = accounts.find(row => row.label === 'Local A reimported').account_ref;
    assert.notEqual(newAccount, fixture.account_a);
    assert.equal(accounts.find(row => row.label === 'Local B').account_ref, fixture.account_b);
    await page.getByRole('button', {name: '显示会话目录', exact: true}).click();
    await page.getByRole('combobox', {name: 'Muse 账号', exact: true}).selectOption(newAccount);
    await page.getByRole('button', {name: '从 Muse 刷新', exact: true}).waitFor({state: 'visible'});
    await page.waitForFunction(() => ![...document.querySelectorAll('button')].find(button => button.textContent.includes('从 Muse 刷新'))?.disabled);
    await page.getByRole('button', {name: '从 Muse 刷新', exact: true}).click();
    const newCard = page.locator('.workbench-muse-directory a').filter({hasText: 'Local main'});
    await newCard.waitFor({state: 'attached'});
    const newRef = {kind: 'muse', id: new URL(await newCard.getAttribute('href'), origin).searchParams.get('ref')};
    assert.notEqual(newRef.id, fixture.main.id); assert.notEqual(newRef.id, fixture.other.id);
    await newCard.click(); await ready(newRef);
    assert.equal(await panel(newRef).locator('textarea').inputValue(), '');
    assert.ok((await panel(newRef).textContent()).includes(newHistory));
    assert.ok(!(await panel(newRef).textContent()).includes(aHistory));
    assert.ok(!(await panel(newRef).textContent()).includes(bHistory));
    assert.ok(!(await panel(newRef).textContent()).includes(aDraft));
    assert.ok(!(await panel(newRef).textContent()).includes(bDraft));
    const after = await drafts();
    assert.equal(after.find(row => row.ref?.id === fixture.main.id).text, aDraft, 'original draft remains scoped to invalid old ref');
    assert.equal(after.find(row => row.ref?.id === fixture.other.id).text, bDraft);
    const publicState = (await page.locator('.workbench-view').textContent()) + JSON.stringify(after);
    for (const secret of ['native-main', 'native-side', 'fixture-secret', 'hatch_sess', 'fixture-private-source']) assert.ok(!publicState.includes(secret));
    assert.ok(responses.length > 0); assert.ok(responses.every(row => row.cacheControl === 'no-store'));
    assert.equal(requests.filter(row => row.method === 'POST').length, 1);
    assert.ok(requests.filter(row => row.method === 'POST').every(row => row.path.endsWith('/catalog/refresh')));
    assert.deepEqual(errors, []);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await page.screenshot({path: path.join(output, 'reimport-new-ref-isolated.png')});
    write('account-drafts-before.json', before); write('account-drafts-after.json', after);
    write('account-browser-requests.json', requests); write('account-browser-responses.json', responses);
    write('account-browser-result.json', {passed: true, width: fixture.width, drafts_isolated: true,
      old_account_ref: fixture.account_a, new_account_ref: newAccount, old_session_ref: fixture.main.id,
      other_session_ref: fixture.other.id, new_session_ref: newRef.id, old_catalog_status: oldCatalog,
      old_open_status: oldOpen, old_history_status: oldHistory, late_old_history_hidden: true,
      new_revision_draft_empty: true, old_ref_draft_preserved: true, business_posts: 0, errors});
  } catch (error) {
    write('account-browser-failure.json', {error: String(error.stack || error), requests, responses, errors});
    await page.screenshot({path: path.join(output, 'account-failure.png')}).catch(() => {}); throw error;
  } finally {await context.close(); await browser.close();}
}

(async () => {
  if (fixture.scenario === 'account-isolation') {await accountIsolation(); return;}
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless: true});
  const context = await browser.newContext({viewport: {width: fixture.width, height: 980}, reducedMotion: 'reduce'});
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  const requests = [], errors = [];
  let permitReceipt = false, holdHistory = false, heldHistory, releaseHistory, historyDone;
  let messageBody, committedReceipt, recoveredReceipt, receiptBlocked = 0;
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.origin === origin && url.pathname.startsWith('/api/')) requests.push({
      method: request.method(), path: url.pathname, query: Object.fromEntries(url.searchParams),
      body: request.postData() ? request.postDataJSON() : null,
    });
  });
  // Never replace an API DTO. Only lose/hold real production responses at the
  // browser transport boundary, after route.fetch has completed the real Hub.
  await page.route(url => url.origin === origin && url.pathname.startsWith('/api/'), async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.pathname.endsWith('/messages') && request.method() === 'POST') {
      assert.equal(messageBody, undefined, 'a remount must never replay the original business POST');
      messageBody = request.postDataJSON();
      const response = await route.fetch({headers: {...request.headers(), 'X-Fixture-Drop-Response': '1'}});
      assert.equal(response.status(), 200);
      assert.equal(response.headers()['cache-control'], 'no-store');
      committedReceipt = await response.json();
      assert.equal(committedReceipt.state, 'confirmed');
      await route.abort('connectionfailed');
      return;
    }
    if (url.pathname.endsWith('/receipt')) {
      assert.equal(request.method(), 'GET');
      if (!permitReceipt) {receiptBlocked++; await route.abort('connectionfailed'); return;}
      const response = await route.fetch();
      assert.equal(response.status(), 200);
      assert.equal(response.headers()['cache-control'], 'no-store');
      recoveredReceipt = await response.json();
      await route.fulfill({response});
      return;
    }
    if (holdHistory && url.pathname.endsWith('/history')) {
      const response = await route.fetch();
      assert.equal(response.status(), 200);
      heldHistory();
      await new Promise(resolve => {releaseHistory = resolve;});
      // Aborting the identity may already cancel Chrome's request. Either
      // delivery outcome must leave the disposed identity's DOM empty.
      try {await route.fulfill({response});} catch (_) {}
      historyDone();
      return;
    }
    await route.continue();
  });
  const mount = async () => {
    await page.evaluate(async value => {
      document.body.dataset.page = 'workbench';
      window.FleetConfig = {apiBaseUrl: '/api'};
      window.api = await import('/assets/api/client.js');
      const {mountWorkbench} = await import('/assets/views/workbench.js');
      window.identity = new AbortController();
      window.cleanup = mountWorkbench(document.querySelector('#target'), {api, account: {id: value.owner},
        apiOrigin: location.origin + '/api', identitySignal: identity.signal, kind: 'muse', ref: value.main.id});
    }, fixture);
    await page.locator('.workbench-muse-directory .workbench-session-card').first().waitFor({state: 'attached'});
    await page.waitForFunction(() => {
      const pane = document.querySelector('.workbench-pane');
      return pane?.getAttribute('aria-busy') === 'false' && !pane.querySelector('textarea').disabled;
    });
  };
  const journal = () => page.evaluate(() => new Promise((resolve, reject) => {
    const request = indexedDB.open('fleet-workbench-v1', 1);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => {
      const database = request.result, tx = database.transaction(['pending_operations', 'drafts'], 'readonly');
      const operations = tx.objectStore('pending_operations').getAll(), drafts = tx.objectStore('drafts').getAll();
      tx.oncomplete = () => {database.close(); resolve({operations: operations.result, drafts: drafts.result});};
      tx.onerror = () => {database.close(); reject(tx.error);};
    };
  }));
  try {
    await page.goto(origin + '/__workbench_muse_production__');
    await mount();
    assert.equal(requests.filter(row => row.method === 'POST').length, 0, 'discovery is read-only');
    assert.equal(await page.locator('.workbench-muse-directory .workbench-session-card').count(), 2);
    assert.equal(await page.locator('.workbench-pane').count(), 1);
    assert.equal(await page.locator('.workbench-pane').textContent().then(text => text.includes('Local Muse history')), true);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    const pane = page.locator('.workbench-pane'), input = pane.locator('textarea');
    const original = '  production browser 原消息🌲\n';
    await input.fill(original);
    await pane.getByRole('button', {name: /发送窗格/}).click();
    await pane.locator('.workbench-pending-card').filter({hasText: '回执暂时不可用'}).waitFor();
    assert.equal(messageBody.text, original);
    assert.equal(receiptBlocked, 1);
    const before = await journal();
    assert.equal(before.operations.length, 1);
    assert.equal(before.operations[0].recoveryState, 'unavailable');
    assert.equal(before.operations[0].payload.request_id, messageBody.request_id);
    assert.equal(before.operations[0].payload.text, original);
    await page.screenshot({path: path.join(output, 'response-lost-pending.png')});

    const remountAt = requests.length;
    permitReceipt = true;
    await page.reload();
    await mount();
    await pane.locator('.workbench-composer-notice').filter({hasText: '回执确认'}).waitFor();
    const after = await journal();
    assert.equal(after.operations.length, 1);
    assert.equal(after.operations[0].recoveryState, 'confirmed');
    assert.deepEqual(after.operations[0].payload, before.operations[0].payload);
    assert.equal(await input.inputValue(), original, 'lost POST response cannot clear the original draft');
    assert.equal(requests.slice(remountAt).every(row => row.method === 'GET'), true);
    assert.equal(requests.filter(row => row.path.endsWith('/messages') && row.method === 'POST').length, 1);
    const receiptRequests = requests.slice(remountAt).filter(row => row.path.endsWith('/receipt'));
    assert.equal(receiptRequests.length, 1);
    const expectedPayload = sha(JSON.stringify(stable({schema_version: 1, ref: fixture.main.id,
      protocol: 'muse_send_v1', request_id: messageBody.request_id, payload: {text: original}})));
    assert.deepEqual(receiptRequests[0].query, {protocol: 'muse_send_v1', token_digest: sha(messageBody.request_id), payload_digest: expectedPayload});
    assert.equal(recoveredReceipt.token_digest, sha(messageBody.request_id));
    assert.equal(recoveredReceipt.proof.digest, expectedPayload);
    assert.deepEqual({...recoveredReceipt, recovery_state: undefined}, {...committedReceipt, recovery_state: undefined});
    assert.equal(await pane.locator('.workbench-pending-card').count(), 0);
    await page.screenshot({path: path.join(output, 'remount-get-confirmed.png')});

    const historyHeld = new Promise(resolve => {heldHistory = resolve;});
    const historyFinished = new Promise(resolve => {historyDone = resolve;});
    holdHistory = true;
    await page.evaluate(value => {window.pendingOpen = cleanup.updateRoute({kind: 'muse', ref: value.id});}, fixture.side);
    await historyHeld;
    await page.evaluate(() => identity.abort());
    assert.equal(await page.locator('.workbench-view').textContent(), '');
    releaseHistory();
    await historyFinished;
    await page.evaluate(async () => {await pendingOpen; await new Promise(requestAnimationFrame);});
    assert.equal(await page.locator('.workbench-view').textContent(), '', 'late production history cannot repaint a revoked identity');
    assert.equal(requests.filter(row => row.method === 'POST').length, 1);
    assert.deepEqual(errors, []);
    write('journal-before-remount.json', before);
    write('journal-after-remount.json', after);
    write('browser-requests.json', requests);
    write('browser-result.json', {passed: true, width: fixture.width, business_posts: 1, message_body: messageBody,
      committed_receipt: committedReceipt, recovered_receipt: recoveredReceipt, remount_at: remountAt,
      late_identity_fence: true, errors});
  } catch (error) {
    write('browser-failure.json', {error: String(error.stack || error), requests, errors});
    await page.screenshot({path: path.join(output, 'failure.png')}).catch(() => {});
    throw error;
  } finally {await context.close(); await browser.close();}
})().catch(error => {console.error(error); process.exit(1);});
