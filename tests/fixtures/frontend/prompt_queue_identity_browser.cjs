const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const [origin, sessionId, riskScenario] = process.argv.slice(2);

async function persistentRevocationRisk(browser, scenario) {
  const context = await browser.newContext();
  const a = await context.newPage(), b = await context.newPage();
  const businessWrites = [];
  for (const page of [a,b]) page.on('request', request => {
    if (request.method() === 'POST' && /\/prompt-queue\/(?:items|mutations)$|\/messages$|\/api\/tasks$/.test(request.url())) businessWrites.push(request.url());
  });
  try {
    if (scenario === 'cross-tab') {
      let account = 'cross-tab-account';
      await a.route('**/api/operator/session', route => route.fulfill(account
        ? {json:{authenticated:true,user:{id:account,role:'admin',name:account}}}
        : {status:401,json:{ok:false,error:'unauthorized',detail:'logged out',request_id:null}}));
      await a.route('**/api/accounts/logout', async route => {account=null;await route.fulfill({json:{ok:true}});});
      await a.goto(origin+'/assistant');
      await a.waitForFunction(()=>document.getElementById('account-menu-name').textContent==='cross-tab-account');
      await b.goto(origin+'/config.js');
      await b.evaluate(async()=>{
        const {createQueueJournal}=await import('/assets/views/agent-chat/queue-journal.js');
        window.oldJournal=createQueueJournal({apiOrigin:'/api',accountId:'cross-tab-account',sessionId:'cross-tab'});
        await oldJournal.setDraft('OLD_TAB_PRIVATE_BODY');
        await oldJournal.saveOperation({kind:'submission',body:{client_token:'cross-tab-token',text:'OLD_TAB_FROZEN_BODY'}});
      });
      await a.locator('#account-menu-trigger').click();await a.locator('#operator-logout').click();
      await a.waitForURL(/\/login\?/);
      const stale = await b.evaluate(async()=>({accepted:await oldJournal.setDraft('OLD_TAB_REWROTE_AFTER_LOGOUT'),record:await oldJournal.read()}));
      assert.equal(stale.accepted,false,'logout in another tab must fence an already-created writer');
      assert.equal(stale.record.draft,'');assert.deepEqual(stale.record.operations,[]);
      await b.reload();
      const fresh = await b.evaluate(async()=>{
        const {createQueueJournal}=await import('/assets/views/agent-chat/queue-journal.js');
        return createQueueJournal({apiOrigin:'/api',accountId:'cross-tab-account',sessionId:'cross-tab'}).read();
      });
      assert.equal(fresh.draft,'');assert.deepEqual(fresh.operations,[]);
    } else if (scenario === 'failed-cleanup-reload') {
      await b.goto(origin+'/config.js');
      const before = await b.evaluate(async()=>{
        const {createQueueJournal,clearQueueJournalAccount}=await import('/assets/views/agent-chat/queue-journal.js');
        const options={apiOrigin:'/api',accountId:'failed-clear-account',sessionId:'failed-clear'};
        await createQueueJournal(options).setDraft('FAILED_CLEANUP_OLD_BODY');
        const original=IDBDatabase.prototype.transaction;let cleared;
        try {IDBDatabase.prototype.transaction=function(){throw new DOMException('fixture unavailable','InvalidStateError');};cleared=await clearQueueJournalAccount(options);}
        finally {IDBDatabase.prototype.transaction=original;}
        return {cleared,record:await createQueueJournal(options).read()};
      });
      assert.equal(before.cleared,false);assert.equal(before.record.draft,'');assert.equal(before.record.durable,false);
      await b.reload();
      const after = await b.evaluate(async()=>{
        const {createQueueJournal}=await import('/assets/views/agent-chat/queue-journal.js');
        return createQueueJournal({apiOrigin:'/api',accountId:'failed-clear-account',sessionId:'failed-clear'}).read();
      });
      assert.equal(after.draft,'','a failed cleanup marker must survive a fresh module/document');
      assert.equal(after.durable,false,'unverified cleanup must remain memory-only after reload');
      const retried=await b.evaluate(async()=>{
        const {createQueueJournal,clearQueueJournalAccount}=await import('/assets/views/agent-chat/queue-journal.js');
        const options={apiOrigin:'/api',accountId:'failed-clear-account',sessionId:'failed-clear'};
        const cleared=await clearQueueJournalAccount(options),journal=createQueueJournal(options);
        const old=await journal.read();await journal.setDraft('FRESH_AFTER_VERIFIED_CLEANUP');return {cleared,old};
      });
      assert.equal(retried.cleared,true);assert.equal(retried.old.draft,'');assert.equal(retried.old.durable,true);
      await b.reload();
      assert.equal(await b.evaluate(async()=>{
        const {createQueueJournal}=await import('/assets/views/agent-chat/queue-journal.js');
        return (await createQueueJournal({apiOrigin:'/api',accountId:'failed-clear-account',sessionId:'failed-clear'}).read()).draft;
      }),'FRESH_AFTER_VERIFIED_CLEANUP','ordinary reload keeps only the new authorized lifetime');
    } else if (scenario === 'overlapping-clear') {
      await a.goto(origin+'/config.js');await b.goto(origin+'/config.js');
      await a.evaluate(async()=>{
        const {createQueueJournal,clearQueueJournalAccount}=await import('/assets/views/agent-chat/queue-journal.js');
        const options={apiOrigin:'/api',accountId:'overlapping-clear-account',sessionId:'fresh-lifetime'};
        await createQueueJournal(options).setDraft('OLD_LIFETIME');
        let notify;const held=new Promise(resolve=>{notify=resolve;});
        const delayed={open(...args){
          const request=indexedDB.open(...args),proxy={get result(){return request.result;}};
          request.onupgradeneeded=event=>proxy.onupgradeneeded?.(event);
          request.onerror=event=>proxy.onerror?.(event);request.onblocked=event=>proxy.onblocked?.(event);
          request.onsuccess=()=>{window.releaseOlderClear=()=>proxy.onsuccess?.();notify();};return proxy;
        }};
        window.olderClear=clearQueueJournalAccount({...options,indexedDB:delayed});await held;
      });
      const newer=await b.evaluate(async()=>{
        const {createQueueJournal,clearQueueJournalAccount}=await import('/assets/views/agent-chat/queue-journal.js');
        const options={apiOrigin:'/api',accountId:'overlapping-clear-account',sessionId:'fresh-lifetime'};
        const result=await clearQueueJournalAccount(options);window.freshJournal=createQueueJournal(options);
        await freshJournal.setDraft('FRESH_AUTHORIZED_LIFETIME');return result;
      });
      const older=await a.evaluate(async()=>{releaseOlderClear();return olderClear;});
      const record=await b.evaluate(()=>freshJournal.read());
      assert.equal(newer,true);assert.equal(older,false,'a superseded cleanup in another tab cannot claim the new lifetime');
      assert.equal(record.draft,'FRESH_AUTHORIZED_LIFETIME','late old clear cannot delete another tab\'s new lifetime data');
    } else throw new Error('Unknown identity risk scenario '+scenario);
    assert.deepEqual(businessWrites,[],'recovery cleanup never replays a model or business write');
    console.log(JSON.stringify({ok:true,scenario,boundary:'Real Chrome/IndexedDB; cross-tab uses real shell logout with mocked operator and logout HTTP only; clear failures and delayed open are injected locally'}));
  } finally {await context.close();}
}

async function seedRecovery(page) {
  await page.evaluate(async sessionId => {
    const {createQueueJournal} = await import('/assets/views/agent-chat/queue-journal.js');
    const {createMessageJournal,createTaskJournal} = await import('/assets/views/agent-chat/service.js');
    const queue = createQueueJournal({apiOrigin:'/api',accountId:'account-A',sessionId:'evicted-secondary'});
    await queue.setDraft('A secondary private draft');
    await queue.saveOperation({kind:'submission',body:{client_token:'secondary-original',text:'A frozen private request'}});
    const other = createQueueJournal({apiOrigin:'/api',accountId:'account-B',sessionId});
    await other.setDraft('B independently stored draft');
    const foreign = createQueueJournal({apiOrigin:location.origin+'/foreign-api',accountId:'account-A',sessionId});
    await foreign.setDraft('A foreign origin draft');
    const messageKey = JSON.stringify(['fleet-native-message','/api','account-A',sessionId]);
    const taskKey = JSON.stringify(['fleet-native-task',location.origin+'/api/','account-A']);
    createMessageJournal(sessionStorage,messageKey).write({text:'A original message recovery',client_token:'message-original'});
    createTaskJournal(sessionStorage,taskKey).write({machine:'m1',project:'p',agent_type:'codex',instruction:'A original task recovery',client_token:'task-original'});
    sessionStorage.setItem(JSON.stringify(['fleet-native-message','/api','account-B',sessionId]),'B recovery');
    sessionStorage.setItem(JSON.stringify(['fleet-native-message','/foreign-api','account-A',sessionId]),'foreign recovery');
    sessionStorage.setItem('unrelated-recovery','keep');
  }, sessionId);
}

async function inspectRecovery(page) {
  return page.evaluate(async sessionId => {
    const {createQueueJournal} = await import('/assets/views/agent-chat/queue-journal.js');
    const read = (accountId,sessionId,apiOrigin='/api') => createQueueJournal({apiOrigin,accountId,sessionId}).read();
    return {
      active:await read('account-A',sessionId), secondary:await read('account-A','evicted-secondary'),
      other:await read('account-B',sessionId), foreign:await read('account-A',sessionId,location.origin+'/foreign-api'),
      recovery:Object.fromEntries(Object.entries(sessionStorage).filter(([key])=>key.startsWith('["fleet-native-'))),
      unrelated:sessionStorage.getItem('unrelated-recovery'),
    };
  }, sessionId);
}

(async () => {
  const browser = await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL || 'chrome',headless:true});
  try {
    if (riskScenario) {await persistentRevocationRisk(browser,riskScenario);return;}
    for (const scenario of ['switch-lru','logout-lru','switch-settings','reload']) {
      for (const width of [1440,390]) {
        const context = await browser.newContext({viewport:{width,height:950}});
        const page = await context.newPage();page.setDefaultTimeout(10000);
        const errors=[],writes=[],identities=[];let account='account-A';
        page.on('pageerror',error=>errors.push(error.message));
        page.on('request',request=>{if(request.method()==='POST' && /\/prompt-queue\/(?:items|mutations)$|\/messages$|\/api\/tasks$/.test(request.url()))writes.push(request.url());});
        await page.route('**/api/operator/session',async route=>{
          identities.push(account);
          await route.fulfill(account ? {json:{authenticated:true,user:{id:account,role:'admin',name:account}}}
            : {status:401,json:{ok:false,error:'unauthorized',detail:'logged out',request_id:null}});
        });
        await page.route('**/api/accounts/logout',async route=>{
          assert.equal(route.request().method(),'POST');account=null;
          await route.fulfill({json:{ok:true}});
        });
        await page.goto(origin+'/session/'+sessionId+'?view=chat');
        const input=page.getByLabel('给电脑 Agent 的消息');
        const ready=()=>page.waitForFunction(()=>{const button=document.querySelector('[aria-label="加入待发队列"]');return button&&!button.disabled;});
        await ready();await input.fill('A visible private draft');
        await page.waitForFunction(async sessionId=>{
          const {createQueueJournal}=await import('/assets/views/agent-chat/queue-journal.js');
          return (await createQueueJournal({apiOrigin:'/api',accountId:'account-A',sessionId}).read()).draft==='A visible private draft';
        },sessionId);
        await seedRecovery(page);
        if (scenario === 'switch-settings') {
          await page.evaluate(()=>window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path:'/settings/models'}})));
          await page.getByRole('dialog').waitFor();
        } else {
          // Five distinct alternatives evict the native route from the five-entry LRU.
          for (const path of ['/assistant','/assistant?view=sessions','/usage','/monitoring','/plugins']) {
            await page.evaluate(path=>window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path}})),path);
            await page.waitForFunction(path=>location.pathname+location.search===path,path);
          }
        }
        if (scenario.startsWith('switch')) {
          const before=await page.evaluate(()=>performance.timeOrigin);account='account-B';
          await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
          await page.waitForFunction(previous=>performance.timeOrigin!==previous,before);
          await page.locator('#account-menu-name').waitFor({state:'attached'});
          await page.waitForFunction(()=>document.getElementById('account-menu-name')?.textContent==='account-B');
          assert.ok(identities.includes('account-A')&&identities.includes('account-B'));
        } else if (scenario === 'logout-lru') {
          if(width===390)await page.locator('#navigation-toggle').click();
          await page.getByRole('button',{name:'账号菜单',exact:true}).click();
          await page.getByRole('menuitem',{name:'退出登录',exact:true}).click();
          await page.waitForURL(/\/login\?/);
          await page.getByLabel('操作员令牌').waitFor();
        } else {
          await page.evaluate(sessionId=>window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path:'/session/'+sessionId+'?view=chat'}})),sessionId);
          await ready();assert.equal(await input.inputValue(),'A visible private draft');
          await page.reload();await ready();assert.equal(await input.inputValue(),'A visible private draft');
        }
        const record=await inspectRecovery(page);
        if (scenario === 'reload') {
          assert.equal(record.active.draft,'A visible private draft','ordinary reload preserves recovery');
          assert.equal(record.secondary.draft,'A secondary private draft');
          assert.equal(record.secondary.operations[0].body.text,'A frozen private request');
          assert.ok(Object.keys(record.recovery).some(key=>JSON.parse(key)[2]==='account-A'),'reload preserves message/task recovery');
        } else {
          assert.equal(record.active.draft,'','identity loss removes the evicted active route draft');
          assert.deepEqual(record.active.operations,[]);
          assert.equal(record.secondary.draft,'','account cleanup covers never-mounted session drafts');
          assert.deepEqual(record.secondary.operations,[],'account cleanup removes immutable request bodies');
          assert.ok(!Object.keys(record.recovery).some(key=>JSON.parse(key)[2]==='account-A'&&JSON.parse(key)[1]!=='/foreign-api'),
            'account cleanup covers message/task journals after their views were evicted');
        }
        assert.equal(record.other.draft,'B independently stored draft','other account journal is untouched');
        assert.equal(record.foreign.draft,'A foreign origin draft','other API scope is untouched');
        assert.equal(record.unrelated,'keep');assert.deepEqual(writes,[],'lifecycle and recovery never replay a business write');
        assert.deepEqual(errors,[]);await context.close();
      }
    }
    const page=await browser.newPage();await page.goto(origin+'/config.js');
    await page.evaluate(async()=>{
      const {createQueueJournal,clearQueueJournalAccount}=await import('/assets/views/agent-chat/queue-journal.js');
      const options={apiOrigin:'/api',accountId:'epoch-owner',sessionId:'late-open'};
      const old=createQueueJournal(options);
      // Revocation starts before the pending open/read callback can create its
      // write transaction. Both the pending writer and later writers are fenced.
      const pending=old.setDraft('pending private plaintext');
      const clearing=clearQueueJournalAccount(options);
      await Promise.all([pending,clearing]);
      if((await old.read()).draft)throw new Error('revoked journal retained its memory body');
      if(await old.setDraft('late private plaintext'))throw new Error('revoked writer was accepted');
      const fresh=createQueueJournal(options);
      if((await fresh.read()).draft)throw new Error('pending writer restored removed IndexedDB text');
      await fresh.setDraft('fresh identity text');
      await old.setDraft('late old identity text');
      if((await fresh.read()).draft!=='fresh identity text')throw new Error('old writer replaced fresh identity text');
      const peerOptions={apiOrigin:'/api',accountId:'peer-account',sessionId:'peer-session'};
      const first=createQueueJournal(peerOptions),peer=createQueueJournal(peerOptions);
      await first.setDraft('peer private text');await peer.read();
      if(await first.clearAccount()!==true)throw new Error('account clear did not confirm durable deletion');
      if(await peer.setDraft('stale peer private text'))throw new Error('account clear left sibling writer authorized');
      const next=createQueueJournal(peerOptions);
      if((await next.read()).draft)throw new Error('sibling journal restored account plaintext');
      await next.setDraft('next identity');
      await peer.clearAccount();
      if((await next.read()).draft!=='next identity')throw new Error('stale sibling clear removed fresh identity body');
      await first.reauthorize();await first.setDraft('explicitly reauthorized');
      if((await first.read()).draft!=='explicitly reauthorized')throw new Error('explicit reauthorization could not create fresh recovery');
    });
    await page.close();
    console.log(JSON.stringify({ok:true,checked:'A->B, logout, LRU, settings background, reload, origin/account scope, no business replay'}));
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
