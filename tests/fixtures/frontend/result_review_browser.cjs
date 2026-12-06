const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const [origin] = process.argv.slice(2);
const digest = 'a'.repeat(64), hunk = 'b'.repeat(64), file = 'rf_'+'c'.repeat(32), commentId = 'rc_'+'d'.repeat(32);
const deliveryId = 'rcd_'+'f'.repeat(32);
const projection = {result_digest:digest,read_only_reason:null,request_id:'trace',files:[{file_key:file,path:'src/<safe>.js',old_path:'src/old-name.js',status:'renamed',commentable:true,reason_code:null,hunks:[{hunk_digest:hunk,old_start:10,old_count:2,new_start:10,new_count:2,commentable:true,reason_code:null,lines:[{side:'old',number:10,text:'const before = "<img src=x onerror=alert(1)>";',no_newline:false},{side:'new',number:10,text:'const after = "<img src=x onerror=alert(1)>";',no_newline:false},{side:'old',number:11,text:'keep();',no_newline:true},{side:'new',number:11,text:'keep();',no_newline:true}]}]}]};
const comment = (changes={}) => ({comment_id:commentId,owner_id:'account-a',session_id:'s',command_id:'cmd',result_digest:digest,file_key:file,hunk_digest:hunk,side:'new',start_line:11,end_line:11,quoted_text_digest:'e'.repeat(64),quoted_text:'keep();',body:'修复 <b>这里</b>',revision:'1',state:'draft',delivery_item_id:null,created_s:1796200000,updated_s:1796200000,reason_code:'',...changes});
async function surface(page) {
  await page.goto(origin+'/config.js');
  await page.setContent('<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/assets/styles/app.css"></head><body><main id="target" class="native-results" style="max-width:760px;margin:24px auto;padding:0 16px"><h1 style="font-size:20px">Agent Fleet · 每轮结果审查</h1><section id="results"></section></main></body></html>');
}
async function mount(page, accountId='account-a') {
  await page.evaluate(async ({accountId}) => {
    const api = await import('/assets/api/client.js');
    const {createNativeChatService} = await import('/assets/views/agent-chat/service.js');
    const {mountTurnResults} = await import('/assets/views/agent-chat/turn-results.js');
    const service = {...createNativeChatService(api),
      async readContinuationResults() {return {results:[{command_id:'cmd',finished_at:'2026-12-02T10:00:00Z',execution_state:'succeeded',duration_s:2,diff_stat:'src/<safe>.js | 2 +-'}],has_more:false};},
      async readContinuationResult() {return {collection_state:'complete',diff_patch:'diff --git a/src/old-name.js b/src/<safe>.js\n@@ -10,2 +10,2 @@\n-const before = "<img>";\n+const after = "<img>";\n keep();',diff_truncated:false,test_summary:{framework:'pytest',passed:3,failed:0}};}};
    window.reviewIdentity = new AbortController();
    window.turnReview = mountTurnResults(document.querySelector('#results'),service,{apiOrigin:'/api',accountId,identitySignal:reviewIdentity.signal});
    turnReview.update('s');
  },{accountId});
  await page.getByRole('button',{name:'查看续聊成果',exact:true}).click();
  await page.locator('.native-turn-result-body>details>summary').click();
  await page.getByRole('button',{name:'读取本轮详情',exact:true}).click();
  await page.getByRole('button',{name:'查看可信行与批注',exact:true}).click();await page.getByText('批注绑定此份不可变保存结果。',{exact:true}).waitFor();
  await page.locator('.native-result-review-file>summary').click();
}
function backend(page, {unverified=false,loseCreate=false,loseDelivery=false,seed=false,readOnly=false}={}) {
  const writes=[],lookups=[],operations=new Map();let rows=seed?[comment({reason_code:unverified?'review_target_unverified':''})]:[], firstCreate=loseCreate,firstDelivery=loseDelivery;
  page.route(origin+'/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname;
    const answer=value=>route.fulfill({json:{...value,request_id:'trace'},headers:{'Cache-Control':'no-store'}});
    const missing=()=>route.fulfill({status:404,json:{ok:false,error:'review_not_found',detail:'',request_id:'trace'}});
    if(path.endsWith('/files')) return answer(readOnly?{...projection,read_only_reason:'diff_truncated',files:projection.files.map(file=>({...file,commentable:false,reason_code:'diff_truncated'}))}:projection);
    if(path.endsWith('/comments')&&request.method()==='GET')return answer({comments:rows,has_more:false});
    if(path.endsWith('/operations/lookup')) {
      const body=request.postDataJSON();lookups.push(body);const operation=operations.get(body.client_token);return operation?answer({operation:operation.operation,...(operation.queue?{queue:operation.queue}:{}),replayed:true}):missing();
    }
    const body=request.postDataJSON();writes.push({path,body});
    if(path.endsWith('/comments')) {
      if(firstCreate){firstCreate=false;return route.abort('failed');}
      rows=[comment({body:body.body,start_line:body.start_line,end_line:body.end_line,reason_code:unverified?'review_target_unverified':''})];
      operations.set(body.client_token,{operation:{kind:'create',comment_id:commentId,revision:'1',created_s:1796200000}});return answer({comment:rows[0],replayed:false});
    }
    if(path.endsWith('/comments/'+commentId)) {
      rows=[comment({body:body.body,revision:'2',reason_code:unverified?'review_target_unverified':''})];operations.set(body.client_token,{operation:{kind:'edit',comment_id:commentId,revision:'2',created_s:1796200001}});return answer({comment:rows[0],replayed:false});
    }
    if(path.endsWith('/comments/deliver')) {
      const delivery={delivery_id:deliveryId,item_id:'pqi_review',comments:body.comments,created_s:1796200002},queue={item_id:'pqi_review',state:'pending',command_id:null,revision:'3'};
      rows=rows.map(row=>({...row,state:'delivered',delivery_item_id:'pqi_review'}));operations.set(body.client_token,{operation:{kind:'deliver',...delivery},queue});
      if(firstDelivery){firstDelivery=false;return route.abort('failed');}return answer({delivery,queue,replayed:false});
    }
    throw new Error('unexpected API '+path);
  });
  return {writes,lookups};
}
async function desktop(browser) {
  const context=await browser.newContext({viewport:{width:1440,height:1050}}),page=await context.newPage();page.setDefaultTimeout(12000);const errors=[];page.on('pageerror',error=>errors.push(error.message));
  const network=backend(page,{loseCreate:true,loseDelivery:true});await surface(page);await mount(page);
  await page.getByRole('button',{name:'选择新版第 11 行',exact:true}).click();
  await page.getByLabel('结果审查批注正文').fill('修复 <b>这里</b>');await page.getByRole('button',{name:'保存批注',exact:true}).click();
  await page.getByRole('button',{name:'明确重试同一审查操作',exact:true}).waitFor();assert.equal(network.writes.length,1);const original=network.writes[0];
  assert.equal(original.body.start_line,11);assert.equal(original.body.side,'new');assert.ok(!Object.hasOwn(original.body,'quote'));
  await page.reload();await surface(page);await mount(page);await page.getByRole('button',{name:'明确重试同一审查操作',exact:true}).waitFor();
  assert.equal(network.writes.length,1,'reload cannot replay business POST');assert.ok(network.lookups.every(row=>row.client_token===original.body.client_token));
  await page.getByRole('button',{name:'明确重试同一审查操作',exact:true}).click();await page.getByText('已保存，尚未回送',{exact:true}).waitFor();
  assert.equal(network.writes.length,2);assert.deepEqual(network.writes[1],original);assert.equal(await page.locator('.native-result-review-body').innerText(),'修复 <b>这里</b>');
  assert.equal(await page.locator('img,b,script').count(),0,'all server text is safe DOM');
  await page.getByRole('button',{name:'编辑此批注的新版本',exact:true}).click();await page.getByLabel('结果审查批注正文').fill('第二版审查意见');
  await page.getByRole('button',{name:'保存新的不可变版本',exact:true}).click();await page.getByText(/原操作已确认.*\/ v2/).waitFor();
  assert.equal(network.writes[2].body.expected_revision,'1');assert.equal(network.writes[2].body.body,'第二版审查意见');
  await page.getByRole('checkbox',{name:/选择回送/}).check();await page.getByRole('button',{name:'回送选中批注',exact:true}).click();assert.equal(network.writes.length,3);
  await page.getByRole('button',{name:'确认回送这些版本',exact:true}).click();await page.locator('.native-result-review-operation').getByText(/已关联原队列项 · pqi_review/).waitFor();
  assert.equal(network.writes.length,4);assert.deepEqual(network.writes[3].body.comments,[{comment_id:commentId,revision:'2'}]);
  const trail=await page.locator('.native-result-review-operation agent-step-timeline').innerText();
  assert.match(trail,/批注版本已冻结[\s\S]*rc_d{32} \/ v2[\s\S]*已关联原队列项[\s\S]*pending[\s\S]*不表示执行完成/);
  await page.getByRole('button',{name:'刷新批注与原操作',exact:true}).click();await page.locator('.native-result-review-operation').getByText(/已关联原队列项 · pqi_review/).waitFor();assert.equal(network.writes.length,4,'delivery lookup must not repeat queue submit');
  assert.equal(await page.locator('input[type=checkbox]:enabled').count(),0);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  if(!await page.locator('.native-result-review-file').evaluate(element=>element.open))await page.locator('.native-result-review-file>summary').click();await page.screenshot({path:'/tmp/result-review-1440.png',fullPage:true});await page.evaluate(()=>reviewIdentity.abort());assert.equal(await page.locator('.native-result-review').innerText(),'');
  await page.waitForFunction(async()=>{const db=await new Promise(resolve=>{const request=indexedDB.open('fleet-workbench-v1',1);request.onsuccess=()=>resolve(request.result);});const records=await new Promise(resolve=>{const request=db.transaction('pending_operations').objectStore('pending_operations').getAll();request.onsuccess=()=>resolve(request.result);});db.close();return !JSON.stringify(records).includes('第二版审查意见');});
  assert.deepEqual(errors,[]);await context.close();
}
async function mobile(browser) {
  const context=await browser.newContext({viewport:{width:390,height:1050}}),page=await context.newPage();page.setDefaultTimeout(12000);const network=backend(page,{seed:true,unverified:true});
  await surface(page);await mount(page);assert.equal(await page.getByRole('button',{name:'选择新版第 11 行'}).isDisabled(),true);
  assert.equal(await page.getByLabel('结果审查批注正文').isVisible(),false);await page.getByText(/review_target_unverified：仅保存/).waitFor();
  assert.equal(network.writes.length,0);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:'/tmp/result-review-390.png',fullPage:true});await context.close();
}
async function concurrentAndAccount(browser) {
  const context=await browser.newContext(),a=await context.newPage(),b=await context.newPage();await surface(a);await surface(b);
  const setup=async(page,id)=>page.evaluate(async({digest,hunk,file,id})=>{const {createResultReviewJournal}=await import('/assets/views/agent-chat/result-review-journal.js');window.journal=createResultReviewJournal({apiOrigin:'/api',accountId:'race',sessionId:'s',commandId:'cmd',resultDigest:digest});window.operation={kind:'create',body:{client_token:id,result_digest:digest,file_key:file,hunk_digest:hunk,side:'new',start_line:11,end_line:11,body:'frozen'},createdAt:1};await journal.read();},{digest,hunk,file,id});
  await setup(a,'a');await setup(b,'b');const values=await Promise.all([a.evaluate(()=>journal.reserve(operation)),b.evaluate(()=>journal.reserve(operation))]);
  assert.equal(values.filter(value=>value.ok&&value.dispatch).length,1,'one atomic reservation across tabs');
  const frozen=await a.evaluate(()=>journal.read());assert.ok(['a','b'].includes(frozen.operation.clientToken));
  const isolated=await a.evaluate(async({digest})=>{const {createResultReviewJournal}=await import('/assets/views/agent-chat/result-review-journal.js');const other=createResultReviewJournal({apiOrigin:'/api',accountId:'another',sessionId:'s',commandId:'cmd',resultDigest:digest});const value=await other.read();other.dispose();return value;},{digest});assert.equal(isolated.operation,null);
  await b.evaluate(async()=>{const {clearWorkbenchJournalAccount}=await import('/assets/views/workbench/journal.js');await clearWorkbenchJournalAccount({apiOrigin:'/api',accountId:'race'});});
  assert.equal((await a.evaluate(()=>journal.read())).operation,null,'shared account tombstone invalidates old result journal');
  await context.close();
}
async function forbiddenDurability(browser) {
  const context=await browser.newContext(),page=await context.newPage(),other=await context.newPage();await surface(page);await surface(other);
  const seed=async(page)=>page.evaluate(async({projection,digest,file,hunk})=>{
    const {createResultReviewJournal}=await import('/assets/views/agent-chat/result-review-journal.js');
    const {createResultReviewController}=await import('/assets/views/agent-chat/result-review.js');
    window.journal=createResultReviewJournal({apiOrigin:'/api',accountId:'forbidden',sessionId:'s',commandId:'cmd',resultDigest:digest});
    window.resolveHeld=null;window.proofs=0;
    const held=new Promise(done=>resolveHeld=done);
    window.controller=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'forbidden',review:projection,journal,service:{async readResultReviewComments(){return {comments:[],has_more:false,request_id:'trace'};},createResultReviewComment(){return held;},async lookupResultReviewOperation(){throw {status:404};}}});
    await controller.mount();controller.select({file_key:file,hunk_digest:hunk,side:'new',start_line:11,end_line:11});await controller.setDraft('private persisted body');window.sending=controller.save();
  },{projection,digest,file,hunk});
  await seed(page);
  await page.waitForFunction(async()=>!!(await journal.read()).operation);
  const failed=await other.evaluate(async({projection,digest})=>{
    const {createResultReviewJournal}=await import('/assets/views/agent-chat/result-review-journal.js');
    const {createResultReviewController}=await import('/assets/views/agent-chat/result-review.js');
    const journal=createResultReviewJournal({apiOrigin:'/api',accountId:'forbidden',sessionId:'s',commandId:'cmd',resultDigest:digest});
    const controller=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'forbidden',review:projection,journal,service:{async lookupResultReviewOperation(){throw {status:403};}}});
    await controller.mount();return controller.snapshot().revoked;
  },{projection,digest});assert.equal(failed,true);
  await page.waitForFunction(()=>controller.snapshot().revoked);
  await page.evaluate(async()=>{resolveHeld({comment:{},replayed:false,request_id:'late'});await sending;});
  const result=await other.evaluate(async({digest})=>{
    const {createResultReviewJournal}=await import('/assets/views/agent-chat/result-review-journal.js');
    // Wait for existing clear completion through a fresh account journal; old
    // records are rejected immediately by lifetime even before cursor cleanup.
    const db=await new Promise((resolve,reject)=>{const request=indexedDB.open('fleet-workbench-v1',1);request.onsuccess=()=>resolve(request.result);request.onerror=()=>reject(request.error);});
    const records=await new Promise(resolve=>{const request=db.transaction('pending_operations').objectStore('pending_operations').getAll();request.onsuccess=()=>resolve(request.result);});db.close();
    const fresh=createResultReviewJournal({apiOrigin:'/api',accountId:'forbidden',sessionId:'s',commandId:'cmd',resultDigest:digest});const value=await fresh.read();fresh.dispose();
    return {value,sensitive:JSON.stringify(records).includes('private persisted body')};
  },{digest});assert.equal(result.value.operation,null);assert.equal(result.value.draft.body,'');assert.equal(result.sensitive,false,'403 cleanup removes persisted plaintext after lifetime fencing');await context.close();
}
(async()=>{const browser=await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL||'chrome',headless:true});try{await desktop(browser);await mobile(browser);await concurrentAndAccount(browser);await forbiddenDurability(browser);}finally{await browser.close();}})().catch(error=>{console.error(error);process.exit(1);});
