const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const fs = require('node:fs');
const [origin,scenario,sessionId,accountId,itemId,revision] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL || 'chrome',headless:true});
  fs.mkdirSync('/tmp/fleet-prompt-queue', {recursive:true});
  try {
    if (scenario === 'http-recovery') {
      for (const width of [1440,390]) {
        const page=await browser.newPage({viewport:{width,height:950}});page.setDefaultTimeout(8000);
        const errors=[],writes=[],lookups=[];page.on('pageerror',error=>errors.push(error.message));
        page.on('request',request=>{if(request.method()!=='POST')return;
          if(/\/prompt-queue\/operations\/lookup$/.test(request.url()))lookups.push(request.postDataJSON());
          if(/\/prompt-queue\/(?:items|mutations)$|\/messages$/.test(request.url()))writes.push(request.url());});
        await page.route('**/api/operator/session',async route=>{const response=await route.fetch(),body=await response.json();await route.fulfill({response,json:{...body,authenticated:true,user:{id:accountId,role:'admin',name:'Queue Owner'}}});});
        await page.goto(origin+'/config.js');
        await page.evaluate(async ({sessionId,accountId,itemId,revision})=>{const {createQueueJournal}=await import('/assets/views/agent-chat/queue-journal.js');
          const journal=createQueueJournal({apiOrigin:location.origin+'/api',accountId,sessionId});
          await journal.setDraft('尚未发送的私人草稿');
          await journal.saveOperation({kind:'submission',body:{client_token:'http-original-submit',text:'原始提交内容'}});
          await journal.saveOperation({kind:'mutation',body:{request_id:'http-original-mutation',expected_revision:revision,action:{type:'pause',item_id:itemId}}});
        },{sessionId,accountId,itemId,revision});
        await page.goto(origin+'/session/'+sessionId+'?view=chat');
        await page.getByText('原始提交内容',{exact:true}).waitFor();
        await page.waitForFunction(()=>{const button=document.querySelector('[aria-label="加入待发队列"]');return button&&!button.disabled;});
        assert.equal(lookups.length,2,'both frozen submission and mutation must use original read-only lookup');
        assert.deepEqual(lookups,[{client_token:'http-original-submit'},{request_id:'http-original-mutation'}]);
        assert.deepEqual(writes,[],'mount must not replay either business POST');
        assert.equal(await page.getByLabel('给电脑 Agent 的消息').inputValue(),'尚未发送的私人草稿');
        await page.reload();await page.getByText('原始提交内容',{exact:true}).waitFor();
        assert.deepEqual(writes,[],'refresh must not replay business writes');
        assert.equal(lookups.length,2,'accepted local operations should be retired after read-only recovery');
        assert.equal(await page.getByLabel('给电脑 Agent 的消息').inputValue(),'尚未发送的私人草稿');
        if (width === 390) {
          for (const [phase,label] of [['committed','命令已创建，等待节点回执'],['accepted','节点已接收，等待执行'],['executing','正在执行'],['appended','结果未知，后续消息已阻塞']]) {
            const result=await page.request.post(origin+'/_fixture/queue-phase',{data:{phase}});assert.equal(result.status(),200);
            await page.getByRole('button',{name:'刷新队列',exact:true}).click();
            await page.locator('.native-queue-item-status').filter({hasText:label}).waitFor();
            assert.equal(await page.getByText('本回合已完成',{exact:true}).count(),0,'node receipt cannot stand in for ended-turn evidence');
          }
          assert.deepEqual(writes,[],'receipt refreshes must never create a business write');
        }
        assert.deepEqual(errors,[]);await page.close();
      }
      return;
    }
    for (const width of [1440,390]) {
      const page = await browser.newPage({viewport:{width,height:950}});page.setDefaultTimeout(6000);
      const errors=[];page.on('pageerror',error=>errors.push(error.message));
      await page.goto(origin + '/config.js');
      await page.setContent('<!doctype html><html><head><link rel="stylesheet" href="/assets/styles/app.css"></head><body data-page="agent-chat"><div class="console-main"><div class="console-content"><div id="route-view"></div></div></div></body></html>');
      await page.evaluate(async () => {
        const {createPromptQueueController,queueItemLabel}=await import('/assets/views/agent-chat/prompt-queue.js');
        const {createQueueJournal}=await import('/assets/views/agent-chat/queue-journal.js');
        const {mountAgentChat}=await import('/assets/views/agent-chat.js');
        await import('/assets/ui/ChatPromptInput.js');
        await import('/assets/ui/AutoScrollAnchor.js');
        const host=document.getElementById('route-view');window.FleetConfig={apiBaseUrl:'/api'};
        const mk=(id,text)=>({item_id:id,state:'pending',text,body_revision:1,command_id:null,created_at:'2026-12-01T00:00:00Z',updated_at:'2026-12-01T00:00:00Z',expires_at:'2026-12-02T00:00:00Z',terminal_at:null,reason_code:'',allowed_actions:['edit','move','cancel','pause']});
        let snap={schema_version:1,session_id:'queue-browser',revision:'1',capabilities:{enqueue:true,edit:true,move:true,cancel:true,pause:true,resume:true,acknowledge_failure:false},barrier:{code:'session_busy',command_id:null},active:null,items:[mk('pqi_a','第一条待发'),mk('pqi_b','第二条待发')]};
        const writes=[];let lookups=0;
        const service={async read(){return structuredClone(snap);},async lookup(body){lookups++;return {item:{...mk('pqi_recovered','持久化原操作'),state:'pending'},revision:'1',replayed:true};},
          async submit(body){writes.push({kind:'submit',body});const item=mk('pqi_new',body.text);snap.items.push(item);snap.revision=String(BigInt(snap.revision)+1n);return {item,revision:snap.revision,replayed:false};},
          async mutate(body){writes.push({kind:'mutate',body});if(body.action.type==='cancel'&&body.action.item_id==='pqi_a'){const error=Object.assign(new Error('already committed'),{status:409,code:'queue_already_committed'});throw error;}
            const rows=snap.items,found=rows.find(row=>row.item_id===body.action.item_id);if(found){if(body.action.type==='edit'){found.text=body.action.text;found.body_revision++;}if(body.action.type==='pause'){found.state='paused';found.allowed_actions=['edit','move','cancel','resume'];}if(body.action.type==='resume'){found.state='pending';found.allowed_actions=['edit','move','cancel','pause'];}if(body.action.type==='cancel'){found.state='cancelled';found.allowed_actions=[];}if(body.action.type==='move'){rows.splice(rows.indexOf(found),1);const before=rows.findIndex(row=>row.item_id===body.action.before_id);rows.splice(before<0?rows.length:before,0,found);}}
            snap.revision=String(BigInt(snap.revision)+1n);return {receipt:{request_id:body.request_id,outcome:'accepted',applied_revision:snap.revision},snapshot:structuredClone(snap)};},
          async history(){return {schema_version:1,session_id:'queue-browser',items:[],next_cursor:null};}};
        const journal=createQueueJournal({apiOrigin:location.origin+'/api',accountId:'browser-user-a',sessionId:'queue-browser'});
        const api={getSession:async id=>({session:{session_id:id,machine_id:'m1',agent_family:'codex',managed:true,current_state:'running',allowed_actions:[],control_capability:'unavailable',input_capabilities:{queue:{supported:true,available:true,schema_version:1,reason_code:'session_busy'}}}}),
          getSessionEvents:async()=>({events:[],has_more:false,next_cursor:'0',before_cursor:'0'}),
          getPromptQueue:(id,options)=>service.read(options),submitPromptQueue:(id,body,options)=>service.submit(body,options),
          mutatePromptQueue:(id,body,options)=>service.mutate(body,options),lookupPromptQueueOperation:(id,body,options)=>service.lookup(body,options),
          getPromptQueueHistory:(id,options)=>service.history(options),sendSessionMessage:async()=>{throw new Error('legacy direct fallback called');}};
        const store={getState:()=>({status:{features:{append_user_turn:true}},sessionSummaries:{},tasks:{}}),subscribe:()=>()=>{}};
        const dispose=mountAgentChat(host,{sessionId:'queue-browser',api,account:{id:'browser-user-a'},store});
        window.__promptQueue={dispose,journal,writes,service,queueItemLabel,async createOtherAccount(){const other=createQueueJournal({apiOrigin:location.origin+'/api',accountId:'browser-user-b',sessionId:'queue-browser'});return other.read();},
          async createRecovered(){const saved={kind:'submission',body:{client_token:'restored-original',text:'恢复的原内容'}};await journal.saveOperation(saved);const read=await journal.read();
            const recovery=createPromptQueueController({sessionId:'queue-browser',service,journal:{...journal,async read(){return {...read,durable:true};}},interval:100000});await recovery.mount({supported:true,available:true,reason_code:''});recovery.dispose();return {lookups};}};
      });
      const input=page.getByLabel('给电脑 Agent 的消息');await input.fill('第三条 busy 时也能入队');await input.press('Enter');
      await page.getByText('第三条 busy 时也能入队',{exact:true}).waitFor();
      assert.equal(await page.evaluate(()=>window.__promptQueue.writes.filter(x=>x.kind==='submit').length),1);
      await page.getByRole('button',{name:'编辑',exact:true}).first().click();
      const editor=page.getByLabel('编辑待发消息');await editor.fill('已编辑第一条');await page.getByRole('button',{name:'保存修改'}).click();
      await page.getByText('已编辑第一条',{exact:true}).waitFor();
      const moveDown=page.locator('[data-queue-focus="down-pqi_a"]');await moveDown.focus();await page.keyboard.press('Enter');
      await page.waitForFunction(()=>document.querySelector('.native-queue-items').firstElementChild?.dataset.itemId==='pqi_b');
      const a=page.locator('[data-item-id="pqi_a"]');
      await a.getByRole('button',{name:'暂停',exact:true}).click();await a.getByRole('button',{name:'恢复',exact:true}).waitFor();
      await a.getByRole('button',{name:'恢复',exact:true}).click();await a.getByRole('button',{name:'暂停',exact:true}).waitFor();
      await a.getByRole('button',{name:'取消待发',exact:true}).click();
      await page.getByText(/消息已生成原命令，无法再取消或编辑/).waitFor();
      await page.evaluate(async()=>{const other=await window.__promptQueue.createOtherAccount();if(other.draft||other.operations.length)throw new Error('different account restored private queue text');
        const result=await window.__promptQueue.createRecovered();if(result.lookups<1)throw new Error('original operation was not read through lookup');
        if(window.__promptQueue.writes.length!==6)throw new Error('restoration caused an additional write');});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'queue should fit responsive viewport');
      assert.deepEqual(errors,[]);
      await page.screenshot({path:'/tmp/fleet-prompt-queue/queue-'+width+'.png',fullPage:true});
      await page.evaluate(async()=>{
        const {createQueueJournal}=await import('/assets/views/agent-chat/queue-journal.js');
        const {createPromptQueueController}=await import('/assets/views/agent-chat/prompt-queue.js');
        const accountId='race-account',sessionId='race-session';
        const journal=createQueueJournal({apiOrigin:location.origin+'/api',accountId,sessionId});
        const pending=journal.setDraft('late private write');const clearing=journal.clearAccount();await Promise.all([pending,clearing]);
        const restored=createQueueJournal({apiOrigin:location.origin+'/api',accountId,sessionId});
        const clean=await restored.read();if(clean.draft||clean.operations.length)throw new Error('revoked late write resurrected plaintext');
        const local=window.__promptQueue.journal;await local.setDraft('account private draft');
        window.dispatchEvent(new Event('fleet-auth-required'));await new Promise(resolve=>setTimeout(resolve,0));
        const check=createQueueJournal({apiOrigin:location.origin+'/api',accountId:'browser-user-a',sessionId:'queue-browser'});
        const after=await check.read();if(after.draft||after.operations.length)throw new Error('authentication loss retained sensitive local text');
        if(document.querySelector('[aria-label="给电脑 Agent 的消息"]').value)throw new Error('authentication loss retained visible draft');
        const revokeJournal=createQueueJournal({apiOrigin:location.origin+'/api',accountId:'new-account',sessionId:'late-view'});
        let release;const held=new Promise(resolve=>release=resolve);let updates=0;
        const late=createPromptQueueController({sessionId:'late-view',journal:revokeJournal,interval:100000,service:{read:()=>held},onChange:()=>updates++});
        const mounting=late.mount({supported:true,available:true,schema_version:1});await new Promise(resolve=>setTimeout(resolve,0));late.dispose();const count=updates;
        release({session_id:'late-view',revision:'1',items:[],active:null,capabilities:{enqueue:true},barrier:null});await mounting;
        if(updates!==count||late.getState().snapshot)throw new Error('disposed late view published another session response');
        window.__promptQueue.dispose();
      });await page.close();
    }
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
