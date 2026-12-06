// The production index, route cache, authentication and client modules are real.
// Workflow responses are deterministic; this fixture never runs a model/agent.
const {chromium}=require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert=require('node:assert/strict');
const origin=process.argv[2],fixture=JSON.parse(process.env.FLEET_COLLABORATION_SHELL_FIXTURE);
const digest='a'.repeat(64),clock='2026-12-02T00:00:00.000Z';
const summary={workflow_id:'wf-1',workspace_id:'workspace-1',template_id:'coding-delivery',template_revision:1,execution_state:'unknown',validation_state:'inconclusive',acceptance_state:'pending',revision:3,reason_code:'external_status_unconfirmed',created_at:clock,updated_at:clock};
const template={template_id:'coding-delivery',revision:1,workspace_id:'workspace-1',definition_digest:digest,policy_revision:2,input_refs:[],steps:[{step_key:'review',kind:'native_run'}],execution_ready:true,readiness_code:null};
const detail=account=>({...summary,delivery_state:'needs_reconciliation',delivery_digest:digest,budget:[],cancel_requested:false,pause_requested:false,admission_mode:'open',definition_digest:digest,source_session_ref:null,input_refs:[],execution_ready:true,readiness_code:null,steps:[{step_key:'review',generation:4,kind:'native_run',execution_state:'unknown',validation_state:'inconclusive',subject_digest:null,reason_code:'external_status_unconfirmed',outputs:[],evidence:[],target_ref:'opaque-target',node_label:account+' 私有节点',executor_ref:null,source_session_ref:null,input_refs:[],input_sources:[],inputs_resolved:false}]});
function network(page,{enabled=true,empty=false}={}) {
 const reads=[],writes=[],operations=new Map();let account='A',lose=true,hold=false,release=()=>{},ready=()=>{};
 page.route(origin+'/api/platform/v1/collaboration/**',async route=>{
  const request=route.request(),url=new URL(request.url()),path=url.pathname;
  const send=json=>route.fulfill({json:{ok:true,...json},headers:{'Cache-Control':'no-store'}});
  if(request.method()==='GET')reads.push(path);
  if(path.endsWith('/capabilities'))return send({capabilities:{enabled,can_create:enabled,can_control:enabled,can_accept:enabled}});
  if(!enabled)assert.fail('gate-off child API '+path);
  if(path.endsWith('/templates'))return send({templates:empty?[]:[template]});
  if(path.endsWith('/operations/lookup'))return send({operation:operations.get(url.searchParams.get('client_token'))||null});
  if(path.endsWith('/workflows')&&request.method()==='GET')return send({workflows:[summary],next_cursor:null});
  if(path.endsWith('/wf-1')&&request.method()==='GET') {
   const snapshot=detail(account);if(hold){hold=false;ready();await new Promise(done=>release=done);}
   return send({workflow:snapshot}).catch(()=>{});
  }
  const body=request.postDataJSON();writes.push({path,body});
  if(lose){lose=false;return route.abort('failed');}
  operations.set(body.client_token,{operation_type:'create',workflow_id:'wf-1',client_token:body.client_token,request_digest:digest});return send({workflow:summary});
 });
 page.route(origin+'/api/platform/v1/workflows/wf-1/events**',route=>route.fulfill({json:{ok:true,events:[],next_cursor:0}}));
 return {reads,writes,accountB(){account='B';},holdNext(){hold=true;return new Promise(done=>ready=done);},release(){release();}};
}
async function cookie(context,value){await context.addCookies([{name:'fleet_session',value,url:origin,httpOnly:true,sameSite:'Lax'}]);}
async function ready(page){await page.locator('.console-layout:not([hidden]) [data-step="review"]').waitFor();}
async function navigate(page,path){await page.evaluate(path=>window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path}})),path);}
async function overflow(page){assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);}
(async()=>{
 const browser=await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL||'chrome',headless:true});
 try {
  for(const width of [1440,390]) {
   const context=await browser.newContext({viewport:{width,height:1050}});await cookie(context,fixture.cookie_a);
   await context.addInitScript(()=>{const now=Date.now.bind(Date);let shift=0;Date.now=()=>now()+shift;window.advanceSessionCheck=()=>{shift+=60001;window.dispatchEvent(new Event('focus'));};});
   const page=await context.newPage();page.setDefaultTimeout(12000);const errors=[];page.on('pageerror',error=>errors.push(error.message));const net=network(page);
   assert.equal((await page.goto(origin+'/collaboration/wf-1',{waitUntil:'domcontentloaded'})).status(),200);await ready(page);
   assert.equal(await page.getByRole('heading',{level:1,name:'协作工作台',exact:true}).count(),1);
   assert.equal(await page.locator('.collaboration-view h1').count(),0);
   await page.waitForFunction(()=>document.querySelector('[data-collaboration-entry]').hidden===false);
   assert.equal(await page.locator('[data-collaboration-entry]').getAttribute('aria-current'),'page');
   await page.reload({waitUntil:'domcontentloaded'});await ready(page);assert.equal(net.writes.length,0);
   await navigate(page,'/plugins');await page.waitForFunction(()=>document.body.dataset.page==='plugins');
   await page.goBack();await ready(page);assert.equal(new URL(page.url()).pathname,'/collaboration/wf-1');
   await page.getByRole('button',{name:'创建协作流程',exact:true}).click();await page.getByRole('button',{name:'使用原标识重试此操作',exact:true}).waitFor();
   const original=structuredClone(net.writes[0]);assert.equal(original.body.expected_policy_revision,2);
   await page.reload({waitUntil:'domcontentloaded'});await ready(page);await page.getByRole('button',{name:'使用原标识重试此操作',exact:true}).waitFor();assert.equal(net.writes.length,1,'direct reload cannot resend');
   await navigate(page,'/plugins');await page.goBack();await ready(page);await page.getByRole('button',{name:'使用原标识重试此操作',exact:true}).waitFor();assert.equal(net.writes.length,1,'cached route resume is GET-only');
   await page.screenshot({path:'/tmp/collaboration-shell-'+width+'.png',fullPage:true});await overflow(page);
   const held=net.holdNext();await page.getByRole('button',{name:'刷新协作流程',exact:true}).click();await held;
   net.accountB();await cookie(context,fixture.cookie_b);
   await Promise.all([page.waitForEvent('domcontentloaded'),page.evaluate(()=>window.advanceSessionCheck())]);net.release();await ready(page);
   await page.getByText('B 私有节点',{exact:true}).waitFor();assert.equal(await page.getByText('A 私有节点',{exact:true}).count(),0);
   assert.equal(await page.getByRole('button',{name:'使用原标识重试此操作',exact:true}).count(),0,'new account has no prior recovery action');
   assert.equal(await page.evaluate(()=>Object.keys(sessionStorage).filter(key=>key.startsWith('fleet.collaboration')).length),0,'shell revocation clears account recovery');
   assert.equal(net.writes.length,1,'identity switch never resends old mutation');assert.deepEqual(errors,[]);await overflow(page);await context.close();
  }
  for(const empty of [false,true]) {
   const context=await browser.newContext({viewport:{width:390,height:950}});await cookie(context,fixture.cookie_a);const page=await context.newPage();page.setDefaultTimeout(12000);
   const net=network(page,{enabled:empty,empty});await page.goto(origin+'/collaboration/wf-1',{waitUntil:'domcontentloaded'});
   if(empty)await ready(page);else await page.getByText('协作工作台尚未启用。',{exact:true}).waitFor();
   assert.equal(await page.getByRole('button',{name:'创建协作流程',exact:true}).count(),0,'disabled or empty catalogue has no create action');
   if(!empty){assert.ok(net.reads.every(path=>path.endsWith('/capabilities')));assert.equal(await page.locator('[data-collaboration-entry]').evaluate(node=>node.hidden),true);}
   assert.equal(net.writes.length,0);await context.close();
  }
  console.log('Production collaboration shell Chrome1440/390: direct refresh, navigation, GET-only recovery, account isolation, gate-off and empty templates passed');
 } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
