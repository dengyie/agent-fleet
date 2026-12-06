const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.FLEET_PLAYWRIGHT_MODULE);
const [origin,scenario]=process.argv.slice(2),evidence=process.env.FLEET_WORKBENCH_JOURNAL_EVIDENCE;
const boot=async page=>{
  await page.goto(origin+'/__workbench_journal__');
  await page.evaluate(async()=>{
    const scopes=await import('/frontend/assets/views/workbench/scope.js');
    const journals=await import('/frontend/assets/views/workbench/journal.js');
    const pending=await import('/frontend/assets/views/workbench/pending-operations.js');
    window.W={...scopes,...journals,...pending};
    window.ref=n=>({kind:'platform',id:'wb1_'+String(n).padStart(64,'A')});
    window.make=(n=1,accountId='account-a',apiOrigin=location.origin+'/api',options={})=>W.createWorkbenchJournal({scope:W.createWorkbenchScope({apiOrigin,accountId,ref:ref(n)}),...options});
    window.op=(token='original',text='Frozen')=>({protocol:'platform_turn',ref:ref(1),payload:{text,client_token:token},createdAt:1796169600000});
    window.dump=()=>new Promise((resolve,reject)=>{const request=indexedDB.open('fleet-workbench-v1',1);request.onerror=()=>reject(request.error);request.onsuccess=async()=>{const db=request.result,result={};for(const name of db.objectStoreNames){result[name]=await new Promise((done,fail)=>{const tx=db.transaction(name),r=tx.objectStore(name).getAll();r.onsuccess=()=>done(r.result);r.onerror=()=>fail(r.error);});}db.close();resolve(result);};});
  });
};
async function isolation(page,context){
  await page.evaluate(async()=>{
    window.j=make();await j.writeDraft('Account A',{expectedRevision:0});
    const other=make(1,'account-b');if((await other.readDraft()).text!=='')throw Error('account isolation');
    const base=make(1,'account-a',location.origin+'/proxy/api');if((await base.readDraft()).text!=='')throw Error('base isolation');
    const native=W.createWorkbenchJournal({scope:W.createWorkbenchScope({apiOrigin:location.origin+'/api',accountId:'account-a',ref:{...ref(1),kind:'native'}})});if((await native.readDraft()).text!=='')throw Error('typed isolation');
    other.dispose();base.dispose();native.dispose();j.dispose();
  });
  await boot(page);
  const value=await page.evaluate(async()=>{const j=make(),draft=await j.readDraft(),data=await dump();j.dispose();return {draft,data};});
  assert.equal(value.draft.text,'Account A');assert.equal(value.draft.durable,true);
  assert.deepEqual(Object.keys(value.data).sort(),['drafts','pane_layouts','pending_operations','read_positions']);
  assert.equal(JSON.stringify(value.data).includes('raw-session'),false);
  await page.evaluate(async()=>{const j=make();await j.writeLayout({refs:[ref(1),ref(2)],activeRef:ref(2)},{expectedRevision:0});await j.writePosition({cursor:'42',offset:12,following:false},{expectedRevision:0});j.dispose();});
  await boot(page);assert.equal(await page.evaluate(async()=>{const j=make(),l=await j.readLayout(),p=await j.readPosition();j.dispose();return l.refs.length===2&&l.activeRef.id===ref(2).id&&p.position.cursor==='42';}),true);
}
async function cas(page,context){
  const other=await context.newPage();await boot(other);
  await page.evaluate(async()=>{window.j=make();await j.readDraft();await j.writeDraft('First tab',{expectedRevision:0});});
  const conflict=await other.evaluate(async()=>{window.j=make();return j.writeDraft('Second tab',{expectedRevision:0});});
  assert.equal(conflict.ok,false);assert.equal(conflict.reason,'revision_conflict');
  assert.equal(await other.evaluate(async()=>(await j.readDraft()).text),'Second tab','conflicting attempted text stays visible in memory');
  assert.equal(await page.evaluate(async()=>(await j.readDraft()).text),'First tab');
  const writes=await Promise.all([page.evaluate(()=>j.writeDraft('Winner A',{expectedRevision:1})),other.evaluate(()=>j.writeDraft('Winner B',{expectedRevision:1}))]);
  assert.equal(writes.filter(result=>result.ok).length,1,'CAS has one winner across tabs');
  const layout=await page.evaluate(()=>j.writeLayout({refs:[ref(1)],activeRef:ref(1)},{expectedRevision:0}));assert.equal(layout.ok,true);
  const layoutConflict=await other.evaluate(()=>j.writeLayout({refs:[ref(2)],activeRef:ref(2)},{expectedRevision:0}));assert.equal(layoutConflict.reason,'revision_conflict');
  assert.equal(await other.evaluate(async()=>(await j.readLayout()).refs[0].id===ref(2).id),true,'attempted layout retained in memory');
  await page.evaluate(()=>j.writePosition({cursor:'10',offset:0,following:true},{expectedRevision:0}));
  const positionConflict=await other.evaluate(()=>j.writePosition({cursor:'11',offset:2,following:false},{expectedRevision:0}));assert.equal(positionConflict.reason,'revision_conflict');
  assert.equal(await other.evaluate(async()=>(await j.readPosition()).position.cursor),'11','attempted position retained in memory');
  await page.evaluate(()=>j.dispose());await other.evaluate(()=>j.dispose());await other.close();
}
async function quota(page){
  const result=await page.evaluate(async()=>{
    const journals=[];for(let i=0;i<100;i++){const j=make(i+1);journals.push(j);const r=await j.writeDraft('草稿',{expectedRevision:0});if(!r.ok)throw Error(JSON.stringify(r));}
    const extra=make(101),full=await extra.writeDraft('Must remain in memory',{expectedRevision:0});
    const memory=(await extra.readDraft()).text;
    const pending=await extra.saveOperation({...op('unknown-original'),ref:ref(101)});
    const huge=await journals[0].writeDraft('😀'.repeat(524289),{expectedRevision:1});
    const frozen=await extra.readOperations(),data=await dump();for(const j of journals)j.dispose();extra.dispose();
    return {full,memory,pending,huge,count:data.drafts.filter(x=>x.text).length,operations:frozen.operations};
  });
  assert.equal(result.full.reason,'draft_quota');assert.equal(result.memory,'Must remain in memory');assert.equal(result.count,100);
  assert.equal(result.huge.reason,'draft_quota');assert.equal(result.pending.ok,true);assert.equal(result.operations.length,1,'quota never drops uncertain operations');
}
async function pending(page){
  const first=await page.evaluate(async()=>{
    window.j=make();await j.writeDraft('Newer draft',{expectedRevision:0});await j.saveOperation(op());
    const immutable=await j.saveOperation(op('original','Changed payload'));
    let post=0;const r=W.createWorkbenchRecovery({journal:j,receipts:{platform_turn:{method:'POST',read(){post++;throw Error('not GET');}}}});
    await r.recover();r.dispose();return {immutable,post,record:(await j.readOperations()).operations[0]};
  });
  assert.equal(first.immutable.reason,'operation_identity_conflict');assert.equal(first.record.recoveryState,'unknown_unsupported');assert.equal(first.post,0);
  await boot(page);
  const result=await page.evaluate(async()=>{
    window.j=make();let release,reads=0;window.r=W.createWorkbenchRecovery({journal:j,receipts:{platform_turn:{method:'GET',read:({signal})=>{reads++;return new Promise(resolve=>{release=resolve;});}}}});
    const recovering=r.recover();while(!release)await new Promise(resolve=>setTimeout(resolve,0));
    await j.confirmOperation('platform_turn:original');release({state:'not_found'});await recovering;
    const record=(await j.readOperations()).operations[0],draft=await j.readDraft();r.dispose();j.dispose();return {record,draft,reads};
  });
  assert.equal(result.reads,1);assert.equal(result.record.recoveryState,'confirmed');assert.equal(result.draft.text,'Newer draft');
  await boot(page);assert.equal(await page.evaluate(async()=>{const j=make(),r=await j.readOperations();j.dispose();return r.operations[0].recoveryState;}),'confirmed');
  const getReceipt=await page.evaluate(async()=>{const j=make();await j.saveOperation(op('real-get'));
    const recovery=W.createWorkbenchRecovery({journal:j,receipts:{platform_turn:{method:'GET',read:async({token,signal})=>{
      const response=await fetch('/__workbench_receipt__?token='+encodeURIComponent(token),{method:'GET',signal});return response.json();
    }}}});
    await recovery.recover();const record=(await j.readOperations()).operations.find(row=>row.id==='platform_turn:real-get');recovery.dispose();j.dispose();return record;
  });assert.equal(getReceipt.recoveryState,'confirmed','source receipt uses a real GET and binds frozen token/payload/ref');
  const data=await page.evaluate(()=>dump());assert.equal(JSON.stringify(data).includes('Changed payload'),false);
}
async function revocation(page,context){
  const other=await context.newPage();await boot(other);
  await page.evaluate(async()=>{window.j=make();await j.writeDraft('Sensitive',{expectedRevision:0});await j.saveOperation(op());await j.writeLayout({refs:[ref(1)],activeRef:ref(1)},{expectedRevision:0});await j.writePosition({cursor:'9',offset:3,following:false},{expectedRevision:0});});
  await other.evaluate(async()=>{window.revoked=false;window.j=make(1,'account-a',location.origin+'/api',{onRevoke(){window.revoked=true;window.cached=null;document.querySelector('main').textContent='';}});window.cached=await j.readDraft();document.querySelector('main').textContent=cached.text;});
  assert.equal(await other.evaluate(()=>cached.text),'Sensitive');
  assert.equal(await page.evaluate(()=>W.clearWorkbenchJournalAccount({apiOrigin:location.origin+'/api',accountId:'account-a'})),true);
  await other.waitForFunction(()=>window.revoked===true);
  assert.equal(await other.locator('main').textContent(),'','revocation subscription immediately clears rendered private text');
  assert.equal(await other.evaluate(()=>cached),null,'revocation clears caller-owned cached DTO');
  assert.equal(await other.evaluate(async()=>(await j.readDraft()).text),'');
  assert.equal((await other.evaluate(()=>j.writeDraft('Late old tab',{expectedRevision:1}))).reason,'identity_revoked');
  assert.equal(await other.evaluate(async()=>{const j=make(),data=await j.readOperations(),draft=await j.readDraft(),layout=await j.readLayout();j.dispose();return data.operations.length===0&&draft.text===''&&layout.refs.length===0;}),true);
  assert.equal(await page.evaluate(async()=>{const data=await dump();return Object.values(data).every(rows=>rows.length===0);}),true);
  await other.close();
}
async function failedCleanup(page,context){
  await page.evaluate(async()=>{const j=make();await j.writeDraft('Do not resurrect',{expectedRevision:0});await j.saveOperation(op());j.dispose();});
  const cleared=await page.evaluate(()=>W.clearWorkbenchJournalAccount({apiOrigin:location.origin+'/api',accountId:'account-a',indexedDB:{open(){return {};}},timeoutMs:100}));
  assert.equal(cleared,false);await boot(page);
  const blocked=await page.evaluate(async()=>{window.j=make();return {draft:await j.readDraft(),operations:await j.readOperations(),status:j.status()};});
  assert.equal(blocked.draft.text,'');assert.equal(blocked.operations.operations.length,0);assert.equal(blocked.status.durable,false);
  assert.equal(await page.evaluate(()=>W.clearWorkbenchJournalAccount({apiOrigin:location.origin+'/api',accountId:'account-a'})),true);
  await boot(page);assert.equal(await page.evaluate(async()=>{const j=make(),r=await j.readDraft();j.dispose();return r.text;}),'');
}
async function cleanupRace(page,context){
  await page.evaluate(async()=>{
    const j=make();await j.writeDraft('Old lifecycle',{expectedRevision:0});j.dispose();
    let release;const held={open(...args){const real=indexedDB.open(...args),proxy={};real.onupgradeneeded=e=>proxy.onupgradeneeded?.(e);real.onerror=e=>proxy.onerror?.(e);real.onblocked=e=>proxy.onblocked?.(e);real.onsuccess=()=>{proxy.result=real.result;release=()=>proxy.onsuccess?.();};return proxy;}};
    window.firstClear=W.clearWorkbenchJournalAccount({apiOrigin:location.origin+'/api',accountId:'account-a',indexedDB:held});
    while(!release)await new Promise(resolve=>setTimeout(resolve,0));window.releaseClear=release;
    if(!await W.clearWorkbenchJournalAccount({apiOrigin:location.origin+'/api',accountId:'account-a'}))throw Error('new clear failed');
    window.fresh=make();await fresh.writeDraft('New lifecycle',{expectedRevision:0});
  });
  const result=await page.evaluate(async()=>{releaseClear();const old=await firstClear;return {old,draft:await fresh.readDraft()};});
  assert.equal(result.old,false);assert.equal(result.draft.text,'New lifecycle');assert.equal(result.draft.durable,true);
  await boot(page);assert.equal(await page.evaluate(async()=>{const j=make(),r=await j.readDraft();j.dispose();return r.text;}),'New lifecycle');
}
async function atomic(page){
  const result=await page.evaluate(async()=>{
    const j=make();await j.writeDraft('Original',{expectedRevision:0});
    const conflict=await j.beginOperation(op('conflict'),{draftText:'Attempted',expectedDraftRevision:0});
    const before=await dump();
    const saved=await j.beginOperation(op('accepted','Sent'),{draftText:'Sent',expectedDraftRevision:1});
    const after=await dump();j.dispose();return {conflict,saved,before,after};
  });
  assert.equal(result.conflict.reason,'revision_conflict');assert.equal(result.before.pending_operations.length,0);
  assert.equal(result.before.drafts.find(r=>r.ref)?.text,'Original');
  assert.equal(result.saved.ok,true);assert.equal(result.after.pending_operations.length,1);assert.equal(result.after.drafts.find(r=>r.ref)?.text,'Sent');
  const failed=await page.evaluate(async()=>{
    const scope=W.createWorkbenchScope({apiOrigin:location.origin+'/failed/api',accountId:'account-a',ref:ref(1)}),j=W.createWorkbenchJournal({scope,indexedDB:{open(){throw Error('fixture unavailable');}}});
    const result=await j.beginOperation(op('kept','Failed persistence'),{draftText:'Failed persistence',expectedDraftRevision:0});
    const draft=await j.readDraft(),pending=await j.readOperations();j.dispose();return {result,draft,pending};
  });
  assert.equal(failed.result.ok,true);assert.equal(failed.result.durable,false);assert.equal(failed.draft.text,'Failed persistence');assert.equal(failed.pending.operations.length,1);
}
(async()=>{const browser=await chromium.launch({channel:'chrome',headless:true}),context=await browser.newContext();const posts=[],errors=[],receiptGets=[];
  context.on('request',r=>{if(r.method()==='POST')posts.push(r.url());if(r.method()==='GET'&&new URL(r.url()).pathname==='/__workbench_receipt__')receiptGets.push(r.url());});
  try{const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));await boot(page);
    await ({isolation,cas,quota,pending,revocation,'failed-cleanup':failedCleanup,'cleanup-race':cleanupRace,atomic}[scenario])(page,context);
    assert.deepEqual(posts,[],'journal mount/reload/lookup never submits a POST');assert.deepEqual(errors,[]);
    if(scenario==='pending')assert.equal(receiptGets.length,1,'one real GET receipt');
    fs.mkdirSync(evidence,{recursive:true});const report={scenario,browser:'chrome',business_posts:posts.length,receipt_gets:receiptGets.length,errors};
    fs.writeFileSync(path.join(evidence,scenario+'.json'),JSON.stringify(report,null,2));console.log(JSON.stringify(report));
  }finally{await context.close();await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
