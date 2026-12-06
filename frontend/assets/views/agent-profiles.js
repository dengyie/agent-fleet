import {uiIcon} from '../routes.js';
import {el,button,field,panel} from './settings/forms.js';
import {nativeChatPath} from './agent-chat/paths.js';
import {createAgentProfilesController} from './agent-profiles/controller.js';
import {createProfileJournal} from './agent-profiles/journal.js';
import '../ui/ChatPromptInput.js';
import '../ui/EmptyState.js';
const FAMILY_LABELS = {codex:'Codex',claude_code:'Claude Code',hermes:'Hermes',pi:'Pi',zcode:'ZCode',agy:'AGY'};
const targetKey = row => row.registered_project_id + ':' + row.registered_project_revision;
const accountKey = row => row.provider_account_id ? row.provider_account_id + ':' + row.provider_account_revision : '';
const operationKey = row => row.body.client_token || row.body.request_id;
const defaults = () => ({display_name:'',registered_project_id:'',registered_project_revision:'',family:'',provider_account_id:null,provider_account_revision:null,model_profile_id:null,enabled:true});
function options(select, rows, value) {
  select.replaceChildren(...rows.map(([key,text,disabled=false]) => {const option=el('option',text);option.value=key;option.disabled=disabled;return option;}));
  select.value=value;
}
export function mountAgentProfiles(target,{api,account,identitySignal}={}) {
  let disposed=false,suspended=false,selectedId=null,editor=defaults(),editorRevision=null,instructionKey=null,retryTimer=null;
  const journal=createProfileJournal({apiOrigin:window.FleetConfig?.apiBaseUrl||'/api',accountId:account?.id||null});
  const root=el('div',null,'native-directory agent-profiles-view');target.replaceChildren(root);
  const toolbar=el('div',null,'native-directory-filters');
  const refresh=button('刷新配置与目标',()=>controller.refresh());refresh.prepend(uiIcon('refresh',{size:14}));
  const create=button('新建配置',()=>select(null));create.prepend(uiIcon('plus',{size:14}));toolbar.append(refresh,create);
  const status=el('p','', 'native-directory-status');status.setAttribute('role','status');
  const durability=el('p','', 'native-notice');durability.setAttribute('role','status');durability.hidden=true;
  const list=el('section',null,'native-session-list agent-profile-list');list.setAttribute('aria-label','已保存 Agent 配置');
  root.append(toolbar,status,durability,list);
  const editorPanel=panel(root,'新建配置','只使用当前账号已登记的电脑项目。保存配置后，单独填写指令启动任务。','cpu');
  const editorTitle=editorPanel.querySelector('h2'),editorForm=el('form'),fields=el('div',null,'native-target-fields');editorForm.append(fields);editorPanel.append(editorForm);
  const name=field(fields,'display_name','配置名称','',{required:true});name.maxLength=256;
  const registered=field(fields,'registered_project_id','已登记项目','',{options:[['','请选择项目']],required:true});
  const family=field(fields,'family','Agent 族','',{options:[['','请选择 Agent']],required:true});
  const providerHost=el('div',null,'native-target-field');fields.append(providerHost);
  const provider=field(providerHost,'provider_account_id','AGY 账号与版本','',{options:[['','请选择可用账号']]});
  const refreshAccounts=button('刷新 AGY 账号',()=>loadAccounts());providerHost.append(refreshAccounts);
  const enabled=field(fields,'enabled','启用配置',true,{type:'checkbox'});
  const editorNotice=el('p','', 'native-target-notice meta');
  const save=el('button','保存配置','button-primary');save.type='submit';
  const reset=button('重新载入此配置',()=>select(selectedId));const editorActions=el('div',null,'native-operation-buttons');editorActions.append(save,reset);editorForm.append(editorNotice,editorActions);
  const launchPanel=panel(root,'启动原生任务','本次启动会冻结配置版本、已登记项目和 AGY 账号版本。','code');
  const destination=el('p','', 'native-directory-scope meta');launchPanel.append(destination);
  const launchForm=el('form',null,'assistant-composer'),prompt=el('chat-prompt-input'),instruction=el('textarea');instruction.rows=3;instruction.setAttribute('aria-label','原生任务启动指令');instruction.placeholder='描述这次希望电脑 Agent 完成的工作…';
  const launchActions=el('div',null,'composer-tools'),count=el('span','0 / 2000','meta'),launch=el('button','启动原生任务');launch.type='submit';launch.append(uiIcon('arrow-up',{size:16}));launchActions.append(count,launch);prompt.append(instruction,launchActions);launchForm.append(prompt);launchPanel.append(launchForm,el('p','Enter 启动 · Shift + Enter 换行','composer-hint'));
  const receipt=el('div',null,'native-operation-links');receipt.setAttribute('role','status');root.append(receipt);
  const recovery=panel(root,'原请求待确认','重载、回到页面和联网恢复只查询回执。再次发送沿用原始请求与原始标识。','refresh');
  const operations=el('div',null,'native-pending');recovery.append(operations);
  const controller=createAgentProfilesController({api,journal,identitySignal,onChange:render});
  function select(id) {
    const profile=controller.getState().profiles.find(row=>row.profile_id===id);
    selectedId=profile?.profile_id||null;editor=profile?{...profile}:defaults();editorRevision=profile?.revision??null;
    instructionKey=null;name.value=editor.display_name;enabled.checked=editor.enabled;render(controller.getState());
    if(editor.family==='agy')loadAccounts();
  }
  function loadAccounts() {const row=controller.getState().targets.find(row=>targetKey(row)===targetKey(editor));const machine=row?.machine_id||editor.machine_id;if(machine)return controller.loadAccounts(machine);}
  name.addEventListener('input',()=>{editor.display_name=name.value;});enabled.addEventListener('change',()=>{editor.enabled=enabled.checked;});
  registered.addEventListener('change',()=>{const row=controller.getState().targets.find(row=>targetKey(row)===registered.value);editor.registered_project_id=row?.registered_project_id||'';editor.registered_project_revision=row?.registered_project_revision||'';editor.machine_id=row?.machine_id||'';editor.family='';editor.provider_account_id=null;editor.provider_account_revision=null;render(controller.getState());});
  family.addEventListener('change',()=>{editor.family=family.value;editor.provider_account_id=null;editor.provider_account_revision=null;render(controller.getState());if(editor.family==='agy')loadAccounts();});
  provider.addEventListener('change',()=>{const row=controller.getState().accounts.find(row=>row.account_id+':'+row.revision===provider.value);editor.provider_account_id=row?.account_id||null;editor.provider_account_revision=row?.revision||null;render(controller.getState());});
  editorForm.addEventListener('submit',async event=>{event.preventDefault();editor.display_name=name.value;editor.enabled=enabled.checked;
    const definition=Object.fromEntries(['display_name','registered_project_id','registered_project_revision','family','provider_account_id','provider_account_revision','model_profile_id','enabled'].map(key=>[key,editor[key]]));
    const ok=selectedId?await controller.mutate(selectedId,editorRevision,definition):await controller.create(definition);
    if(ok)select(controller.getState().lastProfile?.profile_id||selectedId);
  });
  instruction.addEventListener('input',()=>{count.textContent=[...instruction.value].length+' / 2000';if(selectedId)controller.setDraft(selectedId,instruction.value);launch.disabled=disabled(controller.getState())||[...instruction.value].length>2000||!instruction.value.trim();});
  launchForm.addEventListener('submit',async event=>{event.preventDefault();if(selectedId)await controller.launch(selectedId,instruction.value);});
  function disabled(state){return state.loading||state.writing||Date.now()<state.retryAt||state.enabled!==true;}
  function render(state){if(disposed||suspended)return;clearTimeout(retryTimer);if(state.retryAt>Date.now())retryTimer=setTimeout(()=>render(controller.getState()),state.retryAt-Date.now()+1);
    status.textContent=state.error||(state.loading?'正在读取配置和登记目标…':state.writing?'正在确认原操作…':'原生模式 · '+state.profiles.length+' 个配置');
    durability.hidden=!state.storageWarning;durability.textContent=state.storageWarning==='account_identity_unavailable'?'当前身份没有稳定账号标识。草稿和待确认请求只保留在当前页面。':'本机持久化不可用。草稿和待确认请求只保留在当前页面，请先确认原操作结果。';
    refresh.disabled=state.loading||state.writing||Date.now()<state.retryAt;create.disabled=state.writing||state.enabled===false;
    list.replaceChildren();
    if(!state.profiles.length&&!state.loading){const empty=el('empty-state',null,'native-directory-empty');empty.setAttribute('icon','layers');empty.setAttribute('title',state.enabled===false?'配置服务不可用':'还没有 Agent 配置');empty.setAttribute('description','选择已登记的电脑项目，保存一个属于当前账号的原生启动配置。');list.append(empty);}
    for(const profile of state.profiles){const card=el('article',null,'native-session-card');card.dataset.profileId=profile.profile_id;const text=el('div',null,'native-session-copy');text.append(el('strong',profile.display_name),el('span',[profile.machine_id,profile.registered_project_name,FAMILY_LABELS[profile.family]||profile.family,'v'+profile.revision].join(' · '),'meta'));const use=button(profile.profile_id===selectedId?'当前配置':'选择配置',()=>select(profile.profile_id));use.setAttribute('aria-label','选择配置 '+profile.display_name);use.disabled=state.writing;card.append(text,el('span',profile.enabled?'已启用':'已停用','meta'),use);list.append(card);}
    editorPanel.hidden=state.enabled===false;launchPanel.hidden=!selectedId||state.enabled===false;
    editorTitle.textContent=selectedId?'编辑配置':'新建配置';
    const targetRows=[['','请选择项目'],...state.targets.map(row=>[targetKey(row),row.project_name+' · '+row.machine_id])];
    if(editor.registered_project_id&&!state.targets.some(row=>targetKey(row)===targetKey(editor)))targetRows.push([targetKey(editor),'原登记版本已变化，请重新选择',true]);options(registered,targetRows,editor.registered_project_id?targetKey(editor):'');
    const target=state.targets.find(row=>targetKey(row)===targetKey(editor));const familyRows=[['','请选择 Agent'],...Object.entries(target?.families||{}).map(([key,facts])=>[key,(FAMILY_LABELS[key]||key)+(facts.available?'':' · 当前不可启动')])];
    if(editor.family&&!familyRows.some(([key])=>key===editor.family))familyRows.push([editor.family,(FAMILY_LABELS[editor.family]||editor.family)+' · 原登记已不可用',true]);options(family,familyRows,editor.family);
    providerHost.hidden=editor.family!=='agy';const accounts=state.accounts.filter(row=>row.machine===editor.machine_id&&row.state==='ready'&&row.enabled);const providerRows=[['','请选择可用账号'],...accounts.map(row=>[row.account_id+':'+row.revision,row.name+' · v'+row.revision])];const selectedAccount=accountKey(editor);
    if(selectedAccount&&!providerRows.some(([key])=>key===selectedAccount))providerRows.push([selectedAccount,'原账号版本待核对；刷新后重新选择',true]);options(provider,providerRows,selectedAccount);refreshAccounts.disabled=disabled(state)||state.accountLoading;
    const latest=state.profiles.find(row=>row.profile_id===selectedId);const stale=latest&&latest.revision!==editorRevision;
    editorNotice.textContent=stale?'服务端配置版本已变化。重新载入后才能保存。':selectedId?'正在编辑版本 v'+editorRevision+'；保存采用版本检查。':'AGY 必须明确选择一个可用账号和精确版本。';
    save.disabled=disabled(state)||Boolean(stale);reset.hidden=!selectedId;reset.disabled=state.writing;
    for(const control of [name,registered,family,provider,enabled])control.disabled=state.writing||state.enabled===false;
    if(instructionKey!==selectedId){instruction.value=state.drafts[selectedId]||'';instructionKey=selectedId;count.textContent=[...instruction.value].length+' / 2000';}
    destination.textContent=latest?[latest.display_name,latest.machine_id,latest.registered_project_name,FAMILY_LABELS[latest.family]||latest.family,'v'+latest.revision,latest.family==='agy'?'账号 v'+latest.provider_account_revision:''].filter(Boolean).join(' · '):'';
    instruction.disabled=state.writing;launch.disabled=disabled(state)||!latest?.enabled||!instruction.value.trim()||[...instruction.value].length>2000;
    receipt.replaceChildren();if(state.lastLaunch){const link=el('a',state.lastLaunch.created?'任务已创建，查看对话':'已找回原任务，查看对话','button-secondary');link.href=nativeChatPath({taskId:state.lastLaunch.task.task_id});receipt.append(link);}
    operations.replaceChildren();recovery.hidden=!state.operations.length;
    for(const operation of state.operations){const card=el('div',null,'native-delivery-card');const label=operation.kind==='launch'?'启动任务':operation.kind==='create'?'新建配置':'修改配置';card.append(el('strong',label+' · '+({not_found:'未找到原回执',unavailable:'原任务已不可用',conflict:'版本冲突',rejected:'原请求已拒绝',unknown:'结果待确认'}[operation.status]||'正在提交')));
      card.append(el('p',operation.kind==='launch'?operation.body.instruction:'原始配置请求已冻结，重试不会套用当前编辑内容。','native-delivery-text'));
      if(['conflict','unavailable','rejected'].includes(operation.status)){const acknowledge=button('确认并移除此记录',()=>controller.dismissOperation(operationKey(operation)));acknowledge.disabled=state.writing;card.append(acknowledge);}
      else if(!state.writing){const retry=button('重试原请求',()=>controller.retryOperation(operationKey(operation)));retry.disabled=Date.now()<state.retryAt;card.append(retry);if(operation.kind==='launch'){const check=button('只查询原回执',()=>controller.recover());check.disabled=Date.now()<state.retryAt;card.append(check);}}
      operations.append(card);
    }
  }
  controller.mount();
  const visibility=()=>{if(disposed||suspended)return;if(document.hidden)controller.suspend();else controller.resume();};document.addEventListener('visibilitychange',visibility);
  const online=()=>{if(!disposed&&!suspended)controller.recover();};window.addEventListener('online',online);
  const dispose=()=>{if(disposed)return;disposed=true;clearTimeout(retryTimer);controller.dispose();document.removeEventListener('visibilitychange',visibility);window.removeEventListener('online',online);};
  dispose.suspend=()=>{suspended=true;clearTimeout(retryTimer);controller.suspend();};dispose.resume=()=>{suspended=false;if(!document.hidden)controller.resume();};return dispose;
}
