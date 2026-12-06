const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {createHash}=require('node:crypto');
const {chromium}=require(process.env.FLEET_PLAYWRIGHT_MODULE);
const origin=process.argv[2],out=process.env.FLEET_WORKBENCH_MUSE_EVIDENCE;
fs.mkdirSync(out,{recursive:true});
const sha=value=>createHash('sha256').update(value).digest('hex');
const token=letter=>'wb1_'+letter.repeat(64),ref=(kind,letter)=>({kind,id:token(letter)});
const muse=ref('muse','M'),second=ref('muse','Q'),p=ref('platform','P'),n=ref('native','N'),account=token('A');
const status={source_status:'partial',warning_codes:['upstream_pagination_unverified']};
const caps={read:true,message:true,control:true};
const event=(seq,role='assistant')=>({event_ref:'wbr_'+sha(String(seq)),sequence:String(seq),role,text:'Muse public '+seq,status:'unknown',cards:seq===120?[{type:'browser_activity',title:'Browser activity',site_host:'example.test',status:'unknown',step_count:2}]:[]});
const summary=value=>({ref:value,display_name:'Muse '+value.id.slice(-1),project_ref:null,agent_family:'muse',node_ref:null,node_display_name:null,
 activity_at:null,activity_state:'unknown',capabilities:caps,waiting_reason:null,deep_link:'/workbench?kind=muse&ref='+value.id,source_status:'partial'});
const catalog={schema_version:1,items:[summary(muse),summary(second)],next_cursor:null,refreshed_at:null,...status};
const proof=(value,protocol,body)=>{
 const {schema_version,request_id,...payload}=body;
 const input={payload,protocol,ref:value.id,request_id,schema_version:1};
 const stable=value=>Array.isArray(value)?value.map(stable):value&&typeof value==='object'?Object.fromEntries(Object.keys(value).sort().map(key=>[key,stable(value[key])])):value;
 return sha(JSON.stringify(stable(input)));
};
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true}),errors=[];
 try{for(const width of [1440,390]){
  const context=await browser.newContext({viewport:{width,height:980},reducedMotion:'reduce'}),page=await context.newPage();
  const requests=[],writes=[],receipts=new Map();let holdHistory=false,releaseHistory;
  page.on('pageerror',error=>errors.push(error.message));
  await page.route(url=>url.origin===origin&&url.pathname.startsWith('/api/'),async route=>{
   const request=route.request(),url=new URL(request.url()),body=request.postDataJSON();
   requests.push({method:request.method(),path:url.pathname,query:Object.fromEntries(url.searchParams),body});
   let value,statusCode=200;
   if(url.pathname==='/api/workbench/muse/capabilities')value={schema_version:1,enabled:true};
   else if(url.pathname==='/api/workbench/muse/accounts')value={schema_version:1,accounts:[{account_ref:account,label:'Fixture Muse'}],...status};
   else if(url.pathname==='/api/workbench/muse/catalog')value=catalog;
   else if(url.pathname==='/api/workbench/muse/catalog/refresh')value={schema_version:1,request_id_digest:sha(body.request_id),generation:1,state:'partial',catalog};
   else if(url.pathname.startsWith('/api/workbench/muse/sessions/')){
    const [,id,action]=url.pathname.match(/\/sessions\/([^/]+)\/(\w+)$/),own={kind:'muse',id};
    if(action==='open')value={schema_version:1,ref:own,capabilities:caps};
    else if(action==='history'){
     if(holdHistory)await new Promise(resolve=>releaseHistory=resolve);
     const end=url.searchParams.has('cursor')?60:120;
     value={schema_version:1,ref:own,events:Array.from({length:60},(_,i)=>event(end-59+i)),older_cursor:end===120?token('O'):null,...status};
    }else if(action==='approvals')value={schema_version:1,ref:own,items:[{approval_ref:token('R'),summary_code:'muse_permission_request',message_revision:'1',allowed_decisions:['allow_once','deny']}],...status};
    else if(action==='receipt')value=receipts.get(url.searchParams.get('token_digest'));
    else{
     const protocol={messages:'muse_send_v1',cancel:'muse_cancel_v1',decisions:'muse_decision_v1'}[action];
     assert.ok(protocol);writes.push({action,body});
     value={schema_version:1,ref:id,protocol,token_digest:sha(body.request_id),state:'confirmed',proof:{algorithm:'sha256-workbench-muse-operation-v1',digest:proof(own,protocol,body)}};
     receipts.set(value.token_digest,{...value,recovery_state:'confirmed'});
     if(action==='messages'){await route.abort('connectionfailed');return;}
    }
   }else if(url.pathname==='/api/workbench/capabilities')value={enabled:true,allowed_source_kinds:['platform','native']};
   else if(url.pathname==='/api/workbench/sessions'){
    const kind=url.searchParams.get('kind'),v=kind==='native'?n:p;
    value={items:[{ref:v,display_name:kind,project_ref:null,agent_family:kind,node_ref:null,node_display_name:null,activity_at:null,activity_state:'idle',capabilities:{read:true},waiting_reason:null,deep_link:'/workbench?kind='+kind+'&ref='+v.id,source_status:'ok'}],next_cursor:null,source_status:'ok',partial_sources:[]};
   }else if(url.pathname.endsWith('/open'))value={deep_link:url.searchParams.get('kind')==='native'?'/session/native_fixture?view=chat':'/conversation/platform_fixture'};
   else if(url.pathname==='/api/platform/v1/conversations/platform_fixture')value={ok:true,conversation:{conversation_id:'platform_fixture',title:'Platform fixture',archived_at:null,messages:[{message_id:'p1',conversation_id:'platform_fixture',role:'user',content:'Platform public',turn_sequence:1}],runs:[],history:{has_more:false,before_sequence:null}}};
   else if(url.pathname==='/api/status')value={features:{append_user_turn:true},machines:[]};
   else if(url.pathname==='/api/sessions/native_fixture')value={session:{session_id:'native_fixture',managed:true,native_title:'Native fixture',current_state:'idle',control_capability:'available',allowed_actions:['append_user_turn'],message_delivery:{available:true,reason:'node_receipt_required',mechanism:'native_session_resume'}}};
   else if(url.pathname==='/api/sessions/native_fixture/events')value={events:[{cursor:'1',sequence:1,session_id:'native_fixture',kind:'user_message',payload:{text:'Native public',message_id:'n1',is_complete:true}}],after_cursor:'0',next_cursor:'1',before_cursor:'1',has_more:false};
   else{statusCode=404;value={error:'not_found',detail:'fixture',request_id:null};}
   await route.fulfill({status:statusCode,contentType:'application/json',body:JSON.stringify(value)});
  });
  await page.goto(origin+'/__workbench_muse__');
  await page.evaluate(async()=>{
   document.body.innerHTML='<main class="console-content"><h1>Agent 工作台</h1><div id="target"></div></main>';document.body.dataset.page='workbench';
   window.FleetConfig={apiBaseUrl:'/api'};window.api=await import('/frontend/assets/api/client.js');
   const {mountWorkbench}=await import('/frontend/assets/views/workbench.js');window.identity=new AbortController();
   window.mount=()=>window.cleanup=mountWorkbench(document.querySelector('#target'),{api,account:{id:'fixture-owner'},apiOrigin:location.origin+'/api',identitySignal:identity.signal});mount();
  });
  await page.locator('.workbench-muse-directory .workbench-session-card').first().waitFor();
  assert.equal(writes.length,0,'discovery has no upstream write');
  assert.equal(requests.filter(row=>row.path.endsWith('/catalog/refresh')).length,0);
  const open=async value=>{await page.evaluate(value=>cleanup.updateRoute({kind:value.kind,ref:value.id}),value);await page.waitForFunction(()=>[...document.querySelectorAll('.workbench-pane')].every(p=>p.getAttribute('aria-busy')==='false'&&!p.querySelector('textarea').disabled));};
  for(const value of [p,muse,n,second])await open(value);
  assert.equal(await page.locator('.workbench-pane').count(),4);assert.equal(await page.locator('.workbench-pane:visible').count(),width===390?1:4);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:path.join(out,`muse-mixed-four-${width}.png`)});
  await open({kind:'muse',id:token('Z')});assert.equal(await page.locator('.workbench-pane').count(),4);
  await page.locator('.workbench-pane-tab').nth(1).click();const pane=page.locator('.workbench-pane').nth(1),input=pane.locator('textarea');
  await input.fill('  original Muse🌲\n');await pane.getByRole('button',{name:/发送窗格/}).click();
  await pane.locator('.workbench-composer-notice').filter({hasText:'回执确认'}).waitFor();assert.equal(writes.length,1);assert.equal(writes[0].body.text,'  original Muse🌲\n');
  assert.equal(requests.filter(row=>row.path.endsWith('/receipt')).length,1);
  await pane.getByRole('button',{name:'请求取消当前执行',exact:true}).click();
  await pane.locator('.workbench-composer-notice').filter({hasText:'是否停止以原会话为准'}).waitFor();assert.equal(writes.at(-1).action,'cancel');
  await pane.getByRole('button',{name:'核对待审批事项',exact:true}).click();await pane.getByRole('button',{name:'拒绝',exact:true}).waitFor();
  await pane.getByRole('button',{name:'拒绝',exact:true}).click();await pane.locator('.workbench-composer-notice').filter({hasText:'本次审批决定'}).waitFor();assert.equal(writes.at(-1).body.decision,'deny');
  await pane.getByRole('button',{name:'加载更早记录',exact:true}).click();await pane.getByRole('button',{name:'返回最新记录',exact:true}).waitFor();
  assert.equal(requests.filter(row=>row.path.endsWith('/history')&&row.query.cursor===token('O')).length,1);
  assert.ok(Number(await pane.getAttribute('data-event-count'))<=500);assert.ok(Number(await pane.getAttribute('data-buffer-bytes'))<=1048576);
  const before=writes.length;await page.evaluate(async()=>{cleanup.suspend();await cleanup.resume();});assert.equal(writes.length,before,'resume never replays write');
  await page.locator('.workbench-pane-tab').nth(1).click();await pane.getByRole('button',{name:/关闭窗格/}).click();assert.equal(writes.length,before,'close never cancels');
  holdHistory=true;await page.evaluate(value=>{window.pendingOpen=cleanup.updateRoute({kind:value.kind,ref:value.id});},{kind:'muse',id:token('Z')});
  await page.waitForTimeout(50);assert.equal(typeof releaseHistory,'function');
  await page.evaluate(()=>identity.abort());assert.equal(await page.locator('.workbench-view').textContent(),'');holdHistory=false;releaseHistory();await page.waitForTimeout(80);
  assert.equal(await page.locator('.workbench-view').textContent(),'');
  fs.writeFileSync(path.join(out,`muse-requests-${width}.json`),JSON.stringify(requests,null,2));await context.close();
 }assert.deepEqual(errors,[]);fs.writeFileSync(path.join(out,'muse-result.json'),JSON.stringify({passed:true,widths:[1440,390],errors},null,2));
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
