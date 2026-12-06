const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const [origin] = process.argv.slice(2);
const generation = 'rig_' + 'a'.repeat(64), requestId = 'ri_' + 'b'.repeat(32);
const original = {operation:'steer',body:{client_token:'original-token',expected_runtime_generation:generation,text:' 原补充\n保持原样 '},createdAt:1};
const receipt = (changes={}) => ({request_id:requestId,command_id:'cmd_1',session_id:'s',operation:'steer',runtime_generation:generation,
  created_s:1796200000,state:'rejected',reason_code:'native_error',writer_blocked:true,replayed:false,...changes});
const result = (changes={}) => ({receipt:receipt({writer_blocked:false}),queue:{item_id:'pqi_ri_'+'b'.repeat(32),state:'pending',command_id:null,revision:'3'},
  replayed:false,request_id:'trace',...changes});
async function surface(page) {
  await page.goto(origin+'/config.js');
  await page.setContent('<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/assets/styles/app.css"></head><body><main id="target"></main></body></html>');
}
async function seed(page, accountId, sessionId='s', token='original-token', request=requestId, text=original.body.text) {
  await page.evaluate(async ({accountId,sessionId,token,request,text,generation})=>{
    const {createRuntimeInputJournal}=await import('/assets/views/agent-chat/runtime-input-journal.js');
    const journal=createRuntimeInputJournal({apiOrigin:'/api',accountId,sessionId});
    const operation={operation:'steer',body:{client_token:token,expected_runtime_generation:generation,text},createdAt:1};
    const saved=await journal.saveOperation(operation);if(!saved.ok||!saved.durable)throw new Error('missing durable original');
    await journal.noteReceipt(operation,{request_id:request,command_id:'cmd_'+sessionId,session_id:sessionId,operation:'steer',runtime_generation:generation,
      created_s:1796200000,state:'rejected',reason_code:'native_error',writer_blocked:true,replayed:false});journal.dispose();
  },{accountId,sessionId,token,request,text,generation});
}
async function mountChat(page,accountId,active=false) {
  await page.evaluate(async({accountId,generation,active})=>{
    for(const name of ['ChatPromptInput','AutoScrollAnchor','StreamMarkdown','ToolCallBadge','ThinkingBlock']) await import('/assets/ui/'+name+'.js');
    const {mountAgentChat}=await import('/assets/views/agent-chat.js');const api=await import('/assets/api/client.js');
    window.fixtureIdentity=new AbortController();window.fixtureReads={active:0,maximum:0,count:0};
    window.fixtureQueue={supported:true,available:true,schema_version:1,reason_code:'available'};
    window.fixtureNative=active?{available:true,capabilities:['steer','interrupt'],runtime_generation:generation,reason_code:'native_ack'}
      :{available:false,capabilities:[],runtime_generation:null,reason_code:'no_active_turn'};
    const fake={...api,async getSession(id){return {session:{session_id:id,machine_id:'m',managed:true,agent_family:'codex',current_state:'running',
      runtime_input:fixtureNative,input_capabilities:{queue:fixtureQueue},allowed_actions:[]}};},
      async getSessionEvents(){const reads=fixtureReads;reads.active++;reads.maximum=Math.max(reads.active,reads.maximum);reads.count++;
        await Promise.resolve();reads.active--;return {events:[],next_cursor:'0',before_cursor:'0',has_more:false};},
      async getPromptQueue(id){return {schema_version:1,session_id:id,revision:'3',capabilities:{enqueue:true,cancel:true},active:null,items:[],barrier:null};}};
    const store={subscribe(){return ()=>{};},getState(){return {status:{features:{}},sessionSummaries:{},tasks:{}};}};
    window.fixtureTeardown=mountAgentChat(document.querySelector('#target'),{sessionId:'s',store,api:fake,account:{id:accountId,role:'admin'},identitySignal:fixtureIdentity.signal});
  },{accountId,generation,active});
}
async function directScenario(browser,width) {
  const context=await browser.newContext({viewport:{width,height:950}}),page=await context.newPage();
  page.setDefaultTimeout(12000);const errors=[],writes=[],lookups=[],nativeWrites=[];let first=true,confirmed=false;
  page.on('pageerror',error=>errors.push(error.message));
  const answer=()=>result({receipt:receipt({command_id:'cmd_s',writer_blocked:false})});
  await page.route(origin+'/api/**',async route=>{
    const request=route.request(),url=new URL(request.url());
    if(request.method()==='POST'&&url.pathname.endsWith('/steering')) {
      nativeWrites.push(request.postDataJSON());return route.fulfill({json:{receipt:receipt({command_id:'cmd_s'}),request_id:'steer-trace'}});
    }
    if(request.method()==='POST'&&url.pathname.endsWith('/queue-fallback/lookup')) {
      lookups.push({url:url.pathname,body:request.postDataJSON()});
      return confirmed?route.fulfill({json:answer()}):route.fulfill({status:404,json:{ok:false,error:'runtime_input_not_found',detail:'',request_id:'trace'}});
    }
    if(request.method()==='POST'&&url.pathname.endsWith('/queue-fallback')) {
      writes.push({url:url.pathname,body:request.postDataJSON()});
      if(first){first=false;return route.abort('failed');}confirmed=true;return route.fulfill({json:answer()});
    }
    if(request.method()==='POST')throw new Error('unexpected business POST '+url.pathname);
    return route.fulfill({status:404,json:{ok:false,error:'not_found',detail:'',request_id:'trace'}});
  });
  await surface(page);await seed(page,'direct-'+width);await mountChat(page,'direct-'+width);
  await page.getByRole('button',{name:'转入待发队列',exact:true}).waitFor();
  assert.equal(writes.length,0);assert.equal(lookups.length,0);
  await page.getByRole('button',{name:'转入待发队列',exact:true}).click();
  await page.getByText('将原补充加入下一轮待发队列，内容保持原样。',{exact:true}).waitFor();
  assert.equal(writes.length,0);await page.getByRole('button',{name:'取消转队',exact:true}).click();
  await page.getByRole('button',{name:'转入待发队列',exact:true}).click();
  await page.getByRole('button',{name:'确认转入队列',exact:true}).click();
  await page.getByRole('button',{name:'重试同一转队操作',exact:true}).waitFor();
  assert.equal(writes.length,1);assert.ok(lookups.length>=1);
  const transferToken=writes[0].body.client_token;
  assert.notEqual(transferToken,'original-token');assert.deepEqual(Object.keys(writes[0].body),['client_token']);
  assert.equal(writes[0].url,'/api/sessions/s/runtime-input/'+requestId+'/queue-fallback');
  await page.reload();await surface(page);await mountChat(page,'direct-'+width);
  await page.getByRole('button',{name:'重试同一转队操作',exact:true}).waitFor();
  assert.equal(writes.length,1,'reload must never replay a business POST');
  assert.ok(lookups.every(value=>value.body.client_token===transferToken));
  await page.getByRole('button',{name:'重试同一转队操作',exact:true}).click();
  await page.getByText('已转入待发队列 · 待发送',{exact:true}).waitFor();
  assert.equal(writes.length,2);assert.deepEqual(writes[1],writes[0]);
  assert.equal(await page.getByRole('button',{name:'转入待发队列',exact:true}).count(),0);
  assert.equal(await page.locator('.assistant-messages chat-message-row').count(),0,'queue transfer cannot synthesize transcript');
  assert.equal(await page.evaluate(()=>fixtureReads.maximum),1,'one transcript reader');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:'/tmp/native-fallback-chat-'+width+'.png',fullPage:true});
  await page.evaluate(()=>{fixtureIdentity.abort();fixtureTeardown();});
  assert.equal(await page.locator('.native-chat').count(),0);
  // Exercise the complete steer -> rejected -> explicit queue path as well
  // as the durable restored-rejection path above.
  await surface(page);await mountChat(page,'pipeline-'+width,true);
  await page.getByLabel('输入模式',{exact:true}).selectOption('steer');
  await page.getByLabel('给电脑 Agent 的消息').fill(original.body.text);
  await page.getByLabel('给电脑 Agent 的消息').press('Enter');
  await page.getByRole('button',{name:'转入待发队列',exact:true}).waitFor();
  assert.equal(nativeWrites.length,1);assert.equal(nativeWrites[0].text,original.body.text);assert.equal(writes.length,2);
  await page.getByRole('button',{name:'转入待发队列',exact:true}).click();
  await page.getByRole('button',{name:'确认转入队列',exact:true}).click();
  await page.getByText('已转入待发队列 · 待发送',{exact:true}).waitFor();
  assert.equal(writes.length,3);assert.notEqual(writes[2].body.client_token,nativeWrites[0].client_token);
  assert.deepEqual(Object.keys(writes[2].body),['client_token']);
  assert.equal(await page.locator('.assistant-messages chat-message-row').count(),0);
  await page.evaluate(()=>{fixtureIdentity.abort();fixtureTeardown();});
  assert.deepEqual(errors,[]);await context.close();
}
async function idbConcurrency(browser) {
  const context=await browser.newContext(),a=await context.newPage(),b=await context.newPage();
  await surface(a);await surface(b);await seed(a,'concurrent');
  const writes=[];
  await context.route(origin+'/api/**',async route=>{
    const request=route.request(),url=new URL(request.url());
    if(url.pathname.endsWith('/queue-fallback')){writes.push(request.postDataJSON());return route.fulfill({json:result({receipt:receipt({command_id:'cmd_s',writer_blocked:false})})});}
    return route.fulfill({status:404,json:{ok:false,error:'runtime_input_not_found',detail:'',request_id:'trace'}});
  });
  for(const [page,token]of [[a,'tab-a-token'],[b,'tab-b-token']]) await page.evaluate(async({token,generation})=>{
    const {createRuntimeInputJournal}=await import('/assets/views/agent-chat/runtime-input-journal.js');
    const {createRuntimeInputController}=await import('/assets/views/agent-chat/runtime-input.js');
    const {createNativeChatService}=await import('/assets/views/agent-chat/service.js');const api=await import('/assets/api/client.js');
    window.journal=createRuntimeInputJournal({apiOrigin:'/api',accountId:'concurrent',sessionId:'s'});
    window.controller=createRuntimeInputController({sessionId:'s',journal,service:createNativeChatService(api),newToken:()=>token});
    await controller.mount({available:true,capabilities:['steer'],runtime_generation:generation,reason_code:'native_ack'},
      {supported:true,available:true,schema_version:1,reason_code:'available'});
  },{token,generation});
  const attempts=await Promise.all([a.evaluate(()=>controller.queueFallback('original-token')),b.evaluate(()=>controller.queueFallback('original-token'))]);
  assert.equal(attempts.filter(Boolean).length,1);assert.equal(writes.length,1,'atomic IDB parent reservation excludes second tab dispatch');
  const child=await a.evaluate(async()=>{const state=await journal.read();return {count:state.fallbackOperations.length,
    token:state.fallbackOperations[0].body.client_token,blocked:state.operations[0].receipt.writer_blocked,result:state.fallbackOperations[0].result};});
  assert.equal(child.count,1);assert.equal(child.token,writes[0].client_token);assert.equal(child.blocked,false);assert.equal(child.result.queue.revision,'3');
  await a.close();const reopened=await context.newPage();await surface(reopened);
  await reopened.evaluate(async({token})=>{const {createRuntimeInputJournal}=await import('/assets/views/agent-chat/runtime-input-journal.js');
    window.journal=createRuntimeInputJournal({apiOrigin:'/api',accountId:'concurrent',sessionId:'s'});
    const stored=await journal.read();if(stored.fallbackOperations.length!==1||stored.fallbackOperations[0].body.client_token!==token||stored.operations[0].receipt.writer_blocked)throw new Error('association not durable');
    for(const [accountId,sessionId]of [['other','s'],['concurrent','other']]){const wrong=createRuntimeInputJournal({apiOrigin:'/api',accountId,sessionId});
      const state=await wrong.read();if(state.operations.length||state.fallbackOperations.length)throw new Error('scope leak');wrong.dispose();}
  },{token:child.token});
  await b.evaluate(async()=>{const {clearWorkbenchJournalAccount}=await import('/assets/views/workbench/journal.js');
    await clearWorkbenchJournalAccount({apiOrigin:'/api',accountId:'concurrent'});});
  await reopened.waitForFunction(()=>journal.status().revoked);
  assert.equal(await reopened.evaluate(async()=>(await journal.read()).fallbackOperations.length),0);await context.close();
}
async function workbenchScenario(browser,width) {
  const context=await browser.newContext({viewport:{width,height:950}}),page=await context.newPage();
  page.setDefaultTimeout(12000);const errors=[],writes=[];page.on('pageerror',error=>errors.push(error.message));
  await page.route(origin+'/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),sid=url.pathname.split('/')[3],digit=sid?.slice(-1);
    if(request.method()==='POST'&&url.pathname.endsWith('/queue-fallback')) {
      writes.push({sid,body:request.postDataJSON()});
      return route.fulfill({json:result({receipt:receipt({request_id:'ri_'+digit.repeat(32),command_id:'cmd_'+sid,session_id:sid,writer_blocked:false}),
        queue:{item_id:'pqi_ri_'+digit.repeat(32),state:'pending',command_id:null,revision:'3'}})});
    }
    return route.fulfill({status:404,json:{ok:false,error:'not_found',detail:'',request_id:'trace'}});
  });
  await surface(page);
  for(const n of [1,2,3,4])await seed(page,'workbench-'+width,'pane-'+n,'original-'+n,'ri_'+String(n).repeat(32),'仅转队窗格 '+n);
  await page.evaluate(async({width})=>{
    document.body.dataset.page='workbench';const {mountWorkbench}=await import('/assets/views/workbench.js');const api=await import('/assets/api/client.js');
    window.fixtureIdentity=new AbortController();window.fixtureRef=n=>({kind:'native',id:'wb1_'+String(n).repeat(64)});
    window.fixtureReads={active:{},maximum:{},count:{}};
    const item=n=>({ref:fixtureRef(n),display_name:'Native '+n,source_status:'ok',agent_family:'codex',activity_state:'running',
      deep_link:'/workbench?kind=native&ref='+fixtureRef(n).id,capabilities:{read:true}});
    const fake={...api,async getWorkbenchCapabilities(){return {enabled:true,allowed_source_kinds:['native'],inbox_enabled:false};},
      async getWorkbenchMuseCapabilities(){return {schema_version:1,enabled:false};},
      async listWorkbenchSessions(){return {items:[1,2,3,4].map(item),next_cursor:null,source_status:'ok',partial_sources:[]};},
      async openWorkbenchPane(ref){const n=ref.id.slice(-1);return {ref,kind:'native',sourceId:'pane-'+n,deepLink:'/session/pane-'+n+'?view=chat'};},
      async getStatus(){return {features:{}};},async getSession(id){return {session:{session_id:id,managed:true,native_title:'Native '+id.slice(-1),current_state:'running',
        runtime_input:{available:false,capabilities:[],runtime_generation:null,reason_code:'no_active_turn'},
        input_capabilities:{queue:{supported:true,available:true,schema_version:1,reason_code:'available'}},allowed_actions:[]}};},
      async getSessionEvents(id){const reads=fixtureReads;reads.active[id]=(reads.active[id]||0)+1;reads.maximum[id]=Math.max(reads.active[id],reads.maximum[id]||0);
        reads.count[id]=(reads.count[id]||0)+1;await Promise.resolve();reads.active[id]--;return {events:[],next_cursor:'0',before_cursor:'0',has_more:false};}};
    window.fixtureTeardown=mountWorkbench(document.querySelector('#target'),{api:fake,account:{id:'workbench-'+width,role:'admin'},apiOrigin:'/api',kind:'native',identitySignal:fixtureIdentity.signal});
  },{width});
  await page.locator('.workbench-session-card').first().waitFor();
  for(const n of [1,2,3,4])await page.evaluate(n=>fixtureTeardown.updateRoute({page:'workbench',kind:'native',ref:fixtureRef(n).id}),n);
  await page.waitForFunction(()=>document.querySelectorAll('.workbench-pane').length===4&&[...document.querySelectorAll('.workbench-pane')].every(pane=>pane.getAttribute('aria-busy')==='false'));
  assert.equal(writes.length,0);
  for(const n of [1,2,3,4]) {
    await page.locator('.workbench-pane-tab').nth(n-1).click();const pane=page.locator('.workbench-pane').nth(n-1);
    await pane.getByRole('button',{name:'转入待发队列',exact:true}).click();assert.equal(writes.length,n-1);
    await pane.getByRole('button',{name:'确认转入队列',exact:true}).click();
    await pane.getByText('已转入待发队列 · 待发送',{exact:true}).waitFor();
    assert.equal(await pane.locator('.assistant-messages chat-message-row').count(),0);
  }
  assert.equal(writes.length,4);assert.equal(new Set(writes.map(value=>value.body.client_token)).size,4);
  for(const [index,write]of writes.entries()){assert.equal(write.sid,'pane-'+(index+1));assert.deepEqual(Object.keys(write.body),['client_token']);}
  assert.equal(await page.evaluate(()=>Object.values(fixtureReads.maximum).every(value=>value===1)),true);
  assert.equal(await page.locator('.workbench-pane:visible').evaluateAll(panes=>panes.every(pane=>{const panel=pane.getBoundingClientRect(),form=pane.querySelector('form').getBoundingClientRect();
    return form.top>=panel.top&&form.bottom<=panel.bottom;})),true,'transfer card cannot clip composer');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:'/tmp/native-fallback-workbench-'+width+'.png',fullPage:true});
  await page.evaluate(()=>{fixtureIdentity.abort();fixtureTeardown();});assert.equal(await page.locator('.workbench-view').textContent(),'');
  assert.deepEqual(errors,[]);await context.close();
}
(async()=>{
  const browser=await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL||'chrome',headless:true});
  try {await idbConcurrency(browser);for(const width of [1440,390]){await directScenario(browser,width);await workbenchScenario(browser,width);}}
  finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
