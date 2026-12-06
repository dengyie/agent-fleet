const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const fs = require('node:fs');
const [origin] = process.argv.slice(2);
const evidence = process.env.FLEET_NOTIFICATION_UI_EVIDENCE || '/tmp/workbench-notifications-ui';
fs.mkdirSync(evidence, {recursive:true});

async function surface(page) {
  await page.goto(origin + '/__notifications_ui__');
  await page.addStyleTag({url:origin+'/assets/styles/app.css'});
  await page.addStyleTag({url:origin+'/assets/styles/workbench-notifications.css'});
  await page.addStyleTag({content:'body{margin:0;padding:20px;background:#f6f5f1}main{max-width:1100px;margin:auto}@media(max-width:760px){body{padding:10px}}'});
}

async function mount(page, mode='ready', owner='owner@example.test') {
  await page.evaluate(async ({mode,owner}) => {
    const {mountWorkbenchNotifications}=await import('/assets/views/workbench/notifications.js');
    const {createWorkbenchNotificationDeviceStore}=await import('/assets/views/workbench/notifications-device.js');
    const key='BGsX0fLhLEJH-Lzm5WOkQPJ3A32BLeszoPTROUWYwpaWT-NC4v4af5uO5-tKfA-eFivOM1drMV7Oy7ZAaDe_UfU';
    const subscription={endpoint:'https://push.example.test/PRIVATE-ENDPOINT',keys:{p256dh:key,auth:'YWFhYWFhYWFhYWFhYWFhYQ'}};
    window.FleetConfig={apiBaseUrl:'/api'};
    const store=createWorkbenchNotificationDeviceStore({apiOrigin:location.origin+'/api',accountId:owner});
    const deviceId=await store.resolve();store.dispose();
    const identity=new AbortController(),calls=[],browserCalls=[];
    let prefRevision='0',device=null,browserState={supported:true,permission:mode==='denied'?'denied':'default',registered:false};
    let preferences={enabled:false,preview:false,notice_classes:['native_pending_question','platform_failed','workflow_waiting_acceptance'],muted_sources:[],quiet_enabled:false,quiet_start_minute:1320,quiet_end_minute:480,timezone:'Asia/Singapore'};
    const record=(kind,options,body)=>{if(options.accountId!==owner)throw Error('missing_expected_owner');calls.push({kind,token:body?.client_token});};
    const api={
      async getWorkbenchNotificationCapabilities(options){record('caps',options);return {enabled:true,dispatch_enabled:true,public_key:key};},
      async getWorkbenchNotificationPreferences(options){record('prefs',options);return {owner_id:owner,revision:prefRevision,...preferences};},
      async listWorkbenchNotificationDevices(options){record('devices',options);return {devices:device?[device]:[]};},
      async bindWorkbenchNotificationDevice(id,body,options){record('bind',options,body);if(mode==='unknown'||mode==='conflict')throw Object.assign(Error('PRIVATE EXCEPTION'),{status:mode==='conflict'?409:503,code:mode==='conflict'?'notification_subscription_conflict':'unavailable'});device={device_id:id,revision:String(BigInt(body.expected_revision||'0')+1n),enabled:true,created_s:1,updated_s:2};return {device,replayed:false};},
      async revokeWorkbenchNotificationDevice(id,body,options){record('revoke',options,body);device={...device,revision:String(BigInt(body.expected_revision)+1n),enabled:false,updated_s:3};return {device,replayed:false};},
      async saveWorkbenchNotificationPreferences(body,options){record('save',options,body);preferences=structuredClone(body.preferences);prefRevision=String(BigInt(body.expected_revision)+1n);return {preferences:{owner_id:owner,revision:prefRevision,...preferences},replayed:false};},
      async lookupWorkbenchNotificationOperation(token,options){record('lookup',options,{client_token:token});throw Object.assign(Error('PRIVATE LOOKUP'),{status:404,code:'notification_not_found'});},
    };
    const browser={snapshot:()=>({...browserState}),prepare(){browserCalls.push('prepare');browserState=mode==='denied'?browserState:{supported:true,permission:'granted',registered:true};return Promise.resolve(this.snapshot());},
      subscribe(){browserCalls.push('subscribe');return mode==='late'?new Promise(resolve=>{window.notificationFinishSubscribe=()=>resolve(subscription);}):Promise.resolve(subscription);}};
    window.notificationCalls=calls;window.notificationBrowserCalls=browserCalls;window.notificationIdentity=identity;
    window.notificationUI=mountWorkbenchNotifications(document.getElementById('target'),{api,identity:{accountId:owner,signal:identity.signal},apiOrigin:location.origin+'/api',browser});
  }, {mode,owner});
  await page.waitForFunction(()=>notificationUI.getState().loaded);
}

async function storeRows(page) {
  return page.evaluate(async()=>{
    const rows=[];
    for(const info of await indexedDB.databases()){
      if(!info.name.startsWith('fleet-workbench'))continue;
      const db=await new Promise((resolve,reject)=>{const r=indexedDB.open(info.name);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
      for(const name of db.objectStoreNames){const values=await new Promise((resolve,reject)=>{const r=db.transaction(name).objectStore(name).getAll();r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});rows.push({db:info.name,store:name,values});}db.close();
    }
    return rows;
  });
}

(async()=>{
  const browser=await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL||'chrome',headless:true});
  const report={browser:'chrome',viewport_widths:[],automatic_posts:0,nonce_cas:false,module_worker_activated:false,screenshots:[]};
  try {
    // Actual Chrome ServiceWorkerContainer, with only permission status injected.
    // This catches classic registration of the real top-level-import worker.
    const workerContext=await browser.newContext(),workerPage=await workerContext.newPage(),workerRequests=[];
    workerPage.on('request',request=>workerRequests.push({url:request.url(),method:request.method()}));
    await surface(workerPage);
    await workerPage.evaluate(async()=>{
      const {createWorkbenchNotificationsBrowser}=await import('/assets/views/workbench/notifications-browser.js');
      const adapter=createWorkbenchNotificationsBrowser({Notification:{permission:'granted'},navigator,isSecureContext,PushManager,timeoutMs:5000});
      await adapter.prepare();
      if(!adapter.snapshot().registered)throw Error('real_module_worker_not_activated');
      const registration=await navigator.serviceWorker.getRegistration('/workbench');
      if(registration?.active?.state!=='activated'||!registration.scope.endsWith('/workbench'))throw Error('wrong_real_worker_scope');
      if(!registration.active.scriptURL.endsWith('/workbench-notification-sw.js'))throw Error('wrong_real_worker_url');
      await registration.unregister();
    });
    assert.ok(workerRequests.every(row=>row.method==='GET'),'real module worker registration performs no POST');
    report.module_worker_activated=true;await workerContext.close();
    for(const width of [1440,390]) {
      const context=await browser.newContext({viewport:{width,height:1000}}),page=await context.newPage(),errors=[];
      page.setDefaultTimeout(12000);page.on('pageerror',error=>errors.push(error.message));
      await surface(page);await mount(page);
      assert.deepEqual(await page.evaluate(()=>notificationCalls.map(c=>c.kind)),['caps','prefs','devices']);
      assert.deepEqual(await page.evaluate(()=>notificationBrowserCalls),[],'mount has no browser mutations');
      await page.getByRole('button',{name:'授权并注册浏览器通知',exact:true}).click();
      await page.getByRole('button',{name:'订阅并绑定当前账号',exact:true}).click();
      await page.getByText('当前账号的设备绑定已确认。通知偏好需单独保存。',{exact:true}).waitFor();
      assert.equal(await page.evaluate(()=>notificationCalls.filter(c=>c.kind==='save').length),0);
      await page.getByLabel('启用服务端通知',{exact:true}).check();
      await page.getByLabel('启用安静时段',{exact:true}).check();
      await page.getByRole('button',{name:'保存当前账号偏好',exact:true}).click();
      await page.getByText('当前账号的通知偏好已保存。',{exact:true}).waitFor();
      await page.getByLabel('IANA 时区',{exact:true}).fill('Asia/Tokyo');
      await page.getByRole('button',{name:'刷新通知状态',exact:true}).click();
      await page.waitForFunction(()=>!notificationUI.getState().busy);
      assert.equal(await page.getByLabel('IANA 时区',{exact:true}).inputValue(),'Asia/Tokyo','read-only refresh preserves editing text');
      await page.getByRole('button',{name:'还原已保存偏好',exact:true}).click();
      assert.equal(await page.getByLabel('IANA 时区',{exact:true}).inputValue(),'Asia/Singapore');
      const path=evidence+'/notifications-'+width+'.png';await page.screenshot({path,fullPage:true});report.screenshots.push(path);report.viewport_widths.push(width);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'settings fit viewport');
      const rows=await storeRows(page),serialized=JSON.stringify(rows);
      assert.ok(!serialized.includes('PRIVATE-ENDPOINT')&&!serialized.includes('p256dh')&&!serialized.includes('auth"'),'no subscription secret in IDB');
      const installation=rows.find(r=>r.db==='fleet-workbench-notification-installation-v1');
      assert.deepEqual(Object.keys(installation.values[0]).sort(),['nonce','origin']);
      assert.ok(!JSON.stringify(installation.values).includes('owner@example.test'));
      await page.getByRole('button',{name:'解除当前账号绑定',exact:true}).click();
      await page.getByText('当前账号的设备绑定已解除。浏览器共享订阅保持可用。',{exact:true}).waitFor();
      assert.deepEqual(await page.evaluate(()=>notificationBrowserCalls),['prepare','subscribe']);
      const before=await page.evaluate(()=>notificationCalls.filter(c=>['bind','save','revoke'].includes(c.kind)).length);
      await page.evaluate(async()=>{notificationUI.suspend();await notificationUI.resume();});
      assert.equal(await page.evaluate(()=>notificationCalls.filter(c=>['bind','save','revoke'].includes(c.kind)).length),before,'resume is read only');
      await page.evaluate(()=>{notificationUI.suspend();notificationIdentity.abort();});
      assert.equal(await page.locator('.workbench-notifications-content').isHidden(),true,'identity abort clears even a suspended settings view');
      assert.equal(await page.getByLabel('IANA 时区',{exact:true}).inputValue(),'');
      assert.equal(await page.locator('.workbench-notifications img,.workbench-notifications script').count(),0);
      assert.deepEqual(errors,[]);await context.close();
    }
    for(const mode of ['denied','unknown','conflict','late']){
      const context=await browser.newContext({viewport:{width:390,height:1000}}),page=await context.newPage();
      await surface(page);await mount(page,mode);
      const prepare=page.getByRole('button',{name:'授权并注册浏览器通知',exact:true});
      if(mode==='denied'){
        assert.equal(await prepare.isDisabled(),true);assert.equal(await page.getByRole('button',{name:'订阅并绑定当前账号',exact:true}).isDisabled(),true);
        assert.deepEqual(await page.evaluate(()=>notificationBrowserCalls),[]);
      } else {
        await prepare.click();await page.getByRole('button',{name:'订阅并绑定当前账号',exact:true}).click();
        if(mode==='late'){
          await page.evaluate(()=>{notificationIdentity.abort();notificationFinishSubscribe();});
          await page.getByText('账号身份已变化',{exact:true}).first().waitFor();
          assert.equal(await page.evaluate(()=>notificationCalls.filter(c=>c.kind==='bind').length),0);
          assert.equal(await page.evaluate(()=>notificationUI.getState().preferences),null);
        } else {
          await page.getByRole('button',{name:'只读查证原操作',exact:true}).waitFor();
          if(mode==='conflict')await page.getByText('此浏览器订阅仍绑定其他设备或账号。请登录原账号显式解除绑定，再回到当前账号绑定。',{exact:true}).waitFor();
          await page.getByRole('button',{name:'只读查证原操作',exact:true}).click();
          await page.getByText('暂未找到原操作回执，结果仍待核实',{exact:true}).waitFor();
          const token=await page.evaluate(()=>notificationCalls.find(c=>c.kind==='bind').token);
          await page.evaluate(async()=>{notificationUI.suspend();await notificationUI.resume();});
          assert.ok((await page.evaluate(()=>notificationCalls.filter(c=>c.kind==='lookup'))).every(c=>c.token===token));
          assert.equal(await page.evaluate(()=>notificationCalls.filter(c=>['bind','save','revoke'].includes(c.kind)).length),1);
          assert.equal(await page.getByRole('button',{name:'订阅并绑定当前账号',exact:true}).isDisabled(),true);
          assert.equal(await page.getByRole('button',{name:/discard|丢弃|忽略|重试/}).count(),0);
          assert.ok(!(await page.locator('.workbench-notifications').innerText()).includes('PRIVATE'));
          await page.screenshot({path:evidence+'/notifications-'+mode+'.png',fullPage:true});
        }
      }
      await context.close();
    }
    // Two actual Chrome tabs race the origin singleton transaction.
    const context=await browser.newContext(),a=await context.newPage(),b=await context.newPage();
    await Promise.all([surface(a),surface(b)]);
    const resolve=page=>page.evaluate(async()=>{const {createWorkbenchNotificationDeviceStore:create}=await import('/assets/views/workbench/notifications-device.js');
      const stores=Array.from({length:8},()=>create({apiOrigin:location.origin+'/api/',accountId:'same-owner'}));
      try{return await Promise.all(stores.map(s=>s.resolve()));}finally{stores.forEach(s=>s.dispose());}});
    const [one,two]=await Promise.all([resolve(a),resolve(b)]);assert.equal(new Set([...one,...two]).size,1);
    const other=await a.evaluate(async()=>{const {createWorkbenchNotificationDeviceStore:create}=await import('/assets/views/workbench/notifications-device.js');
      const stores=[create({apiOrigin:location.origin+'/api',accountId:'other-owner'}),create({apiOrigin:location.origin+'/other-api',accountId:'same-owner'})];
      try{return await Promise.all(stores.map(s=>s.resolve()));}finally{stores.forEach(s=>s.dispose());}});
    assert.ok(other.every(id=>id!==one[0]));assert.notEqual(other[0],other[1]);
    const corrupt=await a.evaluate(async()=>{
      const origin=location.origin+'/invalid-api';
      const db=await new Promise((resolve,reject)=>{const r=indexedDB.open('fleet-workbench-notification-installation-v1',1);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
      await new Promise((resolve,reject)=>{const tx=db.transaction('installations','readwrite');tx.objectStore('installations').put({origin,nonce:123});tx.oncomplete=resolve;tx.onerror=reject;});db.close();
      const {createWorkbenchNotificationDeviceStore:create}=await import('/assets/views/workbench/notifications-device.js');const store=create({apiOrigin:origin,accountId:'same-owner'});
      try{return await store.resolve().then(()=>false,error=>error.code==='notification_device_storage_unavailable');}finally{store.dispose();}
    });assert.equal(corrupt,true,'corrupt nonce is rejected, never silently overwritten');
    report.nonce_cas=true;await context.close();
    console.log(JSON.stringify(report));
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
