import {profileCreateBody, profileMutationBody, profileLaunchBody} from '../../api/profile-contracts.js';
const clone = value => JSON.parse(JSON.stringify(value));
const operationKey = operation => operation.body.client_token || operation.body.request_id;
const newToken = () => globalThis.crypto?.randomUUID?.() || 'profile-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
const definitionFields = ['display_name','registered_project_id','registered_project_revision','family','provider_account_id','provider_account_revision','model_profile_id','enabled'];
const definitionOf = profile => Object.fromEntries(definitionFields.map(key => [key, profile[key]]));

export function createAgentProfilesController({api, journal, identitySignal, onChange = () => {}}) {
  const state = {enabled: null, profiles: [], targets: [], accounts: [], accountMachine: '', drafts: {}, operations: [],
    loading: false, writing: false, accountLoading: false, error: '', storageWarning: '', retryAt: 0, lastLaunch: null, lastProfile: null};
  const aborters = new Set();
  const confirmedOperations = new Set(), lookupVersions = new Map();
  let disposed = false, suspended = false, generation = 0, writeLock = false, accountRead = 0, profileVersion = 0;
  const current = version => !disposed && !suspended && generation === version && !identitySignal?.aborted;
  const available = () => current(generation) && Date.now() >= state.retryAt;
  const publish = () => {if (!disposed && !suspended) onChange(state);};
  const request = () => {const controller = new AbortController(); aborters.add(controller); return controller;};
  function stop() {generation++; accountRead++; for (const controller of aborters) controller.abort(); aborters.clear(); state.loading = false; state.accountLoading = false;}
  function clearSensitive() {state.profiles = []; state.targets = []; state.accounts = []; state.drafts = {}; state.operations = []; state.lastLaunch = null; state.lastProfile = null;}
  function failure(error) {
    if (error?.status === 429) state.retryAt = Math.max(state.retryAt, Date.now() + (error.retryAfter || 5) * 1000);
    if ([401,403].includes(error?.status)) {clearSensitive(); state.enabled = false;}
    state.error = error?.status === 429 ? '读取或提交过于频繁，请稍后重试。' : error?.status === 404 ? '配置服务尚未启用或目标已不可用。'
      : [401,403].includes(error?.status) ? '当前账号已无法访问配置，请重新验证账号。' : error?.kind === 'contract' ? '服务响应无法确认，请检查原操作回执。' : '暂时无法确认操作结果，请核对原请求。';
  }
  async function saveOperation(operation) {
    try {if (await journal?.saveOperation?.(operation) === false) state.storageWarning = journal?.durabilityReason?.() || 'storage_unavailable';}
    catch (_) {state.storageWarning = 'storage_unavailable';}
  }
  async function readJournal(version) {
    try {const result = await journal?.read?.(); if (!current(version) || !result) return;
      state.drafts = result.drafts || {}; state.operations = result.operations || [];
      if (result.durable === false) state.storageWarning = result.durabilityReason || 'storage_unavailable';
    } catch (_) {if (current(version)) state.storageWarning = 'storage_unavailable';}
  }
  async function finish(operation, result, version) {
    const key = operationKey(operation);
    if (!current(version) || confirmedOperations.has(key) || !state.operations.some(row => operationKey(row) === key)) return false;
    // Mark the receipt confirmed before any storage await. Old GET failures
    // must never recreate an operation that a POST or newer GET confirmed.
    confirmedOperations.add(key);
    state.operations = state.operations.filter(value => operationKey(value) !== operationKey(operation));
    if (operation.kind === 'launch') {
      state.lastLaunch = result;
      // A later edit of the local draft must survive recovery of an older send.
      if (state.drafts[operation.profileId] === operation.body.instruction) {
        delete state.drafts[operation.profileId]; await journal?.setDraft?.(operation.profileId, '');
      }
    } else {
      profileVersion++;
      state.lastProfile = result.profile;
      const old = state.profiles.find(row => row.profile_id === result.profile.profile_id);
      // Idempotent replay returns its original profile receipt, which can be
      // older than today's list. Never roll that list back to the receipt.
      if (!old) state.profiles = [...state.profiles, result.profile];
      else if (result.profile.revision >= old.revision) state.profiles = state.profiles.map(row => row.profile_id === old.profile_id ? result.profile : row);
    }
    await journal?.removeOperation?.(operationKey(operation));
    if (current(version)) {state.error = ''; publish();}
    return true;
  }
  async function lookup(operation, version) {
    if (!current(version) || Date.now() < state.retryAt) return false;
    const key = operationKey(operation), lookupVersion = (lookupVersions.get(key) || 0) + 1;
    lookupVersions.set(key, lookupVersion);
    const lookupCurrent = () => current(version) && lookupVersions.get(key) === lookupVersion && !confirmedOperations.has(key) && state.operations.some(row => operationKey(row) === key);
    const controller = request();
    try {
      const result = await api.getProfileLaunchReceipt(operation.profileId, operation.body.client_token, {signal: controller.signal,
        expectedRevision: operation.body.expected_profile_revision, instruction: operation.body.instruction});
      return lookupCurrent() ? await finish(operation, result, version) : false;
    } catch (error) {
      if (!lookupCurrent()) return false;
      operation.status = error?.status === 404 ? 'not_found' : error?.status === 410 ? 'unavailable' : 'unknown';
      if (![404,410].includes(error?.status)) failure(error);
      await saveOperation(operation); publish(); return false;
    } finally {aborters.delete(controller);}
  }
  async function recover() {
    if (!available()) return;
    const version = generation;
    for (const operation of [...state.operations]) {
      if (!current(version) || Date.now() < state.retryAt) break;
      if (operation.kind === 'launch' && !['unavailable','conflict','rejected'].includes(operation.status)) await lookup(operation, version);
    }
  }
  async function refresh() {
    if (!available() || state.loading) return;
    const version = generation, listingVersion = profileVersion, controller = request();
    state.loading = true; state.error = ''; publish();
    try {
      const profiles = await api.listAgentProfiles({signal: controller.signal});
      if (!current(version)) return;
      // A list started before an explicit create/mutate cannot roll back the
      // profile returned by its later, confirmed write.
      if (listingVersion === profileVersion) state.profiles = profiles.profiles;
      state.enabled = true;
      if (Date.now() < state.retryAt) return;
      const targets = await api.getRegisteredProfileTargets({signal: controller.signal});
      if (!current(version)) return;
      state.targets = targets.targets;
      await recover();
    } catch (error) {if (current(version)) {if (error?.status === 404) {state.enabled = false; state.profiles = []; state.targets = [];} failure(error);}}
    finally {aborters.delete(controller); if (current(version)) {state.loading = false; publish();}}
  }
  function admissible(definition, {launch = false} = {}) {
    const target = state.targets.find(row => row.registered_project_id === definition.registered_project_id && row.registered_project_revision === definition.registered_project_revision);
    if (!target || !target.families?.[definition.family] || launch && (definition.enabled !== true || target.families[definition.family].available !== true || target.families[definition.family].installed !== true)) return false;
    if (definition.family !== 'agy') return definition.provider_account_id == null && definition.provider_account_revision == null;
    return state.accountMachine === target.machine_id && state.accounts.some(account => account.account_id === definition.provider_account_id &&
      account.machine === target.machine_id && account.revision === definition.provider_account_revision && account.state === 'ready' && account.enabled === true);
  }
  async function submit(operation, version) {
    const controller = request();
    try {
      let result;
      if (operation.kind === 'create') result = await api.createAgentProfile(clone(operation.body), {signal: controller.signal});
      else if (operation.kind === 'mutate') result = await api.mutateAgentProfile(operation.profileId, clone(operation.body), {signal: controller.signal});
      else result = await api.launchAgentProfile(operation.profileId, clone(operation.body), {signal: controller.signal});
      return await finish(operation, result, version);
    } catch (error) {
      if (!current(version)) return false;
      if (error?.status === 409) operation.status = 'conflict';
      else if (error?.status >= 400 && error.status < 500 && error.status !== 429) operation.status = error.status === 410 ? 'unavailable' : 'rejected';
      else operation.status = 'unknown';
      failure(error); await saveOperation(operation);
      // Uncertain launch delivery is resolved by the immutable receipt before
      // a user can explicitly retry. Create/mutate lack a read receipt API.
      if (operation.kind === 'launch' && operation.status === 'unknown' && Date.now() >= state.retryAt) return await lookup(operation, version);
      return false;
    } finally {aborters.delete(controller);}
  }
  async function explicit(operation, {newOperation = false} = {}) {
    if (!available() || writeLock || newOperation && (state.operations.length >= 10 || state.operations.some(value => value.kind === 'launch' || operation.kind === 'create' && value.kind === 'create' || operation.profileId && value.profileId === operation.profileId))) return false;
    const version = generation;
    const key = operationKey(operation);
    // Invalidate any receipt GET started before this explicit retry.
    lookupVersions.set(key, (lookupVersions.get(key) || 0) + 1);
    writeLock = true; state.writing = true; state.error = ''; state.lastLaunch = null;
    if (newOperation) state.operations = [...state.operations, operation];
    publish();
    try {
      // The lock is taken synchronously before the first persistence await.
      await saveOperation(operation);
      if (!current(version)) return false;
      return await submit(operation, version);
    } finally {writeLock = false; state.writing = false; if (current(version)) publish();}
  }
  function revoke() {stop(); clearSensitive(); state.enabled = false; publish(); disposed = true; journal?.clearAccount?.();}
  identitySignal?.addEventListener('abort', revoke, {once:true});
  return {
    getState: () => state,
    async mount() {const version = generation; await readJournal(version); if (current(version)) await refresh();},
    refresh, recover,
    async loadAccounts(machine) {
      if (!available() || state.accountLoading) return;
      const version = generation, requestId = ++accountRead, controller = request(); state.accountLoading = true; state.accounts = []; state.accountMachine = ''; publish();
      try {const result = await api.listProviderAccounts(machine, {signal: controller.signal}); if (!current(version) || requestId !== accountRead) return;
        state.accounts = result.accounts.map(row => ({account_id:row.account_id,machine:row.machine,name:row.name,revision:row.revision,state:row.state,enabled:row.enabled})); state.accountMachine = machine;
      } catch (error) {if (current(version) && requestId === accountRead) failure(error);}
      finally {aborters.delete(controller); if (current(version) && requestId === accountRead) {state.accountLoading = false; publish();}}
    },
    async create(definition) {
      if (!available() || !admissible(definition)) {state.error = '请选择已登记目标；AGY 需要明确选择当前可用的账号和版本。'; publish(); return false;}
      try {return await explicit({kind:'create',body:profileCreateBody({client_token:newToken(),profile:definition})}, {newOperation:true});}
      catch (_) {state.error = '配置字段无效，请检查名称、目标和账号版本。'; publish(); return false;}
    },
    async mutate(profileId, expectedRevision, patch) {
      const profile = state.profiles.find(row => row.profile_id === profileId);
      if (!profile || profile.revision !== expectedRevision || !admissible({...definitionOf(profile),...patch})) {state.error = '配置或账号版本已变化，请重新载入并明确选择。'; publish(); return false;}
      try {return await explicit({kind:'mutate',profileId,body:profileMutationBody({request_id:newToken(),expected_revision:expectedRevision,patch})}, {newOperation:true});}
      catch (_) {state.error = '修改字段无效，请重新检查。'; publish(); return false;}
    },
    async launch(profileId, instruction) {
      const profile = state.profiles.find(row => row.profile_id === profileId);
      if (!profile || !admissible(profile, {launch:true})) {state.error = '目标或账号当前不可用；请刷新并确认精确版本。'; publish(); return false;}
      try {return await explicit({kind:'launch',profileId,body:profileLaunchBody({expected_profile_revision:profile.revision,instruction,client_token:newToken()})}, {newOperation:true});}
      catch (_) {state.error = '请输入 1 至 2000 个字符的启动指令。'; publish(); return false;}
    },
    async retryOperation(key) {const operation = state.operations.find(row => operationKey(row) === key); if (!operation || ['conflict','unavailable','rejected'].includes(operation.status)) return false; return explicit(operation);},
    async dismissOperation(key) {const operation = state.operations.find(row => operationKey(row) === key); if (!operation || !['conflict','unavailable','rejected'].includes(operation.status) || writeLock) return false;
      state.operations = state.operations.filter(row => row !== operation); await journal?.removeOperation?.(key); publish(); return true;},
    async setDraft(profileId, text) {if (!current(generation) || typeof text !== 'string' || [...text].length > 2000) return false; state.drafts[profileId] = text;
      try {if (await journal?.setDraft?.(profileId,text) === false) state.storageWarning = journal?.durabilityReason?.() || 'storage_unavailable';} catch (_) {state.storageWarning = 'storage_unavailable';} return true;},
    suspend() {if (disposed) return; suspended = true; stop();},
    async resume() {if (disposed || identitySignal?.aborted) return; suspended = false; await refresh();},
    dispose() {if (disposed) return; stop(); disposed = true; clearSensitive(); identitySignal?.removeEventListener('abort',revoke);},
  };
}
