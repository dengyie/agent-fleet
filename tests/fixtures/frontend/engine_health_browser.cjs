const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const fs = require('node:fs');
const [origin] = process.argv.slice(2);
const digest = 'a'.repeat(64), time = '2026-12-02T00:00:00.000Z';
const summary = {workflow_id:'wf-1',workspace_id:'ws-1',template_id:'coding-delivery',template_revision:1,
  execution_state:'queued',validation_state:'not_requested',acceptance_state:'not_requested',revision:1,
  reason_code:null,created_at:time,updated_at:time};
const step = {step_key:'review',generation:1,kind:'coding_task',execution_state:'pending',
  validation_state:'not_requested',subject_digest:null,reason_code:null,outputs:[],evidence:[],
  target_ref:null,node_label:null,executor_ref:null,source_session_ref:null,input_refs:[],input_sources:[],inputs_resolved:false};
const workflow = {...summary,delivery_state:'in_progress',delivery_digest:digest,budget:[],cancel_requested:false,
  pause_requested:false,admission_mode:'open',definition_digest:digest,source_session_ref:null,input_refs:[],steps:[step],
  execution_ready:false,readiness_code:'registration_required'};
const proposal = {node_id:'node-a <img src=x onerror=alert(1)>',account_ref:'pa_123',family:'agy',observation_revision:'1',
  observation_digest:digest,policy_priority:1,held_slots:0,capacity:2,received_s:1796169600,quota_state:'ok',unknown_quota_acknowledged:false};

(async () => {
  const browser = await chromium.launch({channel: process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless:true});
  const evidence = [];
  try {
    for (const width of [1440,390]) {
      const context = await browser.newContext({viewport:{width,height:1000}}), page = await context.newPage();
      page.setDefaultTimeout(10000);
      const errors=[], reads=[], writes=[];
      page.on('pageerror', error => errors.push(error.message));
      let mode='unknown', release=null;
      await page.route(origin+'/api/**', async route => {
        const request=route.request(), url=new URL(request.url()), path=url.pathname;
        const send = json => route.fulfill({json:{ok:true,...json}});
        if (path === '/api/platform/v1/workflows/wf-1/events' && request.method() === 'GET') {
          return send({events:[],next_cursor:0});
        }
        if (path.endsWith('/engine-health/explain')) {
          assert.equal(request.method(),'GET','engine explanation is read-only');
          reads.push(Object.fromEntries(url.searchParams));
          assert.deepEqual(Object.fromEntries(url.searchParams),{workspace_id:'ws-1',definition_digest:digest,step_key:'review'});
          if (mode === 'held') await new Promise(resolve => {release=resolve;});
          if (mode === 'disabled') return route.fulfill({status:404,json:{ok:false,error:'not_found',detail:'PRIVATE INTERNAL TEXT'}});
          if (mode === 'unavailable') return route.fulfill({status:503,json:{ok:false,error:'engine_health_unavailable',detail:'PRIVATE INTERNAL TEXT'}});
          if (mode === 'forbidden') return route.fulfill({status:403,json:{ok:false,error:'forbidden',detail:'PRIVATE INTERNAL TEXT'}});
          if (mode === 'empty') return send({explanation:{selected:null,proposals:[],exclusions:[]}});
          if (mode === 'selected' || mode === 'held') return send({explanation:{selected:proposal,proposals:[proposal],exclusions:[]}});
          return send({explanation:{selected:null,proposals:[],exclusions:[
            {node_id:'node-unknown',account_ref:'pa_123',reason_code:'engine_quota_unknown'},
            {node_id:'node-health',account_ref:'pa_456',reason_code:'engine_unhealthy'},
            {node_id:null,account_ref:null,reason_code:'owner_forbidden'},
          ]}});
        }
        if (path.startsWith('/api/platform/v1/collaboration/') && ['GET','HEAD'].includes(request.method())) {
          if (path.endsWith('/capabilities')) return send({capabilities:{enabled:true,can_create:false,can_control:false,can_accept:false}});
          if (path.endsWith('/templates')) return send({templates:[]});
          if (path.endsWith('/workflows')) return send({workflows:[summary],next_cursor:null});
          if (path.endsWith('/wf-1')) return send({workflow});
        }
        if (request.method() !== 'GET') writes.push(path);
        return route.fulfill({status:404,json:{ok:false,error:'not_found',detail:'unexpected'}});
      });
      await page.goto(origin+'/config.js');
      await page.setContent('<!doctype html><html lang="zh-CN"><head><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/assets/styles/app.css"></head><body><main id="target"></main></body></html>');
      await page.evaluate(async () => {
        window.FleetConfig={apiBaseUrl:'/api'};
        await import('/assets/ui/EmptyState.js');
        const api=await import('/assets/api/client.js'), {mountCollaboration}=await import('/assets/views/collaboration.js');
        window.identity=new AbortController();
        window.view=mountCollaboration(document.querySelector('#target'),{api,account:{id:'owner'},identitySignal:identity.signal,
          initialWorkflowId:'wf-1',journal:{read:async()=>null,revoke(){},clear:async()=>{},save:async()=>true}});
      });
      const open=page.getByRole('button',{name:'查看选机依据',exact:true});
      await open.waitFor(); assert.equal(reads.length,0,'no health read on mount');
      await open.click(); await page.getByText('额度未知，无法自动选择',{exact:true}).waitFor();
      await page.getByText('引擎健康状况未知或不满足要求',{exact:true}).waitFor();
      assert.equal(await page.locator('.engine-health-panel').getByText('当前账号没有此候选的访问权限',{exact:true}).count(),1);
      assert.equal(await page.locator('.engine-health-panel strong').filter({hasText:'other-owner'}).count(),0);
      mode='selected'; await open.click(); await page.getByText('首位候选 · '+proposal.node_id,{exact:true}).waitFor();
      assert.equal(await page.locator('.engine-health-panel img, .engine-health-panel script').count(),0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      await page.screenshot({path:'/tmp/agent-fleet-engine-health-'+width+'.png',fullPage:true});
      for (const next of ['empty','disabled','unavailable','forbidden']) {
        mode=next; await open.click();
        const expected={empty:'暂无候选事实',disabled:'选机解释尚未启用，或此步骤没有可信注册。',
          unavailable:'暂时无法核对选机依据，请稍后重新打开。',forbidden:'当前账号无法读取此步骤的选机依据。'}[next];
        await page.getByText(expected,{exact:true}).waitFor();
        assert.equal(await page.locator('.engine-health-panel').getByText(proposal.node_id,{exact:false}).count(),0);
        assert.equal((await page.locator('.engine-health-panel').innerText()).includes('PRIVATE'),false);
      }
      mode='held'; await open.click();
      while (!release) await new Promise(resolve=>setTimeout(resolve,5));
      await page.evaluate(()=>view.suspend()); release();
      await page.waitForTimeout(80); const count=reads.length;
      await page.evaluate(()=>view.resume()); await open.waitFor();
      assert.equal(reads.length,count,'resume has no automatic explanation read');
      assert.equal(await page.locator('.engine-health-panel:visible').count(),0);
      release=null; mode='held'; await open.click();
      while (!release) await new Promise(resolve=>setTimeout(resolve,5));
      await page.evaluate(()=>identity.abort()); release();
      await page.waitForTimeout(80);
      assert.equal(await page.locator('.engine-health-panel:visible').count(),0,'identity removes late candidate identities');
      assert.equal((await page.locator('body').innerText()).includes(proposal.node_id),false);
      assert.equal(writes.length,0); assert.deepEqual(errors,[]);
      evidence.push({width,reads:reads.length,businessPosts:writes.length,errors});
      await context.close();
    }
    fs.writeFileSync('/tmp/agent-fleet-engine-health-browser.json',JSON.stringify(evidence,null,2));
    console.log('engine health Chrome1440/390 passed',JSON.stringify(evidence));
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
