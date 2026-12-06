const {chromium}=require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const [origin,scenario]=process.argv.slice(2);
const fixture=JSON.parse(process.env.FLEET_WORKBENCH_FIXTURE);
const output=fixture.evidence;
fs.mkdirSync(output,{recursive:true});
const tick=page=>page.waitForTimeout(70);
const navigate=(page,path)=>page.evaluate(path=>window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path}})),path);
const directory=page=>page.locator('.workbench-directory');
const cards=page=>directory(page).locator('.workbench-session-card');
const ready=async(page,count)=>{
  await directory(page).waitFor();
  await page.waitForFunction(count=>document.querySelectorAll('.workbench-directory .workbench-session-card').length===count,count);
  await page.waitForFunction(()=>{const input=document.querySelector('[aria-label="工作台会话来源"]');return input&&!input.disabled;});
  assert.equal(await page.locator('h1:visible').count(),1,'workbench has one visible main heading owned by the shell');
  assert.equal(await page.getByRole('heading',{level:1,name:'Agent 工作台',exact:true}).count(),1);
  assert.equal(await page.getByText('按来源查看会话摘要，打开时重新核对访问权限。',{exact:true}).count(),1,'shell description is shown once');
};
const overflow=async page=>assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'viewport must not horizontally overflow');
const shot=(page,name,width)=>page.screenshot({path:path.join(output,`${scenario}-${name}-${width}.png`)});
const readyPane=async page=>{
  await page.waitForFunction(()=>{
    const pane=document.querySelector('.workbench-pane[data-active="true"]');
    return pane?.getAttribute('aria-busy')==='false'&&pane.querySelector('textarea')?.disabled===false;
  });
  assert.equal(new URL(page.url()).pathname,'/workbench','source opens inside the existing Workbench owner');
  assert.equal(await page.locator('h1:visible').count(),1);
  assert.equal(await page.locator('.workbench-pane').count(),1);
  assert.equal(await page.locator('.workbench-source-link').getAttribute('href'),'/conversation/conv_workbench_xss');
};

async function cookie(context,token){
  await context.addCookies([{name:'fleet_session',value:token,url:origin,httpOnly:true,sameSite:'Lax'}]);
}

async function directoryScenario(page,context,width,reads){
  const offContext=await context.browser().newContext({viewport:{width,height:950}});
  try {
    const offPage=await offContext.newPage();
    const probed=offPage.waitForResponse(response=>response.url().endsWith('/api/workbench/capabilities'));
    await offPage.goto(fixture.off_origin+'/assistant');assert.equal((await probed).status(),404);
    assert.equal(await offPage.locator('[data-workbench-entry]').getAttribute('hidden'),'');
    assert.equal((await offPage.request.get(fixture.off_origin+'/workbench')).status(),404,'default gate off omits page route');
  } finally {await offContext.close();}
  await page.goto(origin+'/assistant');
  await page.waitForFunction(()=>!document.querySelector('[data-workbench-entry]').hidden);
  if(width===390)await page.locator('#navigation-toggle').click();
  const entry=page.locator('[data-workbench-entry]');await entry.focus();await page.keyboard.press('Enter');
  await ready(page,50);assert.equal(new URL(page.url()).pathname,'/workbench');
  assert.equal(await page.locator('[data-workbench-entry]').getAttribute('aria-current'),'page');
  assert.equal(await page.getByLabel('工作台会话来源').locator('option').count(),2);
  assert.ok(reads.some(request=>request.pathname==='/api/workbench/sessions'&&request.query.kind==='platform'&&request.query.limit==='50'));
  assert.equal(await cards(page).filter({hasText:fixture.xss_title}).count(),1,'title is visible as literal text');
  assert.equal(await cards(page).locator('img,script,iframe').count(),0);assert.equal(await page.evaluate(()=>window.__workbenchXss),undefined);
  const href=await cards(page).first().getAttribute('href');
  assert.match(href,/^\/workbench\?kind=platform&ref=wb1_[A-Za-z0-9_-]+$/);
  assert.equal(await cards(page).evaluateAll(rows=>rows.every(row=>!row.href.includes('conv_workbench'))),true,'directory links expose opaque refs');
  await overflow(page);await shot(page,'platform',width);
  const more=directory(page).getByRole('button',{name:'加载更多会话',exact:true});
  await more.focus();await page.keyboard.press('Enter');await ready(page,fixture.platform_count);
  assert.equal(await more.isVisible(),false);
  assert.equal(new Set(await cards(page).evaluateAll(rows=>rows.map(row=>row.href))).size,fixture.platform_count);
  const source=page.getByLabel('工作台会话来源');await source.focus();
  assert.equal(await source.evaluate(node=>node===document.activeElement),true);
  await source.selectOption('native');await ready(page,49);
  await directory(page).getByText('来源仅返回部分摘要，以下内容不是完整目录。',{exact:true}).waitFor();
  assert.equal(await cards(page).evaluateAll(rows=>rows.every(row=>row.href.includes('kind=native&ref=wb1_'))),true);
  await overflow(page);await shot(page,'native-partial',width);
  await source.selectOption('platform');await ready(page,fixture.platform_count);
  const card=cards(page).first();
  const opened=page.waitForResponse(response=>/\/api\/workbench\/sessions\/[^/]+\/open\?kind=platform$/.test(response.url()));
  await card.focus();await page.keyboard.press('Enter');assert.equal((await opened).status(),200);
  await readyPane(page);
  assert.equal(new URL(page.url()).searchParams.get('ref'),new URL(href,origin).searchParams.get('ref'));
  assert.equal(await page.locator('.workbench-pane h2').textContent(),fixture.xss_title,'pane title is literal source text');
  assert.equal(await page.locator('.workbench-pane img, .workbench-pane script, .workbench-pane iframe').count(),0);
  const openCount=reads.filter(request=>request.pathname.endsWith('/open')).length;
  const reauthorized=page.waitForResponse(response=>/\/api\/workbench\/sessions\/[^/]+\/open\?kind=platform$/.test(response.url()));
  await page.goto(origin+href);assert.equal((await reauthorized).status(),200);await readyPane(page);
  assert.ok(reads.filter(request=>request.pathname.endsWith('/open')).length>openCount,'direct opaque link must freshly authorize its source');
  assert.ok(reads.some(request=>request.pathname==='/api/platform/v1/conversations/conv_workbench_xss'&&request.query.limit==='50'),'pane reads the bounded original conversation source');
  await overflow(page);await shot(page,'opened-pane',width);
}

async function authorityScenario(page,context,width,reads){
  await cookie(context,fixture.user_token);await page.goto(origin+'/workbench');await ready(page,2);
  assert.deepEqual(await page.getByLabel('工作台会话来源').locator('option').evaluateAll(options=>options.map(option=>option.value)),['platform']);
  assert.equal(await cards(page).filter({hasText:'User private platform'}).count(),2);
  assert.equal(await cards(page).filter({hasText:'Workbench platform'}).count(),0);
  assert.equal((await page.request.get(origin+'/api/workbench/sessions?kind=native')).status(),403);
  assert.equal((await page.request.get(origin+'/api/sessions')).status(),403);
  await overflow(page);await shot(page,'ordinary-user',width);
  await cookie(context,fixture.admin_token);await page.goto(origin+'/workbench');await ready(page,50);
  const native=await page.request.get(origin+'/api/workbench/sessions?kind=native');assert.equal(native.status(),200);
  const ref=(await native.json()).items[0].ref;
  // The real owner/native authorization must be rerun; listing as admin does
  // not authorize an ordinary user's later request using the same opaque ref.
  await cookie(context,fixture.user_token);
  const response=await page.request.get(origin+'/api/workbench/sessions/'+ref.id+'/open?kind=native');assert.equal(response.status(),403);
  const time=await page.evaluate(()=>performance.timeOrigin);
  await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
  await page.waitForFunction(previous=>performance.timeOrigin!==previous,time);
  await ready(page,2);
  assert.equal(await page.locator('#account-menu-name').innerText(),fixture.user_display);
  assert.equal(await cards(page).filter({hasText:fixture.xss_title}).count(),0,'identity revoke clears prior directory titles');
  assert.equal(await page.getByLabel('工作台会话来源').locator('option').count(),1);
  assert.ok(!reads.some(row=>row.pathname.includes('/messages')||row.pathname.includes('/events')),'directory projection does not read transcripts');
}

async function lifecycleScenario(page,context,width){
  await page.goto(origin+'/workbench');await ready(page,50);
  let release,caught;
  const held=new Promise(resolve=>{release=resolve;}),waiting=new Promise(resolve=>{caught=resolve;});
  await page.route('**/api/workbench/sessions?*',async route=>{
    const response=await route.fetch();caught();await held;
    await route.fulfill({response}).catch(()=>{});
  },{times:1});
  await directory(page).getByRole('button',{name:'刷新目录',exact:true}).click();await waiting;
  await navigate(page,'/assistant');await page.getByLabel('给助手的任务').waitFor();
  release();await tick(page);
  assert.equal(await directory(page).count(),0,'late suspended response cannot paint the active page');
  await navigate(page,'/workbench');await ready(page,50);
  const href=await cards(page).first().getAttribute('href');
  let first=true,releaseOpen,openCaught;
  const openHeld=new Promise(resolve=>{releaseOpen=resolve;}),openWaiting=new Promise(resolve=>{openCaught=resolve;});
  await page.route('**/api/workbench/sessions/*/open?kind=platform',async route=>{
    if(!first)return route.continue();first=false;
    const response=await route.fetch();openCaught();await openHeld;
    await route.fulfill({response}).catch(()=>{});
  });
  await page.goto(origin+href,{waitUntil:'domcontentloaded'});await openWaiting;
  assert.equal(new URL(page.url()).pathname,'/workbench');
  await page.reload({waitUntil:'domcontentloaded'});await readyPane(page);
  releaseOpen();await tick(page);assert.equal(new URL(page.url()).pathname,'/workbench','reload re-resolves the opaque ref into its pane without replaying an operation');
  assert.equal(new URL(page.url()).searchParams.get('ref'),new URL(href,origin).searchParams.get('ref'));
  await page.unroute('**/api/workbench/sessions/*/open?kind=platform');
  await page.goto(origin+'/workbench');await readyPane(page);
  if(!await directory(page).isVisible())await page.getByRole('button',{name:'显示会话目录',exact:true}).click();
  await ready(page,50);
  let lateRelease,lateCaught;
  const lateHeld=new Promise(resolve=>{lateRelease=resolve;}),lateWaiting=new Promise(resolve=>{lateCaught=resolve;});
  await page.route('**/api/workbench/sessions?*',async route=>{
    const response=await route.fetch();lateCaught();await lateHeld;await route.fulfill({response}).catch(()=>{});
  },{times:1});
  await directory(page).getByRole('button',{name:'刷新目录',exact:true}).click();await lateWaiting;
  await cookie(context,fixture.user_token);
  const time=await page.evaluate(()=>performance.timeOrigin);
  // A changed timeOrigin proves navigation committed, not that the replacement
  // document has executed its module graph. Observe its DOM and authoritative
  // identity before releasing the old account's delayed directory response.
  const reloaded=page.waitForEvent('domcontentloaded');
  await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
  await reloaded;
  assert.notEqual(await page.evaluate(()=>performance.timeOrigin),time,'account switch creates a new document');
  await page.waitForFunction(name=>document.getElementById('account-menu-name')?.textContent===name,fixture.user_display);
  assert.equal(new URL(page.url()).pathname,'/workbench','identity reload retains the directory route');
  lateRelease();await ready(page,2);await tick(page);
  assert.equal(await cards(page).filter({hasText:fixture.xss_title}).count(),0,'late A response cannot populate B document');
  await overflow(page);await shot(page,'late-identity-revoked',width);
}

async function rateLimitScenario(page,context,width){
  await page.goto(origin+'/workbench');await ready(page,50);
  const result=await page.evaluate(async()=>{
    const api=await import('/assets/api/client.js');
    const {createWorkbenchDirectoryController}=await import('/assets/views/workbench/directory.js');
    const base=await api.listWorkbenchSessions({kind:'platform',limit:50});
    const originalNow=Date.now;let now=1000,reads=0,opens=0,release,mode='normal';Date.now=()=>now;
    const limited=()=>Object.assign(new Error('fixture rate limit'),{status:429,retryAfter:60});
    const counters=()=>[reads,opens];
    const service={
      async getWorkbenchCapabilities(options){reads++;if(mode==='cap429')throw limited();return api.getWorkbenchCapabilities(options);},
      async listWorkbenchSessions(options){reads++;if(mode==='list429')throw limited();if(mode==='held')return new Promise(resolve=>{release=resolve;});return api.listWorkbenchSessions(options);},
      async openWorkbenchSession(ref,options){opens++;if(mode==='open429')throw limited();return api.openWorkbenchSession(ref,options);},
    };
    const controller=createWorkbenchDirectoryController({api:service});
    try{
      mode='cap429';await controller.mount();const capabilityBefore=counters();
      await controller.refresh();await controller.more();await controller.open(base.items[0].ref);controller.suspend();await controller.resume();
      if(JSON.stringify(counters())!==JSON.stringify(capabilityBefore))throw new Error('capability Retry-After did not block every read entry');
      now+=60000;mode='normal';await controller.refresh();
      mode='open429';await controller.open(base.items[0].ref);const before=counters();
      await controller.open(base.items[0].ref);await controller.refresh();await controller.more();controller.suspend();await controller.resume();
      if(JSON.stringify(counters())!==JSON.stringify(before))throw new Error('open Retry-After did not block every read entry');
      now+=60000;mode='normal';await controller.refresh();
      mode='list429';await controller.refresh();const listBefore=counters();
      await controller.open(base.items[0].ref);await controller.more();await controller.refresh();
      if(JSON.stringify(counters())!==JSON.stringify(listBefore))throw new Error('list Retry-After did not block every read entry');
      now+=60000;mode='normal';await controller.refresh();mode='held';const pending=controller.refresh();
      mode='open429';await controller.open(base.items[0].ref);const deadline=controller.getState().retryAt;
      release(base);await pending;
      if(controller.getState().retryAt!==deadline)throw new Error('older list success erased a concurrent Retry-After');
      const concurrentBefore=counters();await controller.refresh();await controller.open(base.items[0].ref);await controller.more();
      if(JSON.stringify(counters())!==JSON.stringify(concurrentBefore))throw new Error('concurrent deadline was bypassed');
      return {reads,opens,deadline,now};
    }finally{controller.dispose();Date.now=originalNow;}
  });
  assert.ok(result.deadline>result.now);
  // Exercise the real HTTP error boundary through an edge-style HTML 429 too.
  let openRequests=0;
  await page.route('**/api/workbench/sessions/*/open?kind=platform',route=>{
    openRequests++;return route.fulfill({status:429,headers:{'Retry-After':'1'},contentType:'text/html',body:'<html>Rate limited</html>'});
  });
  await cards(page).first().click();await directory(page).getByText('读取过于频繁，请稍后重试。',{exact:true}).waitFor();
  await cards(page).first().click();await tick(page);assert.equal(openRequests,1);
  assert.equal(await directory(page).getByRole('button',{name:'刷新目录',exact:true}).isDisabled(),true);
  assert.equal(await directory(page).getByRole('button',{name:'加载更多会话',exact:true}).isDisabled(),true);
  const paneRetry=page.locator('.workbench-pane').getByRole('button',{name:'重新连接',exact:true});
  assert.equal(await paneRetry.isDisabled(),true,'pane retry uses the same directory cooldown');
  await paneRetry.dispatchEvent('click');await tick(page);assert.equal(openRequests,1,'even dispatched retry cannot bypass the shared read guard');
  await overflow(page);await shot(page,'retry-after',width);
  await page.waitForFunction(()=>{const button=[...document.querySelectorAll('.workbench-pane button')].find(node=>node.textContent==='重新连接');return button&&!button.disabled;},null,{timeout:4000});
  assert.equal(openRequests,1,'cooldown expiry enables controls without automatically reopening a source');
  await page.unroute('**/api/workbench/sessions/*/open?kind=platform');
  const retryAuthorized=page.waitForResponse(response=>/\/api\/workbench\/sessions\/[^/]+\/open\?kind=platform$/.test(response.url()));
  await paneRetry.click();assert.equal((await retryAuthorized).status(),200);await readyPane(page);
  // A first-page throttle has no cards to interact with. The view's deadline
  // timer must restore its retry button without sending an automatic read.
  let listRequests=0;
  await page.route('**/api/workbench/sessions?*',route=>{
    listRequests++;
    if(listRequests===1)return route.fulfill({status:429,headers:{'Retry-After':'1'},contentType:'text/html',body:'<html>Wait</html>'});
    return route.continue();
  });
  await page.goto(origin+'/workbench');
  await directory(page).getByText('读取过于频繁，请稍后重试。',{exact:true}).waitFor();
  assert.equal(await cards(page).count(),0);
  const retry=directory(page).getByRole('button',{name:'刷新目录',exact:true});
  assert.equal(await retry.isDisabled(),true);
  await page.waitForFunction(()=>{const button=[...document.querySelectorAll('.workbench-directory button')].find(node=>node.textContent.includes('刷新目录'));return button&&!button.disabled;},null,{timeout:4000});
  assert.equal(listRequests,1,'cooldown expiry only restores controls and never starts a read');
  await retry.focus();await page.keyboard.press('Enter');await ready(page,50);
  assert.equal(listRequests,2);await overflow(page);await shot(page,'empty-retry-restored',width);
}

(async()=>{
  const browser=await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL||'chrome',headless:true});
  const evidence=[];
  try{
    for(const width of [1440,390]){
      const context=await browser.newContext({viewport:{width,height:950}});await cookie(context,fixture.admin_token);
      const page=await context.newPage();page.setDefaultTimeout(10000);
      const errors=[],reads=[],businessWrites=[];
      page.on('pageerror',error=>errors.push(error.message));
      page.on('request',request=>{
        const url=new URL(request.url());
        if(url.pathname.startsWith('/api/')&&request.method()==='GET')reads.push({pathname:url.pathname,query:Object.fromEntries(url.searchParams)});
        if(url.pathname.startsWith('/api/')&&request.method()!=='GET'&&request.method()!=='HEAD')businessWrites.push({method:request.method(),path:url.pathname});
      });
      try{
        if(scenario==='directory')await directoryScenario(page,context,width,reads);
        else if(scenario==='authority')await authorityScenario(page,context,width,reads);
        else if(scenario==='lifecycle')await lifecycleScenario(page,context,width);
        else if(scenario==='rate-limit')await rateLimitScenario(page,context,width);
        else throw new Error('Unknown scenario '+scenario);
        assert.deepEqual(businessWrites,[],'GET, mount, recovery, navigation and reload must never submit business work');
        assert.deepEqual(errors,[]);evidence.push({width,scenario,reads,businessWrites,errors});
      }catch(error){await shot(page,'FAILED',width).catch(()=>{});throw error;}
      finally{await context.close();}
    }
    fs.writeFileSync(path.join(output,`${scenario}-requests.json`),JSON.stringify(evidence,null,2));
    console.log(JSON.stringify({ok:true,scenario,viewports:[1440,390],evidence:output,
      boundary:'Real Flask/account/SQLite directory and source-open GETs; metadata fixtures, delayed/rate-limited read injection; no model or native process'}));
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
