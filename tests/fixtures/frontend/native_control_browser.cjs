const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const [origin] = process.argv.slice(2);
const generation = 'rig_' + 'a'.repeat(64);
const receipt = changes => ({request_id:'ri_'+'b'.repeat(32), command_id:'cmd_1', session_id:'s',
  operation:'steer',runtime_generation:generation,created_s:1796200000,state:'unknown',
  reason_code:'native_input_unknown',writer_blocked:true,replayed:false,...changes});

async function surface(page) {
  await page.goto(origin + '/config.js');
  await page.setContent('<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/assets/styles/app.css"></head><body><main id="target"></main></body></html>');
}
async function mountChat(page, accountId='account-a') {
  await page.evaluate(async ({accountId,generation}) => {
    for (const name of ['ChatPromptInput','AutoScrollAnchor','StreamMarkdown','ToolCallBadge','ThinkingBlock']) await import('/assets/ui/'+name+'.js');
    const {mountAgentChat}=await import('/assets/views/agent-chat.js');
    const api=await import('/assets/api/client.js');
    const capability={available:true,capabilities:['steer','interrupt'],runtime_generation:generation,reason_code:'native_ack'};
    window.fixtureCapability=capability;
    window.fixtureReads={active:0,maximum:0,count:0};
    window.fixtureIdentity=new AbortController();
    const store={subscribe(){return ()=>{};},getState(){return {status:{features:{}},sessionSummaries:{},tasks:{}};}};
    const fake={...api,async getSession(id){return {session:{session_id:id,machine_id:'m',managed:true,agent_family:'codex',
      current_state:'running',runtime_input:window.fixtureCapability,allowed_actions:[]}};},
      async getSessionEvents(){const reads=window.fixtureReads;reads.active++;reads.count++;reads.maximum=Math.max(reads.active,reads.maximum);
        await Promise.resolve();reads.active--;return {events:[],next_cursor:'0',before_cursor:'0',has_more:false};}};
    window.fixtureTeardown=mountAgentChat(document.querySelector('#target'),{sessionId:'s',store,api:fake,account:{id:accountId,role:'admin'},identitySignal:window.fixtureIdentity.signal});
  }, {accountId,generation});
}
async function workbenchScenario(browser,width) {
  const context=await browser.newContext({viewport:{width,height:950}}),page=await context.newPage();
  const errors=[],writes=[],lookups=[];
  page.setDefaultTimeout(10000);page.on('pageerror',error=>errors.push(error.message));
  const paneGeneration=id=>'rig_'+id.slice(-1).repeat(64);
  await page.route(origin+'/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),id=url.pathname.split('/')[3];
    if(request.method()==='POST'&&url.pathname.endsWith('/steering')) {
      writes.push({id,body:request.postDataJSON()});
      return route.fulfill({json:{receipt:receipt({request_id:'ri_'+id.slice(-1).repeat(32),command_id:'cmd_'+id,
        session_id:id,runtime_generation:paneGeneration(id),state:'accepted',reason_code:'native_ack'}),request_id:'trace'}});
    }
    if(request.method()==='POST'&&url.pathname.endsWith('/runtime-input/operations/lookup')) {
      lookups.push({id,body:request.postDataJSON()});
      return route.fulfill({json:{receipt:receipt({request_id:'ri_'+id.slice(-1).repeat(32),command_id:'cmd_'+id,
        session_id:id,runtime_generation:paneGeneration(id),state:'accepted',reason_code:'native_ack'}),request_id:'trace'}});
    }
    return route.fulfill({status:404,json:{ok:false,error:'not_found',detail:'',request_id:'trace'}});
  });
  await surface(page);
  await page.evaluate(async()=>{
    document.body.dataset.page='workbench';
    const {mountWorkbench}=await import('/assets/views/workbench.js');
    const api=await import('/assets/api/client.js');
    window.fixtureRef=n=>({kind:'native',id:'wb1_'+String(n).repeat(64)});
    window.fixtureReads={active:{},maximum:{},count:{}};
    window.fixtureIdentity=new AbortController();
    const item=n=>({ref:fixtureRef(n),display_name:'Native '+n,source_status:'ok',agent_family:'codex',
      activity_state:'running',deep_link:'/workbench?kind=native&ref='+fixtureRef(n).id,capabilities:{read:true}});
    const fake={...api,
      async getWorkbenchCapabilities(){return {enabled:true,allowed_source_kinds:['native'],inbox_enabled:false};},
      async getWorkbenchMuseCapabilities(){return {schema_version:1,enabled:false};},
      async listWorkbenchSessions(){return {items:[1,2,3,4].map(item),next_cursor:null,source_status:'ok',partial_sources:[]};},
      async openWorkbenchPane(ref){const n=ref.id.slice(-1);return {ref,kind:'native',sourceId:'pane-'+n,deepLink:'/session/pane-'+n+'?view=chat'};},
      async getStatus(){return {features:{}};},
      async getSession(id){return {session:{session_id:id,managed:true,native_title:'Native '+id.slice(-1),current_state:'running',
        runtime_input:{available:true,capabilities:['steer','interrupt'],runtime_generation:'rig_'+id.slice(-1).repeat(64),reason_code:'native_ack'},allowed_actions:[]}};},
      async getSessionEvents(id){const reads=window.fixtureReads;reads.active[id]=(reads.active[id]||0)+1;
        reads.maximum[id]=Math.max(reads.active[id],reads.maximum[id]||0);reads.count[id]=(reads.count[id]||0)+1;
        await Promise.resolve();reads.active[id]--;return {events:[],next_cursor:'0',before_cursor:'0',has_more:false};},
    };
    window.fixtureTeardown=mountWorkbench(document.querySelector('#target'),{api:fake,account:{id:'four-panes',role:'admin'},apiOrigin:'/api',kind:'native',identitySignal:fixtureIdentity.signal});
  });
  await page.locator('.workbench-session-card').first().waitFor();
  for(const n of [1,2,3,4]) await page.evaluate(n=>fixtureTeardown.updateRoute({page:'workbench',kind:'native',ref:fixtureRef(n).id}),n);
  await page.waitForFunction(()=>document.querySelectorAll('.workbench-pane').length===4&&[...document.querySelectorAll('.workbench-pane')].every(p=>p.getAttribute('aria-busy')==='false'));
  assert.equal(await page.locator('.workbench-pane:visible').count(),width===390?1:4);
  for(const n of [1,2,3,4]) {
    await page.locator('.workbench-pane-tab').nth(n-1).click();
    const pane=page.locator('.workbench-pane').nth(n-1);
    await pane.getByLabel('窗格 '+n+' 的输入模式').selectOption('steer');
    await pane.getByLabel('窗格 '+n+' 的消息草稿').fill('仅送往窗格 '+n);
    await pane.getByLabel('窗格 '+n+' 的消息草稿').press('Enter');
    await pane.getByText('当前轮已接受补充',{exact:true}).waitFor();
    assert.equal(await pane.getByRole('button',{name:'请求中断当前轮',exact:true}).isEnabled(),false);
    assert.equal(await pane.locator('.assistant-messages chat-message-row').count(),0);
  }
  assert.equal(writes.length,4);
  for(const [index,write]of writes.entries()) {
    const n=index+1;assert.equal(write.id,'pane-'+n);assert.equal(write.body.text,'仅送往窗格 '+n);
    assert.equal(write.body.expected_runtime_generation,paneGeneration(write.id));
  }
  assert.equal(new Set(writes.map(row=>row.body.client_token)).size,4);
  assert.ok(lookups.every(row=>row.body.client_token===writes.find(write=>write.id===row.id).body.client_token));
  assert.equal(await page.evaluate(()=>Object.values(fixtureReads.maximum).every(value=>value===1)),true,'each pane keeps one transcript reader');
  assert.equal(await page.locator('.workbench-pane:visible').evaluateAll(panes=>panes.every(pane=>{
    const panel=pane.getBoundingClientRect(),form=pane.querySelector('form').getBoundingClientRect();
    return form.top>=panel.top&&form.bottom<=panel.bottom;
  })),true,'runtime receipt cards cannot clip the pane composer');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:'/tmp/native-control-workbench-'+width+'.png',fullPage:true});
  await page.evaluate(()=>{fixtureIdentity.abort();fixtureTeardown();});
  assert.equal(await page.locator('.workbench-view').textContent(),'');
  assert.deepEqual(errors,[]);await context.close();
}
(async()=>{
  const browser=await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL||'chrome',headless:true});
  try {
    // Real IndexedDB reopen, native internal scope, cross-tab revocation and
    // identity/dedup transaction behavior share the production W4 store.
    const context=await browser.newContext();
    const page=await context.newPage();await surface(page);
    await page.evaluate(async generation=>{
      const {createRuntimeInputJournal}=await import('/assets/views/agent-chat/runtime-input-journal.js');
      const journal=createRuntimeInputJournal({apiOrigin:'/api',accountId:'journal-a',sessionId:'s'});
      const op={operation:'steer',body:{client_token:'original-token',expected_runtime_generation:generation,text:'frozen private'},createdAt:1};
      const saved=await journal.saveOperation(op);if(!saved.ok||!saved.durable)throw new Error('IDB not durable');
      const duplicate=await journal.saveOperation(op);if(!duplicate.ok)throw new Error('same operation lost');
      journal.dispose();
    },generation);
    await page.close();
    const reopened=await context.newPage();await surface(reopened);
    await reopened.evaluate(async generation=>{
      const {createRuntimeInputJournal}=await import('/assets/views/agent-chat/runtime-input-journal.js');
      window.journal=createRuntimeInputJournal({apiOrigin:'/api',accountId:'journal-a',sessionId:'s'});
      const restored=await window.journal.read();if(restored.operations.length!==1||restored.operations[0].body.client_token!=='original-token')throw new Error('IDB reopen lost original');
      const other=createRuntimeInputJournal({apiOrigin:'/api',accountId:'journal-b',sessionId:'s'});
      if((await other.read()).operations.length)throw new Error('cross account leak');other.dispose();
      const wrong=createRuntimeInputJournal({apiOrigin:'/api',accountId:'journal-a',sessionId:'other'});
      if((await wrong.read()).operations.length)throw new Error('cross session leak');wrong.dispose();
    },generation);
    const revoker=await context.newPage();await surface(revoker);
    await revoker.evaluate(async()=>{const {clearWorkbenchJournalAccount}=await import('/assets/views/workbench/journal.js');
      if(!await clearWorkbenchJournalAccount({apiOrigin:'/api',accountId:'journal-a'}))throw new Error('account cleanup failed');});
    await reopened.waitForFunction(()=>window.journal.status().revoked===true);
    assert.equal(await reopened.evaluate(async()=>(await window.journal.read()).operations.length),0);
    await context.close();

    for(const width of [1440,390]) {
      const ctx=await browser.newContext({viewport:{width,height:950}}), page=await ctx.newPage();
      page.setDefaultTimeout(10000);
      const errors=[],writes=[],lookups=[];let outcome=receipt();
      page.on('pageerror',error=>errors.push(error.message));
      await page.route(origin+'/api/**',async route=>{
        const request=route.request(),url=new URL(request.url());
        if(request.method()==='POST'&&url.pathname.endsWith('/runtime-input/operations/lookup')){
          lookups.push(request.postDataJSON());return route.fulfill({json:{receipt:outcome,request_id:'transport-trace'}});
        }
        if(request.method()==='POST'&&/\/(steering|interrupt|messages|prompt-queue\/items)$/.test(url.pathname)) {
          writes.push({url:url.pathname,body:request.postDataJSON()});
          return route.fulfill({json:{receipt:outcome,request_id:'transport-trace'}});
        }
        return route.fulfill({status:404,json:{ok:false,error:'not_found',detail:'',request_id:'trace'}});
      });
      await surface(page);
      await page.evaluate(async generation=>{const {createRuntimeInputJournal}=await import('/assets/views/agent-chat/runtime-input-journal.js');
        const journal=createRuntimeInputJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s'});
        await journal.saveOperation({operation:'steer',body:{client_token:'frozen-unknown',expected_runtime_generation:generation,text:'原始补充'},createdAt:1});journal.dispose();},generation);
      await mountChat(page);
      await page.getByText('补充是否送达尚未确认',{exact:true}).waitFor();
      assert.deepEqual(writes,[]);assert.ok(lookups.length>=1);assert.ok(lookups.every(row=>row.client_token==='frozen-unknown'));
      await page.reload();await surface(page);await mountChat(page);
      await page.getByText('补充是否送达尚未确认',{exact:true}).waitFor();
      assert.deepEqual(writes,[]);assert.ok(lookups.length>=2);
      assert.equal(await page.getByRole('button',{name:'请求中断当前轮',exact:true}).isEnabled(),false);
      assert.equal(await page.getByText('已停止',{exact:true}).count(),0);
      await page.getByLabel('输入模式',{exact:true}).selectOption('steer');
      await page.getByLabel('给电脑 Agent 的消息').fill('不应自动替换原操作');
      assert.equal(await page.getByRole('button',{name:'补充当前轮',exact:true}).isEnabled(),false);
      assert.deepEqual(writes,[]);
      // An immutable accepted receipt plus unreleased writer stays blocked.
      outcome=receipt({state:'accepted',reason_code:'native_ack'});
      // Original unknown first outcome cannot be rewritten accepted. Use a
      // fresh account/session lifetime for the separate accepted case.
      await page.evaluate(()=>{window.fixtureIdentity.abort();window.fixtureTeardown();});
      await surface(page);await mountChat(page,'account-b');
      await page.getByLabel('输入模式',{exact:true}).selectOption('steer');
      const input=page.getByLabel('给电脑 Agent 的消息');await input.fill('当前轮补充');await input.press('Enter');
      await page.getByText('当前轮已接受补充',{exact:true}).waitFor();
      assert.equal(writes.length,1);assert.equal(writes[0].body.text,'当前轮补充');
      assert.equal(writes[0].body.expected_runtime_generation,generation);
      assert.equal(await page.locator('.assistant-messages chat-message-row').count(),0,'accepted must not synthesize another user row');
      assert.equal(await page.getByRole('button',{name:'请求中断当前轮',exact:true}).isEnabled(),false);
      assert.equal(await page.evaluate(()=>window.fixtureReads.maximum),1);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      await page.screenshot({path:'/tmp/native-control-'+width+'.png',fullPage:true});
      assert.deepEqual(errors,[]);await ctx.close();
      await workbenchScenario(browser,width);
    }
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
