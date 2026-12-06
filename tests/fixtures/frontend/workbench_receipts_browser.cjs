const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.FLEET_PLAYWRIGHT_MODULE);
const origin=process.argv[2],settings=JSON.parse(process.env.FLEET_WORKBENCH_RECEIPTS_FIXTURE);
fs.mkdirSync(settings.evidence,{recursive:true});
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 try {for(const width of [1440,390]){
  const context=await browser.newContext({viewport:{width,height:1000}});
  await context.addCookies([{name:'fleet_session',value:settings.cookie,url:origin,httpOnly:true,sameSite:'Lax'}]);
  const page=await context.newPage(),requests=[],errors=[];
  page.on('request',request=>{if(request.url().startsWith(origin+'/api/'))requests.push({method:request.method(),url:request.url(),body:request.postData()});});
  page.on('pageerror',error=>errors.push(error.message));
  let dropped=0;
  await page.route('**/api/platform/v1/conversations/*/turns',async route=>{
   const response=await route.fetch();assert.equal(response.status(),202,'the real source commits before its response is lost');
   dropped++;await route.abort('failed');
  });
  await page.goto(origin+'/__workbench_receipts__');
  const result=await page.evaluate(async({width,accountId})=>{
   window.FleetConfig={apiBaseUrl:'/api'};
   const api=await import('/__receipt_modules__/assets/api/client.js');
   const {mountWorkbench}=await import('/__receipt_modules__/assets/views/workbench.js');
   const list=await api.listWorkbenchSessions({kind:'platform'}),row=list.items.find(item=>item.display_name==='Receipt '+width);
   if(!row)throw Error('fixture conversation absent');
   window.receiptIdentity=new AbortController();
   window.mountReceipt=()=>mountWorkbench(document.querySelector('#fixture'),{api,apiOrigin:location.origin+'/api',
    account:{id:accountId},identitySignal:receiptIdentity.signal,kind:'platform',ref:row.ref.id});
   window.receiptCleanup=mountReceipt();
   return {ref:row.ref};
  },{width,accountId:settings.account_id});
  const input=page.locator('.workbench-pane textarea'),send=page.getByRole('button',{name:/发送窗格/});
  await input.waitFor();await page.waitForFunction(()=>!document.querySelector('.workbench-pane textarea').disabled);
  const text='真实提交与 GET 回执 😀 '+width;
  await input.fill(text);await send.click();
  await page.waitForFunction(()=>!document.querySelector('.workbench-pending-card')&&!document.querySelector('.workbench-pane button[aria-label^="发送窗格"]').disabled);
  assert.equal(dropped,1);assert.equal(await input.inputValue(),text,'recovery preserves the user draft');
  await page.waitForFunction(()=>document.querySelector('.workbench-pane .assistant-messages').textContent.includes('真实提交与 GET 回执'));
  const records=await page.evaluate(()=>new Promise((resolve,reject)=>{const q=indexedDB.open('fleet-workbench-v1',1);q.onsuccess=()=>{const db=q.result,r=db.transaction('pending_operations').objectStore('pending_operations').getAll();r.onsuccess=()=>{db.close();resolve(r.result);};r.onerror=()=>reject(r.error);};q.onerror=()=>reject(q.error);}));
  assert.equal(records.length,1);assert.equal(records[0].recoveryState,'confirmed');
  assert.equal(JSON.stringify(records).includes('receipt_conv_'),false,'source id never enters durable operation');
  const post=requests.find(request=>request.method==='POST'),original=JSON.parse(post.body);
  const receipt=requests.find(request=>request.url.includes('/receipt?')),url=new URL(receipt.url);
  assert.equal(receipt.method,'GET');assert.equal(receipt.body,null);
  assert.equal(url.pathname,'/api/workbench/sessions/'+result.ref.id+'/receipt');
  assert.equal(url.searchParams.get('protocol'),'platform_turn');assert.match(url.searchParams.get('token_digest'),/^[a-f0-9]{64}$/);
  assert.equal(receipt.url.includes(original.client_token),false);assert.equal(receipt.url.includes(text),false);
  await page.evaluate(()=>{receiptCleanup();receiptCleanup=mountReceipt();});
  await page.waitForFunction(()=>document.querySelector('.workbench-pane textarea')?.disabled===false);
  await page.evaluate(async()=>{receiptCleanup.suspend();await receiptCleanup.resume();});
  await page.waitForTimeout(150);
  assert.equal(requests.filter(request=>request.method==='POST').length,1,'remount/resume is GET-only');
  assert.equal(dropped,1);assert.deepEqual(errors,[]);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:path.join(settings.evidence,`lost-post-recovered-${width}.png`),fullPage:false});
  fs.writeFileSync(path.join(settings.evidence,`receipt-requests-${width}.json`),JSON.stringify({requests,dropped,errors,recoveryState:records[0].recoveryState},null,2));
  await page.evaluate(()=>receiptCleanup());await context.close();
 }} finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
