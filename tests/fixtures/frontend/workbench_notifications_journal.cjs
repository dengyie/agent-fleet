const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const [origin] = process.argv.slice(2);
async function boot(page) {
  await page.goto(origin + '/__notification_journal__');
  await page.evaluate(async () => {
    const notification = await import('/frontend/assets/views/workbench/notification-journal.js');
    const workbench = await import('/frontend/assets/views/workbench/journal.js');
    const scopes = await import('/frontend/assets/views/workbench/scope.js');
    window.W = {...notification, ...workbench, ...scopes};
    window.owner = 'owner@example.test';
    window.intent = {kind: 'bind', deviceId: 'nd_' + '1'.repeat(32), clientToken: 'original', expectedRevision: null, requestDigest: 'a'.repeat(64), createdAt: 2000};
    window.make = (accountId = owner, options = {}) => W.createWorkbenchNotificationJournal({apiOrigin: location.origin + '/api', accountId, ...options});
    window.dump = () => new Promise((resolve, reject) => {
      const request = indexedDB.open('fleet-workbench-v1', 1);
      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        const db = request.result, tx = db.transaction('pending_operations'), read = tx.objectStore('pending_operations').getAll();
        read.onsuccess = () => {db.close(); resolve(read.result);}; read.onerror = () => reject(read.error);
      };
    });
  });
}
(async () => {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless: true});
  const context = await browser.newContext(), posts = [], errors = [], receiptGets = [];
  context.on('request', request => {if (request.method() === 'POST') posts.push(request.url());
    if (new URL(request.url()).pathname === '/__notification_receipt__') receiptGets.push(request.url());});
  try {
    const page = await context.newPage(); page.on('pageerror', error => errors.push(error.message)); await boot(page);
    const seed = await page.evaluate(async () => {
      window.j = make(); const first = await j.reserve(intent), twice = await j.reserve(intent);
      const competing = await j.reserve({...intent, clientToken: 'different'});
      const other = make('other@example.test'), unrelated = await other.reserve({...intent, clientToken: 'other'}); other.dispose();
      return {first, twice, competing, unrelated, data: await dump()};
    });
    assert.equal(seed.first.dispatch, true); assert.equal(seed.first.durable, true);
    assert.equal(seed.twice.dispatch, false); assert.equal(seed.competing.dispatch, false); assert.equal(seed.unrelated.dispatch, true);
    const serialized = JSON.stringify(seed.data);
    for (const secret of ['endpoint', 'auth', 'p256dh', 'subscription', 'PRIVATE']) assert.equal(serialized.includes(secret), false);
    await boot(page);
    const recovered = await page.evaluate(async () => {
      window.j = make(); const before = await j.readPending();
      const api = {async lookupWorkbenchNotificationOperation(token, options) {
        if (token !== 'original' || options.intent.requestDigest !== 'a'.repeat(64)) throw Error('wrong operation');
        const response = await fetch('/__notification_receipt__?client_token=' + encodeURIComponent(token), {method: 'GET', signal: options.signal});
        return response.json();
      }};
      const recovery = W.createWorkbenchNotificationRecovery({api, journal: j, accountId: owner});
      await recovery.recover(); const after = await j.readPending();
      await j.recordLookup('original', 'not_found'); const monotonic = await j.readPending(); recovery.dispose();
      return {before, after, monotonic};
    });
    assert.equal(recovered.before.operation.clientToken, 'original'); assert.equal(recovered.after.operation.state, 'confirmed');
    assert.equal(recovered.monotonic.operation.state, 'confirmed');
    const tab = await context.newPage(); await boot(tab);
    await page.evaluate(async () => {window.j = make('cas@example.test');});
    await tab.evaluate(async () => {window.j = make('cas@example.test');});
    const winners = await Promise.all([page.evaluate(() => j.reserve({...intent, clientToken: 'cas-a'})),
      tab.evaluate(() => j.reserve({...intent, clientToken: 'cas-b'}))]);
    assert.equal(winners.filter(result => result.dispatch === true).length, 1, 'real IndexedDB serializes two competing intents');
    await tab.evaluate(async () => {j.dispose(); window.j = make(); window.privateData = await j.readPending(); window.revoked = false;
      j.subscribe(() => {window.revoked = true; window.privateData = null;});});
    assert.equal(await page.evaluate(() => W.clearWorkbenchJournalAccount({apiOrigin: location.origin + '/api', accountId: owner})), true);
    await tab.waitForFunction(() => window.revoked === true);
    const afterPurge = await tab.evaluate(async () => ({late: await j.reserve({...intent, clientToken: 'late'}), privateData, data: await dump()}));
    assert.equal(afterPurge.late.dispatch, false); assert.equal(afterPurge.privateData, null);
    assert.equal(afterPurge.data.some(row => row.accountScope === JSON.stringify([origin + '/api', 'owner@example.test'])), false);
    assert.equal(afterPurge.data.some(row => row.accountScope === JSON.stringify([origin + '/api', 'other@example.test'])), true);
    await boot(page);
    const fresh = await page.evaluate(async () => {window.j = make(); return j.readPending();});
    assert.equal(fresh.operation, null, 'fresh account lifetime cannot resurrect an original intent after purge');
    const unavailable = await page.evaluate(async () => {
      const j = make('failed@example.test', {indexedDB: {open() {throw Error('fixture unavailable');}}});
      const answer = await j.reserve(intent); j.dispose(); return answer;
    });
    assert.equal(unavailable.dispatch, false); assert.equal(unavailable.durable, false);
    const suspended = await page.evaluate(async () => {
      let release;
      const held = {open(...args) {
        const request = indexedDB.open(...args), proxy = {};
        request.onupgradeneeded = () => {proxy.result = request.result; proxy.transaction = request.transaction; proxy.onupgradeneeded?.();};
        request.onerror = () => proxy.onerror?.(); request.onblocked = () => proxy.onblocked?.();
        request.onsuccess = () => {proxy.result = request.result; release = () => proxy.onsuccess?.();}; return proxy;
      }};
      const j = make('suspended@example.test', {indexedDB: held}), pending = j.reserve(intent);
      while (!release) await new Promise(resolve => setTimeout(resolve, 0));
      j.suspend(); j.resume(); release();
      const before = await pending, after = await j.readPending(); j.dispose(); return {before, after};
    });
    assert.equal(suspended.before.dispatch, false); assert.equal(suspended.after.operation, null,
      'suspend/resume cannot revive a dispatch awaiting an old IndexedDB connection');
    const revokedDuringReservation = await page.evaluate(async () => {
      const identity = new AbortController(), j = make('identity@example.test', {identitySignal: identity.signal});
      const pending = j.reserve(intent); identity.abort(); const answer = await pending;
      await j.clearAccount(); const rows = await dump(); j.dispose(); return {answer, rows};
    });
    assert.equal(revokedDuringReservation.answer.dispatch, false);
    assert.equal(revokedDuringReservation.rows.some(row => row.accountScope === JSON.stringify([origin + '/api', 'identity@example.test'])), false);
    const corrupt = await page.evaluate(async () => {
      const j = make('corrupt@example.test'); await j.reserve(intent); j.dispose();
      await new Promise((resolve, reject) => {const request = indexedDB.open('fleet-workbench-v1', 1); request.onsuccess = () => {
        const db = request.result, tx = db.transaction('pending_operations', 'readwrite'), store = tx.objectStore('pending_operations');
        const sourceScope = JSON.stringify([JSON.stringify([location.origin + '/api', 'corrupt@example.test']), 'notification_intent_v1']);
        const read = store.get(sourceScope); read.onsuccess = () => store.put({...read.result, operation: {...read.result.operation, endpoint: 'PRIVATE'}});
        tx.oncomplete = () => {db.close(); resolve();}; tx.onerror = () => reject(tx.error);
      };});
      const replacement = make('corrupt@example.test'), answer = await replacement.readPending(); replacement.dispose(); return answer;
    });
    assert.equal(corrupt.ok, false); assert.equal(corrupt.reason, 'journal_invalid'); assert.equal(corrupt.dispatch, false);
    const corruptedConfirmation = await page.evaluate(async () => {
      const contracts = await import('/frontend/assets/api/workbench-notification-contracts.js');
      const preferences = {enabled: true, preview: false, notice_classes: ['platform_failed'], muted_sources: [],
        quiet_enabled: false, quiet_start_minute: 1320, quiet_end_minute: 480, timezone: 'UTC'};
      const frozen = {kind: 'preferences', deviceId: null, clientToken: 'preference-original', expectedRevision: '0',
        requestDigest: await contracts.notificationRequestDigest('preferences', {client_token: 'preference-original', expected_revision: '0', preferences}), createdAt: 3000};
      const j = make('confirmation@example.test'); await j.reserve(frozen);
      await j.recordLookup(frozen.clientToken, 'confirmed', {preferences: {owner_id: 'confirmation@example.test', revision: '1', ...preferences}}); j.dispose();
      await new Promise((resolve, reject) => {const request = indexedDB.open('fleet-workbench-v1', 1); request.onsuccess = () => {
        const db = request.result, tx = db.transaction('pending_operations', 'readwrite'), store = tx.objectStore('pending_operations');
        const sourceScope = JSON.stringify([JSON.stringify([location.origin + '/api', 'confirmation@example.test']), 'notification_intent_v1']);
        const read = store.get(sourceScope); read.onsuccess = () => {
          const row = read.result; row.operation.proof.preferences.preview = true; store.put(row);
        };
        tx.oncomplete = () => {db.close(); resolve();}; tx.onerror = () => reject(tx.error);
      };});
      const replacement = make('confirmation@example.test'), answer = await replacement.reserve({...intent, clientToken: 'after-corrupt-proof'});
      const rows = await dump(); replacement.dispose(); return {answer, rows};
    });
    assert.equal(corruptedConfirmation.answer.dispatch, false, 'a corrupted confirmed preference proof cannot release the next dispatch');
    assert.equal(corruptedConfirmation.answer.reason, 'journal_invalid');
    assert.equal(corruptedConfirmation.rows.some(row => row.operation.clientToken === 'after-corrupt-proof'), false);
    await tab.close(); assert.deepEqual(posts, []); assert.deepEqual(errors, []); assert.equal(receiptGets.length, 1);
    const report = {browser: 'chrome', business_posts: posts.length, receipt_gets: receiptGets.length, purged: true,
      old_idb_generation_dispatch: suspended.before.dispatch, revoked_reservation_dispatch: revokedDuringReservation.answer.dispatch,
      corrupt_confirmation_dispatch: corruptedConfirmation.answer.dispatch,
      cas_winners: winners.filter(result => result.dispatch).length, errors};
    fs.mkdirSync(process.env.FLEET_NOTIFICATION_EVIDENCE, {recursive: true});
    fs.writeFileSync(path.join(process.env.FLEET_NOTIFICATION_EVIDENCE, 'notification-journal.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify(report));
  } finally {await context.close(); await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
