const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.FLEET_PLAYWRIGHT_MODULE);
const [origin,scenario]=process.argv.slice(2),out=process.env.FLEET_WORKBENCH_PANES_EVIDENCE;
fs.mkdirSync(out,{recursive:true});
const ref=n=>({kind:n%2?'platform':'native',id:'wb1_'+String(n).padStart(64,'A')});
const pane=page=>page.locator('.workbench-pane');
const waitReady=async(page,n)=>{
  await page.waitForFunction(n=>document.querySelectorAll('.workbench-pane').length===n&&
    [...document.querySelectorAll('.workbench-pane')].every(p=>p.getAttribute('aria-busy')==='false'&&!p.querySelector('textarea').disabled),n);
};
async function boot(page,{account='account-a',initial=null,nativeOnly=false,queueEnabled=false}={}){
  await page.goto(origin+'/__workbench_panes__');
  await page.evaluate(async({account,initial,nativeOnly,queueEnabled})=>{
    document.body.innerHTML='<main class="console-content"><h1>Agent 工作台</h1><div id="test-target"></div></main>';
    document.body.dataset.page='workbench';
    window.FleetConfig={apiBaseUrl:'/api'};
    const {mountWorkbench}=await import('/frontend/assets/views/workbench.js');
    const {clearWorkbenchJournalAccount}=await import('/frontend/assets/views/workbench/journal.js');
    window.ref=n=>({kind:n%2?'platform':'native',id:'wb1_'+String(n).padStart(64,'A')});
    window.stats={opens:[],reads:[],posts:[]};window.seq=0;window.failSend=false;window.holdRead=false;window.releaseRead=null;window.holdOpen=false;window.releaseOpen=null;window.busy=queueEnabled;
    const item=n=>({ref:ref(n),display_name:'Conversation '+n,source_status:'ok',agent_family:n%2?'platform':'codex',
      activity_state:'idle',deep_link:'/workbench?kind='+ref(n).kind+'&ref='+ref(n).id,capabilities:{read:true}});
    const event=(n,id='raw-native-2')=>({cursor:String(n),sequence:n,session_id:id,kind:'user_message',stream_id:'stream',payload:{text:'Record '+n+' '+('history line '.repeat(8)),content_mode:'snapshot',is_complete:true,message_id:'message-'+n}});
    window.api={
      async getWorkbenchCapabilities(){return {enabled:true,allowed_source_kinds:['platform','native']};},
      async listWorkbenchSessions({kind}){return {items:[1,2,3,4,5,6].filter(n=>ref(n).kind===kind).map(item),next_cursor:null,source_status:'ok',partial_sources:[]};},
      async openWorkbenchPane(value){stats.opens.push({...value});if(window.holdOpen)await new Promise(resolve=>{window.releaseOpen=resolve;});const n=Number(value.id.slice(-1));return {ref:value,kind:value.kind,sourceId:'raw-'+value.kind+'-'+n,deepLink:value.kind==='native'?'/session/raw-native-'+n+'?view=chat':'/conversation/raw-platform-'+n};},
      async readWorkbenchPlatformPane(handle,options={}){
        stats.reads.push({kind:'platform',id:handle.sourceId,summary:!!options.summary,before:options.beforeSequence});
        if(window.holdRead)await new Promise(resolve=>{window.releaseRead=resolve;});
        const n=Number(handle.sourceId.slice(-1));const end=options.beforeSequence?Number(options.beforeSequence)-1:200;
        return {title:'Platform '+n,state:'idle',canSend:true,events:options.summary?[]:Array.from({length:40},(_,i)=>event(end-39+i,handle.sourceId)),history:{hasMore:end>40,before:String(end-39)}};
      },
      async getStatus(){return {features:{append_user_turn:true}};},
      async getSession(id){stats.reads.push({kind:'native',id,summary:true});return {session:{session_id:id,managed:true,native_title:'Native '+id.slice(-1),current_state:window.busy?'running':'idle',control_capability:'available',allowed_actions:['append_user_turn'],message_delivery:{available:!window.busy,reason:window.busy?'session_busy':'node_receipt_required'},...(queueEnabled?{input_capabilities:{queue:{supported:true,available:true,schema_version:1}}}:{})}};},
      async getSessionEvents(id,options={}){
        stats.reads.push({kind:'native',id,summary:false,options:{...options,signal:undefined}});
        if(window.holdRead)await new Promise(resolve=>{window.releaseRead=resolve;});
        let end=options.beforeCursor?Number(options.beforeCursor)-1:options.afterCursor?Number(options.afterCursor)+40:200;
        const events=Array.from({length:40},(_,i)=>event(end-39+i,id));
        return {events,next_cursor:String(end),before_cursor:String(end-39),has_more:end>40};
      },
      async submitWorkbenchPane(handle,operation){stats.posts.push(JSON.parse(JSON.stringify(operation)));if(window.failSend)throw {status:0,code:'network_error'};return {accepted:true};},
    };
    window.identity=new AbortController();window.clearAccount=()=>clearWorkbenchJournalAccount({apiOrigin:location.origin+'/api',accountId:account});
    window.mount=({nextAccount=account,nextRef=initial}={})=>{
      window.cleanup=mountWorkbench(document.querySelector('#test-target'),{api,account:{id:nextAccount},apiOrigin:location.origin+'/api',identitySignal:identity.signal,
        kind:nextRef?ref(nextRef).kind:nativeOnly?'native':'platform',ref:nextRef?ref(nextRef).id:null,onFilterChange:filters=>window.lastRoute=filters});
    };
    mount();
  },{account,initial,nativeOnly,queueEnabled});
  await page.locator('.workbench-session-card').first().waitFor();
}
async function open(page,n){
  await page.evaluate(async n=>{await cleanup.updateRoute({page:'workbench',...{kind:ref(n).kind,ref:ref(n).id}});},n);
}
async function snapshot(page,name,width){
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'no horizontal viewport overflow');
  await page.screenshot({path:path.join(out,`${scenario}-${name}-${width}.png`),fullPage:false});
}
async function layout(page,context,width){
  await boot(page);for(let n=1;n<=4;n++)await open(page,n);await waitReady(page,4);
  assert.equal(await page.locator('.workbench-pane:visible').count(),width===390?1:4);
  assert.equal(await page.locator('h1:visible').count(),1);
  for(let n=1;n<=4;n++){
    await page.locator('.workbench-pane-tab').nth(n-1).click();
    const input=pane(page).nth(n-1).locator('textarea');await input.fill('Independent draft '+n);await input.dispatchEvent('input');
  }
  await page.waitForTimeout(160);
  const tabs=page.locator('.workbench-pane-tab');await tabs.last().focus();await page.keyboard.press('Home');
  assert.equal(await tabs.first().getAttribute('aria-pressed'),'true');
  assert.equal(await tabs.first().evaluate(node=>node===document.activeElement),true);
  await page.keyboard.press('ArrowRight');assert.equal(await tabs.nth(1).getAttribute('aria-pressed'),'true');
  await snapshot(page,'four-panes',width);
  await page.locator('.workbench-pane-tab').nth(1).click();
  const thread=pane(page).nth(1).locator('[data-chat-scroll]');
  await thread.evaluate(node=>{node.scrollTop=160;node.dispatchEvent(new Event('scroll'));});
  await page.waitForTimeout(230);
  const oldPosition=await thread.evaluate(node=>node.scrollTop);
  assert.ok(oldPosition>0);
  const data=await page.evaluate(()=>new Promise((resolve,reject)=>{const r=indexedDB.open('fleet-workbench-v1',1);r.onsuccess=async()=>{const db=r.result,answer={};for(const store of db.objectStoreNames)answer[store]=await new Promise(done=>{const q=db.transaction(store).objectStore(store).getAll();q.onsuccess=()=>done(q.result);});db.close();resolve(answer);};r.onerror=()=>reject(r.error);}));
  assert.equal(data.pane_layouts.length,1,'all refs share one account layout');assert.equal(data.pane_layouts[0].refs.length,4);
  assert.equal(JSON.stringify(data).includes('raw-native'),false);assert.equal(JSON.stringify(data).includes('raw-platform'),false);
  await page.evaluate(()=>cleanup());
  await page.evaluate(()=>mount({nextRef:3}));await waitReady(page,4);
  assert.deepEqual(await pane(page).locator('textarea').evaluateAll(nodes=>nodes.map(n=>n.value)),['Independent draft 1','Independent draft 2','Independent draft 3','Independent draft 4']);
  await page.locator('.workbench-pane-tab').nth(1).click();
  await page.waitForTimeout(50);
  assert.ok(await pane(page).nth(1).getByRole('button',{name:'返回最新记录',exact:true}).isVisible(),'reading position reload uses one bounded history page');
  const restoredPosition=await pane(page).nth(1).locator('[data-chat-scroll]').evaluate(node=>({top:node.scrollTop,height:node.clientHeight,total:node.scrollHeight,first:node.querySelector('[data-cursor]')?.dataset.cursor,last:[...node.querySelectorAll('[data-cursor]')].at(-1)?.dataset.cursor}));
  const savedPosition=data.read_positions.find(record=>record.ref.id===ref(2).id).position;
  const restoredAnchor=await pane(page).nth(1).locator('[data-chat-scroll]').evaluate((node,saved)=>{
    const row=[...node.querySelectorAll('[data-cursor]')].find(row=>row.dataset.cursor===saved.cursor);
    return row?node.scrollTop-row.offsetTop:null;
  },savedPosition);
  assert.ok(restoredAnchor!==null&&Math.abs(restoredAnchor-savedPosition.offset)<=2,'restored visible pane returns to saved reading offset '+JSON.stringify({width,oldPosition,restoredPosition,savedPosition,restoredAnchor}));
  const historyBefore=await page.evaluate(()=>stats.reads.filter(r=>r.kind==='native'&&!r.summary).length);
  await pane(page).nth(1).locator('[data-chat-scroll]').evaluate(node=>{node.scrollTop=0;node.dispatchEvent(new Event('scroll'));});
  await pane(page).nth(1).getByRole('button',{name:'加载更早记录',exact:true}).click();await page.waitForTimeout(50);
  const historyAfter=await page.evaluate(()=>stats.reads.filter(r=>r.kind==='native'&&!r.summary).length);
  assert.equal(historyAfter-historyBefore,1,'one explicit older action reads one page');
  assert.ok(await pane(page).nth(1).getAttribute('data-event-count')<=500);
  const before=await page.evaluate(()=>stats.opens.length);await open(page,5);assert.equal(await pane(page).count(),4);assert.equal(await page.evaluate(()=>stats.opens.length),before);
  await page.locator('.workbench-pane-tab').first().click();await pane(page).first().getByRole('button',{name:/关闭窗格/}).click();
  await page.waitForFunction(()=>document.querySelectorAll('.workbench-pane').length===3);
  assert.equal(await page.evaluate(()=>stats.posts.length),0,'closing never cancels business');
  await page.waitForTimeout(80);
  await page.evaluate(()=>{cleanup();mount({nextRef:null});});await waitReady(page,3);
  assert.equal(await page.locator('.workbench-pane:visible').count(),width===390?1:3);
  await snapshot(page,'restored-layout',width);
}
async function lifecycle(page,context,width){
  await boot(page,{initial:1});await waitReady(page,1);await pane(page).locator('textarea').fill('Sensitive account draft');
  await page.waitForTimeout(80);
  await page.evaluate(()=>{cleanup.suspend();holdOpen=true;window.resuming=cleanup.resume();});
  await page.waitForFunction(()=>typeof releaseOpen==='function');
  assert.equal(await pane(page).locator('textarea').inputValue(),'','cached draft stays hidden until source authorization returns');
  assert.equal(await pane(page).locator('.assistant-messages').textContent(),'','cached transcript stays hidden while source is reopened');
  await page.evaluate(async()=>{holdOpen=false;releaseOpen();await resuming;});await waitReady(page,1);
  assert.equal(await pane(page).locator('textarea').inputValue(),'Sensitive account draft');
  await page.evaluate(()=>{window.holdRead=true;cleanup.updateRoute({kind:ref(2).kind,ref:ref(2).id});});
  await page.waitForFunction(()=>typeof releaseRead==='function');
  await page.evaluate(()=>{cleanup.suspend();document.querySelector('.workbench-view').hidden=true;});
  const before=await page.evaluate(()=>stats.reads.length);await page.evaluate(()=>{holdRead=false;releaseRead();});await page.waitForTimeout(70);
  assert.equal(await page.evaluate(()=>stats.reads.length),before,'late detached read does not resume polling');
  await page.evaluate(async()=>{document.querySelector('.workbench-view').hidden=false;await cleanup.resume();});await waitReady(page,2);
  assert.equal(await pane(page).first().locator('textarea').inputValue(),'Sensitive account draft');
  await context.setOffline(true);await page.waitForTimeout(50);const stopped=await page.evaluate(()=>stats.reads.length);
  await page.waitForTimeout(80);assert.equal(await page.evaluate(()=>stats.reads.length),stopped);
  await context.setOffline(false);await page.waitForTimeout(120);
  // A source transport that ignores abort cannot republish after identity revoke.
  await page.evaluate(()=>{window.releaseRead=null;window.holdRead=true;cleanup.updateRoute({kind:ref(3).kind,ref:ref(3).id});});
  await page.waitForFunction(()=>typeof releaseRead==='function');
  await page.evaluate(()=>{identity.abort();window.revokeImmediate=document.querySelector('.workbench-view').textContent;});
  assert.equal(await page.evaluate(()=>revokeImmediate),'');
  await page.evaluate(()=>{holdRead=false;releaseRead();});await page.waitForTimeout(80);
  assert.equal(await page.locator('.workbench-view').textContent(),'');
  await page.evaluate(async()=>{await clearAccount();cleanup();identity=new AbortController();mount({nextAccount:'account-b',nextRef:1});});await waitReady(page,1);
  assert.equal(await pane(page).locator('textarea').inputValue(),'');
  await snapshot(page,'switched-account',width);
}
async function unknown(page,context,width){
  await boot(page,{initial:2});await waitReady(page,1);await page.evaluate(()=>{failSend=true;});
  const input=pane(page).locator('textarea');await input.fill('Original frozen send');
  await pane(page).getByRole('button',{name:/发送窗格/}).click();
  await page.getByText('原提交结果未知 · 暂不支持查证',{exact:true}).waitFor();
  const original=await page.evaluate(()=>stats.posts[0]);assert.equal(original.payload.text,'Original frozen send');
  await input.fill('Later independent draft');await page.waitForTimeout(70);
  assert.equal(await pane(page).getByRole('button',{name:/发送窗格/}).isDisabled(),true);
  await page.evaluate(()=>{cleanup();mount({nextRef:2});});await waitReady(page,1);
  await page.getByText('原提交结果未知 · 暂不支持查证',{exact:true}).waitFor();
  assert.equal(await pane(page).locator('textarea').inputValue(),'Later independent draft');
  assert.equal(await page.evaluate(()=>stats.posts.length),1,'reload/restore cannot POST recovery');
  await page.evaluate(async()=>{cleanup.suspend();await cleanup.resume();});await waitReady(page,1);
  assert.equal(await page.evaluate(()=>stats.posts.length),1);
  const details=pane(page).locator('.workbench-pending-card');await details.locator('summary').click();
  assert.equal(await details.locator('p').textContent(),'此操作尚无可验证的只读回执。原消息与原标识已保留，重载和恢复不会重新提交。');
  assert.equal(await details.locator('pre').textContent(),'Original frozen send');
  await snapshot(page,'unsupported-receipt',width);
}
async function stream(page,context,width){
  await boot(page);
  const result=await page.evaluate(async()=>{
    cleanup();const {createWorkbenchPaneController}=await import('/frontend/assets/views/workbench/panes.js');
    const clock={now:0,jobs:new Map(),id:0},realSet=setTimeout,realClear=clearTimeout,realNow=Date.now;
    window.setTimeout=(fn,delay=0)=>{const id=++clock.id;clock.jobs.set(id,{fn,at:clock.now+delay});return id;};
    window.clearTimeout=id=>clock.jobs.delete(id);Date.now=()=>1796169600000+clock.now;
    const counters={transcript:0,summary:0,opens:0,post:0},values=new Map();
    const api={async openWorkbenchPane(ref){counters.opens++;return {ref,kind:'native',sourceId:ref.id,deepLink:'/session/temporary?view=chat'};},
      async getStatus(){return {features:{append_user_turn:false}};},
      async getSession(id){counters.summary++;return {session:{session_id:id,managed:true,current_state:'running',control_capability:'unavailable',allowed_actions:[]}};},
      async getSessionEvents(id,options){counters.transcript++;const end=(values.get(id)||0)+40;values.set(id,end);const events=Array.from({length:40},(_,i)=>({cursor:String(end-39+i),sequence:end-39+i,session_id:id,kind:'user_message',payload:{text:'stream '+(end-39+i),message_id:'m-'+(end-39+i),is_complete:true}}));return {events,next_cursor:String(end),before_cursor:String(end-39),has_more:true};},
      async submitWorkbenchPane(){counters.post++;}};
    const controller=createWorkbenchPaneController({api,apiOrigin:location.origin+'/api',account:{id:null},journalOptions:{indexedDB:null,storage:null}});
    const refs=[2,4,6,8].map(n=>({kind:'native',id:'wb1_'+String(n).padStart(64,'N')}));
    try {
      await controller.bootstrap(refs[0]);for(const r of refs)await controller.open(r);
      for(let elapsed=0;elapsed<=600000;elapsed+=1000){
        clock.now=elapsed;
        for(let pass=0;pass<10;pass++){
          const due=[...clock.jobs].filter(([,job])=>job.at<=clock.now);if(!due.length)break;
          for(const [id,job]of due){clock.jobs.delete(id);job.fn();}
          for(let turn=0;turn<50;turn++)await Promise.resolve();
        }
      }
      const state=controller.getState();return {elapsed:clock.now,counters,eventCounts:state.panes.map(p=>p.events.length),bytes:state.panes.map(p=>p.bytes),timers:clock.jobs.size,rawCounts:[...values.values()]};
    } finally {controller.dispose();window.setTimeout=realSet;window.clearTimeout=realClear;Date.now=realNow;}
  });
  assert.equal(result.elapsed,600000);assert.equal(result.counters.opens,4);assert.equal(result.counters.post,0);
  assert.ok(result.eventCounts.every(n=>n<=500));assert.ok(result.bytes.every(n=>n<=1048576));assert.ok(result.eventCounts.some(n=>n===500));
  assert.ok(result.counters.transcript<180,'only one 4-second transcript poller plus four initial pages');
  assert.ok(result.timers<=2,'one active + one slow summary scheduler');
  fs.writeFileSync(path.join(out,`${scenario}-ten-minute-${width}.json`),JSON.stringify(result,null,2));
}
async function queue(page,context,width){
  await boot(page,{initial:2,queueEnabled:true});await waitReady(page,1);
  const mode=pane(page).locator('select[aria-label^="窗格"]'),input=pane(page).locator('textarea'),send=pane(page).getByRole('button',{name:/发送窗格/});
  await input.fill('Explicit queued next turn');assert.equal(await send.isDisabled(),true,'busy direct-message mode stays disabled');
  await mode.selectOption('queue');await page.waitForFunction(()=>!document.querySelector('.workbench-pane button[aria-label^="发送窗格"]').disabled);
  await send.click();await page.waitForFunction(()=>window.stats.posts.length===1&&!document.querySelector('.workbench-pane textarea').value);
  const operation=await page.evaluate(()=>stats.posts[0]);
  assert.equal(operation.protocol,'native_queue_submission');assert.equal(operation.payload.text,'Explicit queued next turn');
  assert.match(await pane(page).locator('.workbench-composer-notice').textContent(),/待发队列/);
  await input.fill('Separate later draft');await page.waitForTimeout(60);
  await snapshot(page,'queue',width);
  await page.evaluate(()=>{cleanup();mount({nextRef:2});});await waitReady(page,1);
  assert.equal(await input.inputValue(),'Separate later draft');assert.equal(await page.evaluate(()=>stats.posts.length),1,'remount never replays queue submission');
  await page.evaluate(async()=>{cleanup.suspend();await cleanup.resume();});await waitReady(page,1);
  assert.equal(await page.evaluate(()=>stats.posts.length),1,'resume never replays queue submission');
}
async function http(page,context,width){
  const requests=[];let malformed=false,archived=false;
  await page.route(url=>url.origin===origin&&url.pathname.startsWith('/api/'),async route=>{
    const request=route.request(),url=new URL(request.url()),body=request.postDataJSON();
    requests.push({method:request.method(),path:url.pathname,query:Object.fromEntries(url.searchParams),body});
    const platformId='conv_http',nativeId='native_http';let value,status=200;
    if(url.pathname.endsWith('/open'))value={deep_link:url.searchParams.get('kind')==='native'?'/session/'+nativeId+'?view=chat':'/conversation/'+platformId};
    else if(url.pathname==='/api/status')value={features:{append_user_turn:true},machines:[]};
    else if(url.pathname==='/api/platform/v1/conversations/'+platformId&&request.method()==='GET'){
      const user={message_id:'message_http',conversation_id:malformed?'confused-conversation':platformId,role:'user',content:'User text',turn_sequence:1};
      value={ok:true,conversation:{conversation_id:platformId,title:'HTTP platform',archived_at:archived?1:null,
        messages:[user],runs:[{run_id:'run_http',conversation_id:platformId,trigger_message_id:user.message_id,state:'running',result_text:'Partial response'}],history:{has_more:false,before_sequence:null}}};
    }else if(url.pathname==='/api/sessions/'+nativeId&&request.method()==='GET')value={session:{session_id:nativeId,managed:true,current_state:'idle',control_capability:'available',allowed_actions:['append_user_turn'],message_delivery:{available:true,reason:'node_receipt_required',mechanism:'native_session_resume'}}};
    else if(url.pathname==='/api/sessions/'+nativeId+'/events')value={events:[{cursor:'1',sequence:1,session_id:nativeId,kind:'user_message',payload:{text:'Native HTTP',message_id:'native_message',is_complete:true}}],after_cursor:'0',next_cursor:'1',before_cursor:'1',has_more:false};
    else if(url.pathname==='/api/sessions/'+nativeId+'/messages'&&request.method()==='POST')value={ok:true,session_id:nativeId,command_id:'cmd_http',action:'append_user_turn',status:'queued'};
    else if(url.pathname==='/api/platform/v1/conversations/'+platformId+'/turns'&&request.method()==='POST')value={ok:true,conversation_id:platformId,message_id:'message_sent',message:{message_id:'message_sent',client_token:body.client_token,content:body.text},run:{run_id:'run_sent',conversation_id:platformId,trigger_message_id:'message_sent'}};
    else{status=404;value={ok:false,error:'not_found',detail:'No such route',request_id:null};}
    await route.fulfill({status,contentType:'application/json',body:JSON.stringify(value)});
  });
  await page.goto(origin+'/__workbench_panes__');
  const result=await page.evaluate(async()=>{
    window.FleetConfig={apiBaseUrl:'/api'};
    const api=await import('/frontend/assets/api/client.js'),{createWorkbenchSourceReader}=await import('/frontend/assets/views/workbench/reader.js');
    const refs=[{kind:'platform',id:'wb1_'+'P'.repeat(64)},{kind:'native',id:'wb1_'+'N'.repeat(64)}];
    const handles=await Promise.all(refs.map(ref=>api.openWorkbenchPane(ref)));
    window.httpAPI=api;window.httpHandle=handles[0];
    const p=await api.readWorkbenchPlatformPane(handles[0]);
    const n=await createWorkbenchSourceReader(api,handles[1]).read();
    const rejectedHandle=await api.readWorkbenchPlatformPane({...handles[0]}).then(()=>false,()=>true);
    for(let i=0;i<handles.length;i++)await api.submitWorkbenchPane(handles[i],{ref:refs[i],protocol:i?'native_message':'platform_turn',payload:{text:i?'Native exact payload':'Platform exact payload',client_token:i?'native-original':'platform-original'}});
    return {p,n,rejectedHandle};
  });
  assert.equal(result.p.events.length,2);assert.equal(result.p.events[1].payload.text,'Partial response');
  assert.equal(result.n.events.length,1);assert.equal(result.n.canSend,true);assert.equal(result.rejectedHandle,true);
  const posts=requests.filter(r=>r.method==='POST');assert.equal(posts.length,2);
  assert.deepEqual(posts.map(r=>r.body),[{text:'Platform exact payload',client_token:'platform-original'},{text:'Native exact payload',client_token:'native-original'}]);
  assert.deepEqual(posts.map(r=>r.path),['/api/platform/v1/conversations/conv_http/turns','/api/sessions/native_http/messages']);
  assert.ok(requests.some(r=>r.query.limit==='50'&&r.path.includes('/conversations/')));
  assert.ok(requests.some(r=>r.query.limit==='100'&&r.query.tail==='1'&&r.path.endsWith('/events')));
  archived=true;assert.equal(await page.evaluate(async()=>(await httpAPI.readWorkbenchPlatformPane(httpHandle)).canSend),false);
  malformed=true;assert.equal(await page.evaluate(()=>httpAPI.readWorkbenchPlatformPane(httpHandle).then(()=>false,()=>true)),true,'confused source DTO rejected at HTTP boundary');
  fs.writeFileSync(path.join(out,`${scenario}-requests-${width}.json`),JSON.stringify(requests,null,2));
}
(async()=>{
  const browser=await chromium.launch({channel:'chrome',headless:true});
  const errors=[];
  try{for(const width of [1440,390]){
    const context=await browser.newContext({viewport:{width,height:980},reducedMotion:'reduce'}),page=await context.newPage();
    page.on('pageerror',error=>errors.push(error.message));
    await({layout,lifecycle,unknown,stream,http,queue}[scenario])(page,context,width);
    await page.evaluate(()=>window.cleanup?.());await context.close();
  }assert.deepEqual(errors,[]);fs.writeFileSync(path.join(out,`${scenario}-result.json`),JSON.stringify({scenario,widths:[1440,390],errors,passed:true},null,2));
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
