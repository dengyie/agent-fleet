const {chromium}=require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const [origin,scenario]=process.argv.slice(2),fixture=JSON.parse(process.env.FLEET_PROFILE_FIXTURE);
fs.mkdirSync(fixture.evidence,{recursive:true});
const navigate=(page,target)=>page.evaluate(path=>window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path}})),target);
const cookie=(context,value)=>context.addCookies([{name:'fleet_session',value,url:origin,httpOnly:true,sameSite:'Lax'}]);
const ready=async page=>{await page.locator('.agent-profiles-view').waitFor();await page.waitForFunction(()=>{const button=[...document.querySelectorAll('.agent-profiles-view button')].find(x=>x.textContent==='刷新配置与目标');return button&&!button.disabled&&document.querySelector('[name=registered_project_id]')?.options.length>1;});assert.equal(await page.locator('h1:visible').count(),1);assert.ok(await page.locator('[name=registered_project_id] option').count()>1,'registered target contracts loaded');};
const overflow=async page=>assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'no horizontal viewport overflow');
const shellGeometry=async page=>page.evaluate(()=>{
  const rect=node=>{const {left,right,top,bottom,width,height}=node.getBoundingClientRect();return {left,right,top,bottom,width,height};};
  return {width:innerWidth,bodyClass:document.body.className,expanded:document.querySelector('#navigation-toggle').getAttribute('aria-expanded'),
    margin:getComputedStyle(document.querySelector('.console-main')).marginLeft,
    sidebar:rect(document.querySelector('#sidebar')),main:rect(document.querySelector('.console-main')),content:rect(document.querySelector('.console-content'))};
});
const assertShellGeometry=async(page,label)=>{
  const value=await shellGeometry(page),detail=label+' '+JSON.stringify(value);
  assert.ok(value.main.left>=-1&&value.main.right<=value.width+1,detail+' main stays in viewport');
  assert.ok(value.content.left>=value.main.left-1&&value.content.right<=value.main.right+1,detail+' content stays in main');
  if(value.width>=768&&value.expanded==='true'){
    assert.ok(Math.abs(value.sidebar.left)<1,detail+' expanded sidebar is on screen');
    assert.ok(value.sidebar.right<=value.main.left+1,detail+' expanded sidebar must not cover main');
  }else{
    assert.equal(value.expanded,'false',detail+' mobile route drawer is closed');
    assert.ok(value.sidebar.right<=1,detail+' closed sidebar stays off screen');
    assert.ok(Math.abs(value.main.left)<1,detail+' closed sidebar returns the full canvas');
  }
  await overflow(page);return value;
};
const settleShell=page=>page.evaluate(async()=>{
  const nodes=['#sidebar','.console-main','.console-topbar','#navigation-toggle','#sidebar-backdrop'].map(selector=>document.querySelector(selector));
  await Promise.all(nodes.flatMap(node=>node.getAnimations()).map(animation=>animation.finished.catch(()=>{})));
});
async function exerciseShellGeometry(page,width){
  const evidence=[];
  evidence.push({phase:'route-resume',...await assertShellGeometry(page,'route-resume')});
  if(width>=768){
    await page.locator('#navigation-toggle').click();await settleShell(page);
    evidence.push({phase:'collapsed',...await assertShellGeometry(page,'collapsed')});
    await navigate(page,'/assistant');await page.getByLabel('给助手的任务').waitFor();
    await navigate(page,'/agent-profiles');await ready(page);
    evidence.push({phase:'collapsed-route-resume',...await assertShellGeometry(page,'collapsed-route-resume')});
    await page.reload();await ready(page);
    evidence.push({phase:'collapsed-first-mount',...await assertShellGeometry(page,'collapsed-first-mount')});
    await shot(page,'shell-collapsed',width);
    await assertShellGeometry(page,'collapsed-after-screenshot');
    await page.locator('#navigation-toggle').click();await settleShell(page);
    evidence.push({phase:'expanded',...await assertShellGeometry(page,'expanded')});
  }else{
    await page.locator('#navigation-toggle').click();await settleShell(page);
    const open=await shellGeometry(page);assert.equal(open.expanded,'true');assert.ok(Math.abs(open.sidebar.left)<1);assert.ok(Math.abs(open.main.left)<1,'mobile drawer leaves canvas geometry fixed');
    await page.locator('#navigation-toggle').click();await settleShell(page);
    evidence.push({phase:'drawer-closed',...await assertShellGeometry(page,'drawer-closed')});
  }
  // Re-entering desktop is a responsive reset, not an explicit collapse action.
  await page.setViewportSize({width:width>=768?390:1440,height:950});
  await page.waitForFunction(expected=>document.querySelector('#navigation-toggle').getAttribute('aria-expanded')===expected,width>=768?'false':'true');
  evidence.push({phase:'responsive-switch',...await assertShellGeometry(page,'responsive-switch')});
  await page.setViewportSize({width,height:950});
  await page.waitForFunction(expected=>document.querySelector('#navigation-toggle').getAttribute('aria-expanded')===expected,width>=768?'true':'false');
  evidence.push({phase:'responsive-return',...await assertShellGeometry(page,'responsive-return')});
  await navigate(page,'/assistant');await page.getByLabel('给助手的任务').waitFor();
  await navigate(page,'/agent-profiles');await ready(page);
  evidence.push({phase:'expanded-route-resume',...await assertShellGeometry(page,'expanded-route-resume')});
  fs.writeFileSync(path.join(fixture.evidence,`shell-${width}-geometry.json`),JSON.stringify(evidence,null,2));
}
const card=(page,id)=>page.locator(`[data-profile-id="${id}"]`);
const select=async(page,id)=>{await card(page,id).getByRole('button').click();await page.getByLabel('原生任务启动指令').waitFor();};
const shot=(page,name,width)=>page.screenshot({path:path.join(fixture.evidence,`${scenario}-${name}-${width}.png`),fullPage:true});
const opBody=(profile,token,instruction='Inspect metadata only')=>({kind:'launch',profileId:profile.profile_id,body:{expected_profile_revision:profile.revision,instruction,client_token:token}});

async function editor(page,context,width,writes){
  const off=await context.browser().newContext();try{const p=await off.newPage();await p.goto(fixture.off_origin+'/assistant');assert.equal((await p.request.get(fixture.off_origin+'/agent-profiles')).status(),404);assert.equal((await p.request.get(fixture.off_origin+'/api/workbench/agent-profile-capabilities')).status(),404);}finally{await off.close();}
  await page.goto(origin+'/assistant');await page.waitForFunction(()=>!document.querySelector('[data-agent-profiles-entry]').hidden);
  if(width===390)await page.locator('#navigation-toggle').click();await page.locator('#account-menu-trigger').click();
  await page.locator('[data-agent-profiles-entry]').focus();await page.keyboard.press('Enter');await ready(page);
  assert.equal(new URL(page.url()).pathname,'/agent-profiles');assert.equal((await page.request.get(origin+'/api/workbench/capabilities')).status(),404,'W2 works independently with W1 disabled');
  assert.equal(await card(page,fixture.profile.profile_id).getByText(fixture.xss,{exact:true}).count(),1);assert.equal(await page.locator('.agent-profiles-view img, .agent-profiles-view script').count(),0);assert.equal(await page.evaluate(()=>window.__profileXss),undefined);
  assert.equal(await page.locator('[name=model_profile_id], [name=command], [name=path], [name=environment]').count(),0);
  await page.getByRole('button',{name:'新建配置',exact:true}).click();const name=`Browser created ${width}`;
  await page.getByLabel('配置名称',{exact:true}).fill(name);const targetOptions=await page.locator('[name=registered_project_id] option').evaluateAll(rows=>rows.map(r=>r.value));await page.getByLabel('已登记项目',{exact:true}).selectOption(targetOptions[1]);
  await page.getByLabel('Agent 族',{exact:true}).selectOption('codex');
  await page.getByRole('button',{name:'保存配置',exact:true}).focus();await page.keyboard.press('Enter');
  await page.getByRole('button',{name:'选择配置 '+name,exact:true}).waitFor();
  assert.ok(writes.some(r=>r.pathname==='/api/workbench/agent-profiles'&&r.body.profile.display_name===name));
  await page.getByLabel('原生任务启动指令').fill('Inspect fixture\nwithout execution');await page.keyboard.press('Shift+Enter');
  const before=writes.length;await navigate(page,'/assistant');await page.getByLabel('给助手的任务').waitFor();await navigate(page,'/agent-profiles');await ready(page);assert.equal(writes.length,before,'resume never creates business work');
  await settleShell(page);await exerciseShellGeometry(page,width);await shot(page,'saved',width);await assertShellGeometry(page,'editor-after-screenshot');
}
async function agy(page,context,width,writes){
  await page.goto(origin+'/agent-profiles');await ready(page);await assertShellGeometry(page,'agy-first-mount');await select(page,fixture.agy.profile_id);
  await page.waitForFunction(()=>[...document.querySelectorAll('[name=provider_account_id] option')].some(o=>o.textContent==='Browser Google account · v7'));
  const originalPair=await page.getByLabel('AGY 账号与版本',{exact:true}).inputValue();assert.equal(originalPair,fixture.account_id+':7');
  await page.getByLabel('原生任务启动指令').fill('Inspect AGY binding only '+width);
  await page.getByRole('button',{name:'启动原生任务',exact:true}).focus();await page.keyboard.press('Enter');
  const resultLink=page.getByRole('link',{name:'任务已创建，查看对话',exact:true});await resultLink.waitFor();
  const launch=writes.filter(r=>r.pathname.endsWith('/launch')).at(-1);assert.ok(launch);assert.equal(launch.body.expected_profile_revision,1);assert.equal(launch.body.instruction,'Inspect AGY binding only '+width);
  const token=launch.body.client_token;const fetched=await page.request.get(`${origin}/api/workbench/agent-profiles/${fixture.agy.profile_id}/launch-receipts/${token}`);assert.equal(fetched.status(),200);const result=await fetched.json();assert.equal(result.task.agent_type,'agy');assert.equal(result.task.provider_account_id,fixture.account_id);assert.equal(result.profile_snapshot.provider_account_revision,7);
  assert.equal(await page.evaluate(async({id,token})=>{const api=await import('/assets/api/client.js');const result=await api.getProfileLaunchReceipt(id,token,{expectedRevision:1});return result.task.provider_account_id;},{id:fixture.agy.profile_id,token}),fixture.account_id,'real AGY public_task and receipt accepted by strict client');
  const before=writes.length;await page.reload();await ready(page);assert.equal(writes.length,before);await assertShellGeometry(page,'agy-reload');
  await select(page,fixture.agy.profile_id);await overflow(page);await shot(page,'receipt',width);await assertShellGeometry(page,'agy-after-screenshot');
}
async function recovery(page,context,width,writes){
  await page.goto(origin+'/agent-profiles');await ready(page);await select(page,fixture.profile.profile_id);
  let held,release;const caught=new Promise(resolve=>held=resolve),waiting=new Promise(resolve=>release=resolve);
  await page.route('**/api/workbench/agent-profiles/*/launch',async route=>{const response=await route.fetch();held();await waiting;await route.fulfill({status:503,json:{ok:false,error:'fixture_lost_response',detail:'',request_id:null}}).catch(()=>{});},{times:1});
  await page.getByLabel('原生任务启动指令').fill('Lost response '+width);await page.getByRole('button',{name:'启动原生任务',exact:true}).click();await caught;
  assert.equal(writes.filter(r=>r.pathname.endsWith('/launch')).length,1);release();
  await page.getByRole('link',{name:'已找回原任务，查看对话',exact:true}).waitFor();assert.equal(writes.filter(r=>r.pathname.endsWith('/launch')).length,1);
  const unknown=opBody(fixture.profile,'unknown-'+width,'Original frozen '+width);
  await page.evaluate(async({accountId,operation})=>{const {createProfileJournal}=await import('/assets/views/agent-profiles/journal.js');const j=createProfileJournal({apiOrigin:'/api',accountId});await j.saveOperation(operation);},{accountId:fixture.admin_id,operation:unknown});
  const before=writes.length;await page.reload();await ready(page);await page.getByText('启动任务 · 未找到原回执',{exact:true}).waitFor();
  await navigate(page,'/assistant');await page.getByLabel('给助手的任务').waitFor();await navigate(page,'/agent-profiles');await ready(page);await page.evaluate(()=>window.dispatchEvent(new Event('online')));await page.waitForTimeout(100);assert.equal(writes.length,before,'mount, reload, resume and online are receipt GET only');
  await page.getByRole('button',{name:'重试原请求',exact:true}).click();await page.getByRole('link',{name:'任务已创建，查看对话',exact:true}).waitFor();
  assert.deepEqual(writes.at(-1).body,unknown.body,'explicit retry retains the exact original body and token');
  await overflow(page);await shot(page,'recovered',width);
}
async function identity(page,context,width,writes){
  await page.goto(origin+'/agent-profiles');await ready(page);await select(page,fixture.profile.profile_id);await page.getByLabel('原生任务启动指令').fill('A visible private draft');
  const before=writes.length;await navigate(page,'/assistant');await page.getByLabel('给助手的任务').waitFor();
  for(const path of ['/usage','/monitoring','/plugins','/assistant?view=sessions','/settings/appearance'])await navigate(page,path);
  await cookie(context,fixture.other_token);const time=await page.evaluate(()=>performance.timeOrigin);await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));await page.waitForFunction(t=>performance.timeOrigin!==t,time);
  await page.goto(origin+'/agent-profiles');await ready(page);assert.equal(await page.getByText('Other admin private profile',{exact:true}).count(),1);assert.equal(await page.getByText(fixture.xss,{exact:true}).count(),0);assert.equal(writes.length,before);
  const record=await page.evaluate(async accountId=>{const {createProfileJournal}=await import('/assets/views/agent-profiles/journal.js');return createProfileJournal({apiOrigin:'/api',accountId}).read();},fixture.admin_id);assert.deepEqual(record.drafts,{});assert.deepEqual(record.operations,[]);
  await cookie(context,fixture.user_token);assert.equal((await page.request.get(origin+'/api/workbench/agent-profile-capabilities')).status(),403);assert.equal((await page.request.get(origin+'/api/workbench/agent-profiles')).status(),403);
  await overflow(page);await shot(page,'owner-isolation',width);
}
async function journal(page,context,width,writes){
  await page.goto(origin+'/config.js');const result=await page.evaluate(async({accountId,id,width})=>{
    const {createProfileJournal,clearProfileJournalAccount}=await import('/assets/views/agent-profiles/journal.js');const opts={apiOrigin:'/api',accountId:accountId+'-journal-'+width};
    const first=createProfileJournal(opts),peer=createProfileJournal(opts);await first.setDraft(id,'old private');await peer.read();
    const cleared=await first.clearAccount(),stale=await peer.setDraft(id,'stale rewrite');const next=createProfileJournal(opts);await next.setDraft(id,'fresh lifetime');await peer.clearAccount();const fresh=await next.read();
    const foreign=createProfileJournal({...opts,apiOrigin:'/other-api'});await foreign.setDraft(id,'foreign scope');await clearProfileJournalAccount(opts);const scoped=await foreign.read();
    const broken={...opts,accountId:opts.accountId+'-failed'};await createProfileJournal(broken).setDraft(id,'failed-clear private');
    const native=IDBDatabase.prototype.transaction;let failed;try{IDBDatabase.prototype.transaction=function(){throw new DOMException('unavailable','InvalidStateError');};failed=await clearProfileJournalAccount(broken);}finally{IDBDatabase.prototype.transaction=native;}
    return {cleared,stale,fresh,scoped,failed,broken};
  },{accountId:fixture.admin_id,id:fixture.profile.profile_id,width});
  assert.equal(result.cleared,true);assert.equal(result.stale,false);assert.equal(result.fresh.drafts[fixture.profile.profile_id],'fresh lifetime');assert.equal(result.scoped.drafts[fixture.profile.profile_id],'foreign scope');assert.equal(result.failed,false);
  await page.reload();const after=await page.evaluate(async options=>{const {createProfileJournal}=await import('/assets/views/agent-profiles/journal.js');return createProfileJournal(options).read();},result.broken);assert.deepEqual(after.drafts,{});assert.equal(after.durable,false);
  const peer=await context.newPage();await peer.goto(origin+'/config.js');
  await page.evaluate(async({accountId,id})=>{const {createProfileJournal}=await import('/assets/views/agent-profiles/journal.js');const options={apiOrigin:'/api',accountId:accountId+'-cross-tab'};window.oldProfileJournal=createProfileJournal(options);await oldProfileJournal.setDraft(id,'old tab private instruction');},{accountId:fixture.admin_id,id:fixture.profile.profile_id});
  await peer.evaluate(async accountId=>{const {clearProfileJournalAccount}=await import('/assets/views/agent-profiles/journal.js');await clearProfileJournalAccount({apiOrigin:'/api',accountId:accountId+'-cross-tab'});},fixture.admin_id);
  const stale=await page.evaluate(async id=>({accepted:await oldProfileJournal.setDraft(id,'late old tab rewrite'),record:await oldProfileJournal.read()}),fixture.profile.profile_id);assert.equal(stale.accepted,false);assert.deepEqual(stale.record.drafts,{});
  await page.reload();const cross=await page.evaluate(async({accountId,id})=>{const {createProfileJournal}=await import('/assets/views/agent-profiles/journal.js');const journal=createProfileJournal({apiOrigin:'/api',accountId:accountId+'-cross-tab'});return {record:await journal.read(),saved:await journal.setDraft(id,'fresh ordinary reload')};},{accountId:fixture.admin_id,id:fixture.profile.profile_id});assert.deepEqual(cross.record.drafts,{});assert.equal(cross.record.durable,true);assert.equal(cross.saved,true);
  await page.reload();assert.equal(await page.evaluate(async({accountId,id})=>{const {createProfileJournal}=await import('/assets/views/agent-profiles/journal.js');return (await createProfileJournal({apiOrigin:'/api',accountId:accountId+'-cross-tab'}).read()).drafts[id];},{accountId:fixture.admin_id,id:fixture.profile.profile_id}),'fresh ordinary reload');
  await peer.goto(origin+'/config.js');
  await page.evaluate(async({accountId,id})=>{const {createProfileJournal,clearProfileJournalAccount}=await import('/assets/views/agent-profiles/journal.js');const options={apiOrigin:'/api',accountId:accountId+'-race'};await createProfileJournal(options).setDraft(id,'old');let notify;const held=new Promise(r=>notify=r);const delayed={open(...args){const req=indexedDB.open(...args),proxy={get result(){return req.result;}};req.onupgradeneeded=e=>proxy.onupgradeneeded?.(e);req.onerror=e=>proxy.onerror?.(e);req.onblocked=e=>proxy.onblocked?.(e);req.onsuccess=()=>{window.releaseOld=()=>proxy.onsuccess?.();notify();};return proxy;}};window.oldClear=clearProfileJournalAccount({...options,indexedDB:delayed});await held;},{accountId:fixture.admin_id,id:fixture.profile.profile_id});
  const newer=await peer.evaluate(async({accountId,id})=>{const {createProfileJournal,clearProfileJournalAccount}=await import('/assets/views/agent-profiles/journal.js');const options={apiOrigin:'/api',accountId:accountId+'-race'};const result=await clearProfileJournalAccount(options);window.newJournal=createProfileJournal(options);await newJournal.setDraft(id,'new authorized');return result;},{accountId:fixture.admin_id,id:fixture.profile.profile_id});
  const older=await page.evaluate(async()=>{releaseOld();return oldClear;});assert.equal(newer,true);assert.equal(older,false);assert.equal((await peer.evaluate(()=>newJournal.read())).drafts[fixture.profile.profile_id],'new authorized');await peer.close();assert.equal(writes.length,0);
}
(async()=>{const browser=await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL||'chrome',headless:true});try{for(const width of [1440,390]){const context=await browser.newContext({viewport:{width,height:950}}),page=await context.newPage();page.setDefaultTimeout(15000);const errors=[],writes=[],reads=[];page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>{const u=new URL(r.url());if(!u.pathname.startsWith('/api/'))return;const row={method:r.method(),pathname:u.pathname,body:r.postDataJSON?.()};if(r.method()==='POST')writes.push(row);else reads.push(row);});await cookie(context,fixture.admin_token);try{await ({editor,agy,recovery,identity,journal}[scenario])(page,context,width,writes);assert.deepEqual(errors,[]);fs.writeFileSync(path.join(fixture.evidence,`${scenario}-${width}-requests.json`),JSON.stringify({width,errors,writes,reads},null,2));}catch(error){await page.screenshot({path:path.join(fixture.evidence,`${scenario}-failed-${width}.png`),fullPage:true}).catch(()=>{});console.error(JSON.stringify({errors,writes,text:await page.locator('body').innerText(),overflow:await page.evaluate(()=>[...document.querySelectorAll('body *')].filter(x=>x.getBoundingClientRect().right>innerWidth+1).slice(-15).map(x=>({tag:x.tagName,cls:x.className,right:x.getBoundingClientRect().right,width:x.getBoundingClientRect().width})))},null,2));throw error;}finally{await context.close();}}console.log(JSON.stringify({ok:true,scenario,boundary:'Real Chrome/account/profile/provider/task stores; metadata only, no native runner or model'}));}finally{await browser.close();}})().catch(e=>{console.error(e);process.exitCode=1;});
