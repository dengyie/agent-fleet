const {chromium} = require(process.env.FLEET_PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const fs = require('node:fs');
const [origin, scenario, sid, taskId] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({channel:process.env.FLEET_BROWSER_CHANNEL || 'chrome', headless:true});
  fs.mkdirSync('/tmp/fleet-native-web', {recursive:true});
  try {
    for (const width of scenario === 'directory-inbox' ? [1440,390,320] : [1440,390]) {
      const page = await browser.newPage({viewport:{width,height:1000}});
      if (['local-profile','control-confirmation','directory-continuation-state','directory-failure-state','directory-deep-link','directory-inbox'].includes(scenario)) await page.addInitScript(theme => localStorage.setItem('agent-fleet-theme',theme),width === 390 ? 'dark' : 'light');
      page.setDefaultTimeout(9000);
      const errors = []; page.on('pageerror', error => errors.push(error.message));
      let writes = 0;
      page.on('request', request => {if(request.method() === 'POST' && /\/messages$|\/control$|\/api\/tasks$/.test(request.url())) writes++;});
      await page.route('**/api/operator/session', async route => {
        const response = await route.fetch(), body = await response.json();
        await route.fulfill({response, json:{...body, authenticated:true, user:{id:'browser-owner',role:'admin',name:'Browser Owner'}}});
      });
      if (scenario.startsWith('directory')) {
        let directoryFailing = scenario === 'directory-failure-state', continuationReads = [];
        const inboxReads = [];
        if (scenario === 'directory-inbox') {
          await page.route('**/api/status', route => route.fulfill({status:503,json:{error:'telemetry unavailable'}}));
          await page.route('**/api/sessions?*', async route => {
            const url = new URL(route.request().url());
            if (url.searchParams.get('limit') === '12') return route.continue();
            inboxReads.push(url.searchParams.get('machine') || '');
            const response = await route.fetch(), body = await response.json();
            // Keep the Hub's real pagination and DTOs; vary only presentation facts.
            const states = ['waiting_for_user','waiting_for_approval','running','failed','idle','completed','stopped','unknown'];
            body.sessions = body.sessions.map((row,index) => ({...row,
              machine_id: url.searchParams.get('machine') || 'inbox-node-' + (index % 10),
              managed:true,current_state:states[index % states.length]}));
            await route.fulfill({response,json:body});
          });
        }
        if (['directory-continuation-state','directory-failure-state'].includes(scenario)) {
          await page.route('**/api/sessions?*', async route => {
            const url = new URL(route.request().url());
            if (url.searchParams.get('limit') === '12') return route.continue();
            if (directoryFailing) return route.fulfill({status:503,json:{ok:false,error:'temporarily_unavailable'}});
            if (scenario === 'directory-continuation-state' && url.searchParams.get('capability') === 'message') {
              continuationReads.push(url.searchParams.get('cursor'));
              if (continuationReads.length <= 5) return route.fulfill({json:{sessions:[],has_more:true,next_cursor:'page-' + continuationReads.length}});
              // Real DTOs from the loopback Hub; only the traversal is synthetic.
              const response = await route.fetch({url:origin + '/api/sessions?capability=message&limit=1000'});
              return route.fulfill({response});
            }
            return route.continue();
          });
        }
        await page.goto(origin + '/assistant?view=sessions' + (scenario === 'directory-deep-link' ? '&machine=m1&capability=message' : ''));
        if (scenario === 'directory-failure-state') {
          await page.getByText('会话读取失败',{exact:true}).waitFor();
          assert.equal(await page.getByText('尚未同步到可读会话',{exact:true}).count(),0,'HTTP failure is not an empty directory');
          directoryFailing = false;
          await page.getByRole('button',{name:'重试读取',exact:true}).click();
          await page.locator('.native-session-card').first().waitFor();
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        await page.locator('.native-session-card').first().waitFor();
        if (scenario === 'directory-inbox') {
          const overview = page.locator('.native-directory-overview');
          await page.getByText('当前目录尚有未载入记录，统计仅含已载入会话。',{exact:true}).waitFor();
          assert.equal(await page.locator('.native-session-card').count(),100);
          assert.equal(await overview.getByRole('button',{name:'等待处理 26',exact:true}).count(),1);
          const pending = overview.getByRole('button',{name:'等待处理 26',exact:true});
          await pending.click();
          assert.equal(await pending.getAttribute('aria-pressed'),'true');
          assert.equal(await pending.evaluate(n=>n===document.activeElement),true,'filter updates retain keyboard focus');
          assert.equal(await page.locator('.native-session-card').count(),26);
          assert.equal(inboxReads.length,1,'activity filters operate on the loaded snapshot');
          const search = page.getByLabel('筛选已载入会话');
          await search.fill('NO_INBOX_MATCH');
          await page.getByText('没有匹配的已载入会话',{exact:true}).waitFor();
          assert.equal(await page.getByRole('button',{name:'加载更多会话',exact:true}).isVisible(),true,'local filtering must not hide server continuation');
          await page.getByRole('button',{name:'清除本地筛选',exact:true}).click();
          assert.equal(await page.locator('.native-session-card').count(),100,'clear resets activity and text without refetch');
          assert.equal(inboxReads.length,1);
          await page.getByRole('button',{name:'加载更多会话',exact:true}).click();
          await page.waitForFunction(()=>document.querySelectorAll('.native-session-card').length===106);
          assert.equal(await overview.getByRole('button',{name:'全部状态 106',exact:true}).count(),1);
          assert.equal(await overview.getByRole('button',{name:'运行中 14',exact:true}).count(),1);
          assert.equal(await overview.getByRole('button',{name:'执行失败 14',exact:true}).count(),1);
          assert.equal(await overview.getByRole('button',{name:'已结束或空闲 38',exact:true}).count(),1);
          await overview.getByRole('button',{name:'状态未知 12',exact:true}).click();
          assert.equal(await page.locator('.native-session-card').count(),12,'unknown history remains visible without being mislabeled as idle');
          await overview.getByRole('button',{name:'全部状态 106',exact:true}).click();
          // There are more than eight nodes, including ones missing from telemetry.
          const node = overview.locator('[data-machine="inbox-node-9"]');
          assert.match(await node.innerText(),/inbox-node-9\s*10 个会话/);
          await node.click();
          await page.waitForFunction(()=>document.querySelector('[aria-label="筛选电脑"]').value==='inbox-node-9' && document.querySelector('.native-session-list').getAttribute('aria-busy')==='false');
          assert.equal(inboxReads.at(-1),'inbox-node-9');
          assert.match(page.url(),/machine=inbox-node-9/);
          assert.equal(await node.getAttribute('aria-pressed'),'true');
          assert.equal(await node.evaluate(n=>n===document.activeElement),true,'node filtering does not replace the focused chip');
          await overview.getByRole('button',{name:'全部电脑',exact:true}).click();
          await page.waitForFunction(()=>document.querySelector('[aria-label="筛选电脑"]').value==='' && document.querySelector('.native-session-list').getAttribute('aria-busy')==='false');
          assert.equal(inboxReads.at(-1),'');
          assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
          await page.screenshot({path:'/tmp/fleet-native-web/directory-inbox-' + width + '.png',fullPage:false});
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'directory-continuation-state') {
          await page.getByRole('tab',{name:'可继续对话',exact:true}).click();
          await page.getByText('还有会话等待查找',{exact:true}).waitFor();
          assert.equal(continuationReads.length,5,'one action remains bounded');
          assert.equal(await page.getByText('尚未同步到可读会话',{exact:true}).count(),0);
          await page.getByRole('button',{name:'继续查找会话',exact:true}).click();
          await page.locator('.native-session-card').filter({hasText:sid}).waitFor();
          assert.equal(continuationReads[5],'page-5','continuation resumes the prior scan');
          assert.match(await page.locator('.native-session-card').first().innerText(),/m1/,'machine identity is visible');
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
          await page.screenshot({path:'/tmp/fleet-native-web/directory-adaptation-' + width + '.png',fullPage:true});
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'directory-deep-link') {
          const selected = page.getByRole('tab',{name:'可继续对话',exact:true});
          assert.equal(await selected.getAttribute('aria-selected'),'true');
          assert.equal(await page.getByLabel('筛选电脑',{exact:true}).inputValue(),'m1');
          await selected.focus(); await page.keyboard.press('ArrowRight');
          await page.waitForURL(/capability=control/);
          assert.equal(await page.getByRole('tab',{name:'可控制',exact:true}).getAttribute('aria-selected'),'true');
          assert.equal(await page.getByRole('tab',{name:'可控制',exact:true}).evaluate(n=>n===document.activeElement),true,'keyboard change keeps focus');
          await page.reload();
          await page.locator('.native-session-card').first().waitFor();
          assert.equal(await page.getByRole('tab',{name:'可控制',exact:true}).getAttribute('aria-selected'),'true');
          if (width === 390) await page.locator('#navigation-toggle').click();
          await page.locator('[data-nav="settings"]').first().click();
          await page.getByRole('dialog').waitFor();
          await page.keyboard.press('Escape');
          await page.waitForURL(/capability=control/);
          assert.equal(await page.getByRole('tab',{name:'可控制',exact:true}).getAttribute('aria-selected'),'true');
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'directory-stale-filter') {
          let release, caught;
          const held = new Promise(resolve => {release=resolve});
          const pending = new Promise(resolve => {caught=resolve});
          let messageReads = 0;
          await page.route('**/api/sessions?*',async route => {
            if (new URL(route.request().url()).searchParams.get('capability') !== 'message') return route.continue();
            messageReads++; caught(); await held;
            await route.fulfill({json:{sessions:[],has_more:true,next_cursor:'late-message'}}).catch(()=>{});
          });
          await page.getByRole('tab',{name:'可继续对话',exact:true}).click(); await pending;
          await page.getByRole('tab',{name:'仅可阅读',exact:true}).click();
          await page.getByText('没有符合当前能力的会话',{exact:true}).waitFor();
          release(); await page.waitForTimeout(150);
          assert.equal(messageReads,1,'an aborted batch must not read another page');
          assert.match(page.url(),/capability=read/);
          assert.equal(await page.getByRole('tab',{name:'仅可阅读',exact:true}).getAttribute('aria-selected'),'true');
          assert.equal(await page.getByText('还有会话等待查找',{exact:true}).count(),0,'late message page cannot replace the read filter');
          await page.evaluate(async () => {
            const {mountSessions} = await import('/assets/views/sessions.js');
            const host = document.createElement('div'); document.body.append(host);
            let releaseStatus;
            const status = new Promise(resolve => {releaseStatus=resolve;});
            const reads = [];
            const dispose = mountSessions(host,{machine:'original-machine',capability:'message',store:{getState:()=>({})},
              api:{getStatus:()=>status,async listSessions(filters){reads.push(filters);return {sessions:[{session_id:'exact-original',
                machine_id:'original-machine',control_capability:'available',allowed_actions:['append_user_turn'],
                message_delivery:{available:true}}],has_more:false,next_cursor:null};}}});
            try {
              await new Promise(resolve=>setTimeout(resolve,0));
              if (!host.querySelector('.native-session-card')) throw new Error('slow telemetry hid an authoritative directory match');
              const machine = host.querySelector('[aria-label="筛选电脑"]');
              machine.value=''; machine.dispatchEvent(new Event('change'));
              const beforeStatus = reads.length;
              releaseStatus({machines:[{machine:'original-machine',system:{platform:'darwin'}}]});
              await new Promise(resolve=>setTimeout(resolve,0));
              if (machine.value !== '' || reads.at(-1).machine) throw new Error('late telemetry reset the explicit machine filter');
              if (reads.length !== beforeStatus) throw new Error('telemetry duplicated the directory read');
            } finally {dispose();host.remove();}
          });
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'directory-more-failure') {
          const positions = []; let fail = true;
          await page.route('**/api/sessions?*',async route => {
            const cursor = new URL(route.request().url()).searchParams.get('cursor');
            if (!cursor) return route.continue();
            positions.push(cursor);
            if (fail) return route.fulfill({status:503,json:{ok:false,error:'temporarily_unavailable'}});
            return route.continue();
          });
          assert.equal(await page.locator('.native-session-card').count(),100);
          await page.getByRole('button',{name:'加载更多会话',exact:true}).click();
          await page.getByText('会话读取失败',{exact:true}).waitFor();
          assert.equal(await page.locator('.native-session-card').count(),100,'failure keeps the loaded directory');
          fail=false; await page.getByRole('button',{name:'重试读取',exact:true}).click();
          await page.waitForFunction(()=>document.querySelectorAll('.native-session-card').length===106);
          assert.equal(positions[0],positions[1],'retry uses the same snapshot position');
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'directory-capability-backfill') {
          assert.equal(await page.locator('.native-session-card').count(),100);
          assert.equal(await page.getByText('继续对话',{exact:true}).count(),0);
          await page.getByRole('tab',{name:'可继续对话',exact:true}).click();
          const original = page.locator('.native-session-card').filter({hasText:sid});
          await original.waitFor();
          assert.equal(await page.locator('.native-session-card').count(),1);
          await original.click();
          await page.getByText('Native answer from persisted transcript', {exact:true}).waitFor();
          await page.waitForFunction(()=>!document.querySelector('[aria-label="发送给电脑 Agent"]').disabled);
          assert.equal(await page.getByRole('button',{name:'发送给电脑 Agent'}).isEnabled(),true);
          assert.equal(writes,0,'discovering the old controlled identity must not start a new task');
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'directory-metadata') {
          const card = page.locator('.native-session-card').filter({hasText:'VM native title'}).first();
          await card.waitFor();
          const detail = await card.innerText();
          for (const fact of ['client-1.2','provider-y','model-x']) {
            assert.ok(detail.includes(fact), 'missing directory detail fact: ' + fact + '\n' + detail);
          }
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'directory-pagination' || scenario === 'directory-lifetime') {
          const loadMore = page.getByRole('button',{name:'加载更多会话'});
          if (!await loadMore.isVisible().catch(() => false)) throw new Error('directory page has no continuation; status=' + await page.locator('.native-directory-status').innerText() + ', button=' + await page.locator('.native-directory > button').evaluate(node => node.outerHTML) + ', rows=' + await page.locator('.native-session-card').count());
          assert.equal(await page.locator('.native-session-card').count(),100);
          await page.getByRole('button',{name:'加载更多会话'}).click();
          await page.waitForFunction(() => document.querySelectorAll('.native-session-card').length >= 106);
          assert.equal(await page.getByRole('button',{name:'加载更多会话'}).count(),0,'last page removes the load-more action');
          if (scenario === 'directory-lifetime') {
            const search = page.getByLabel('筛选已载入会话');
            await search.fill(sid);
            await page.locator('.native-session-card').filter({hasText:sid}).waitFor();
            await page.evaluate(() => window.dispatchEvent(new Event('focus')));
            await page.waitForFunction(() => document.querySelector('.native-session-list').getAttribute('aria-busy') === 'false');
            assert.equal(await page.locator('.native-session-card').filter({hasText:sid}).count(),1,'focus must preserve an explicitly loaded later-page match');
            await page.locator('.native-session-card').filter({hasText:sid}).click();
            await page.locator('.native-chat-view').waitFor();
            await page.evaluate(() => window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path:'/assistant?view=sessions'}})));
            await page.locator('.native-directory').waitFor();
            await page.waitForFunction(() => document.querySelector('.native-session-list').getAttribute('aria-busy') === 'false');
            assert.equal(await search.inputValue(),sid);
            assert.equal(await page.locator('.native-session-card').filter({hasText:sid}).count(),1,'returning from a session must preserve the loaded directory');
            await search.fill('');
            assert.equal(await page.locator('.native-session-card').count(),106);
            await page.getByRole('button',{name:'刷新',exact:true}).click();
            await page.waitForFunction(() => document.querySelector('.native-session-list').getAttribute('aria-busy') === 'false');
            assert.equal(await page.locator('.native-session-card').count(),100,'explicit refresh starts a new directory snapshot');
            let release, began;
            const held = new Promise(resolve => {release=resolve;});
            const started = new Promise(resolve => {began=resolve;});
            const cursors = [];
            await page.route('**/api/sessions?*', async route => {
              const cursor = new URL(route.request().url()).searchParams.get('cursor');
              if (!cursor) return route.continue();
              cursors.push(cursor);
              if (cursors.length === 1) { began(); await held; }
              await route.continue().catch(() => {});
            });
            await page.getByRole('button',{name:'加载更多会话',exact:true}).click(); await started;
            await page.evaluate(() => window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path:'/assistant?view=computer'}})));
            await page.locator('.native-chat-view').waitFor(); release();
            await page.evaluate(() => window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path:'/assistant?view=sessions'}})));
            await page.waitForFunction(() => document.querySelectorAll('.native-session-card').length === 106);
            assert.equal(cursors.length,2,'a paused append resumes once');
            assert.equal(cursors[0],cursors[1],'a paused append resumes its original cursor');
          }
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        await page.getByLabel('筛选已载入会话').fill('no-match');
        await page.getByText('没有匹配的已载入会话', {exact:true}).waitFor();
        await page.getByLabel('筛选已载入会话').fill('codex');
        await page.getByRole('tab',{name:'仅可阅读',exact:true}).click();
        assert.equal(await page.locator('.native-session-card').count(),0);
        await page.getByRole('tab',{name:'可继续对话',exact:true}).click();
        await page.locator('.native-session-card').first().click();
        await page.locator('.native-chat-view').waitFor();
        await page.getByText('Native answer from persisted transcript', {exact:true}).waitFor();
      } else if (scenario === 'launch-guide') {
        await page.goto(origin + '/assistant?view=computer');
        const guide = page.locator('.native-launch-guide');
        await guide.locator('summary').click();
        await page.getByLabel('本机启动 Agent',{exact:true}).selectOption('agy');
        await page.getByLabel('终端操作',{exact:true}).selectOption('login');
        assert.match(await guide.locator('pre').textContent(), /agy login --profile work/);
        await page.getByLabel('终端系统',{exact:true}).selectOption('windows');
        assert.match(await guide.locator('pre').textContent(), /agf\.cmd" agy login --profile work/);
        await page.getByLabel('终端操作',{exact:true}).selectOption('fleet-add');
        assert.equal(await page.getByLabel('本机启动 Agent',{exact:true}).isDisabled(),true);
        assert.match(await guide.locator('pre').textContent(), /agf\.cmd" login --add/);
        await page.getByLabel('终端操作',{exact:true}).selectOption('fleet-switch');
        assert.match(await guide.locator('pre').textContent(), /login --user user@example\.com/);
        await page.getByLabel('终端操作',{exact:true}).selectOption('fleet-login');
        assert.match(await guide.locator('pre').textContent(), /agf\.cmd" login$/);
        await page.getByLabel('终端操作',{exact:true}).selectOption('status');
        assert.match(await guide.locator('pre').textContent(), /status --json/);
        assert.match(await guide.locator('pre').textContent(), /agy status --profile work/);
        await page.getByLabel('终端操作',{exact:true}).selectOption('start');
        assert.match(await guide.locator('pre').textContent(), /agy use --profile work --/);
        await page.getByLabel('本机启动 Agent',{exact:true}).selectOption('pi');
        await page.getByLabel('终端操作',{exact:true}).selectOption('status');
        assert.match(await guide.locator('pre').textContent(), /run pi info/);
        await page.getByLabel('终端操作',{exact:true}).selectOption('login');
        assert.equal(await guide.locator('.native-command-card').isVisible(),false);
        await guide.getByText('agf 尚未提供此 Agent 的原生登录动作', {exact:false}).waitFor();
        await page.getByLabel('本机启动 Agent',{exact:true}).selectOption('codex');
        assert.match(await guide.locator('pre').textContent(), /codex login/);
        assert.equal(await guide.getByRole('button',{name:'复制命令',exact:true}).isEnabled(),true);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
        await page.screenshot({path:'/tmp/fleet-native-web/launch-guide-' + width + '.png',fullPage:true});
        assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
      } else if (['create', 'task-recovery', 'missing-targets', 'refresh-targets', 'target-resume', 'target-cache-resume', 'target-links', 'offline-target'].includes(scenario)) {
        let offline = true;
        if (scenario === 'missing-targets') await page.route('**/api/machines/*/task-targets', route =>
          route.fulfill({status:404,contentType:'application/json',body:JSON.stringify({error:'not_found'})}));
        if (scenario === 'refresh-targets' || scenario === 'offline-target') await page.route('**/api/status', async route => {
          const response = await route.fetch(), body = await response.json();
          if (scenario === 'offline-target') body.machines.push({...body.machines[0],machine:'other-online',online:true});
          if (offline) for (const machine of body.machines) if (machine.machine !== 'other-online') machine.online = false;
          await route.fulfill({response, json: body});
        });
        await page.goto(origin + '/assistant?view=computer' + (scenario === 'offline-target' ? '&machine=m1' : ''));
        if (scenario === 'offline-target') {
          await page.getByText('所选节点当前离线。仍可阅读已同步会话；恢复连接后刷新，或手动选择其它节点。',{exact:true}).waitFor();
          assert.equal(await page.getByLabel('电脑节点',{exact:true}).inputValue(),'m1','an explicit offline target must never switch to another machine');
          assert.equal(await page.getByRole('button',{name:'发送给电脑 Agent'}).isDisabled(),true);
          offline = false;
          await page.getByRole('button',{name:'刷新节点与目录',exact:true}).click();
          await page.waitForFunction(() => !document.querySelector('[aria-label="发送给电脑 Agent"]').disabled);
          assert.equal(await page.getByLabel('电脑节点',{exact:true}).inputValue(),'m1');
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        } else if (['target-resume','target-cache-resume'].includes(scenario)) {
          await page.getByLabel('项目',{exact:true}).selectOption('agent-fleet');
          await page.getByLabel('给电脑 Agent 的消息').fill('Retain my draft');
          const settings = scenario === 'target-resume';
          await page.evaluate(path => window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path}})),settings ? '/settings/general' : '/assistant?view=sessions');
          if (!settings) await page.locator('.native-directory').waitFor();
          let releaseStatus;
          const statusHeld = new Promise(resolve => {releaseStatus=resolve;});
          await page.route('**/api/status', async route => {
            await statusHeld;
            const response = await route.fetch(), body = await response.json();
            for (const machine of body.machines) machine.online = false;
            await route.fulfill({response,json:body});
          });
          if (settings) await page.getByRole('button',{name:'关闭设置',exact:true}).click();
          else await page.evaluate(() => window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path:'/assistant?view=computer'}})));
          await page.waitForURL('**/assistant?view=computer');
          assert.equal(await page.getByRole('button',{name:'发送给电脑 Agent'}).isDisabled(),true,
            'returning to a cached draft must verify node readiness before enabling send');
          releaseStatus();
          await page.getByText('所选节点当前离线。仍可阅读已同步会话；恢复连接后刷新，或手动选择其它节点。',{exact:true}).waitFor();
          assert.equal(await page.getByLabel('电脑节点',{exact:true}).inputValue(),'m1');
          assert.equal(await page.getByLabel('给电脑 Agent 的消息').inputValue(),'Retain my draft');
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        } else if (scenario === 'target-links') {
          await page.getByLabel('项目',{exact:true}).selectOption('agent-fleet');
          assert.match(await page.getByRole('link',{name:'查看此节点会话',exact:true}).getAttribute('href'), /machine=m1/);
          assert.match(await page.getByRole('link',{name:'管理此节点',exact:true}).getAttribute('href'), /\/machine\/m1$/);
          await page.getByRole('link',{name:'查看此节点会话',exact:true}).click();
          await page.locator('.native-session-card').first().waitFor();
          assert.equal(await page.getByLabel('筛选电脑').inputValue(),'m1');
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        } else if (scenario === 'missing-targets') {
          await page.getByText('当前服务尚未提供节点启动目录。已有会话仍可打开和阅读。',{exact:true}).waitFor();
          assert.equal(await page.getByRole('button',{name:'发送给电脑 Agent'}).isDisabled(),true);
          assert.equal(writes,0);
        } else if (scenario === 'refresh-targets') {
          await page.getByText('暂无在线节点，请连接电脑后刷新节点与目录。', {exact:true}).waitFor();
          assert.equal(await page.getByRole('button',{name:'发送给电脑 Agent'}).isDisabled(),true);
          offline = false;
          await page.getByRole('button',{name:'刷新节点与目录',exact:true}).click();
          await page.waitForFunction(() => !document.querySelector('[aria-label="发送给电脑 Agent"]').disabled);
          await page.getByLabel('项目',{exact:true}).selectOption('agent-fleet');
          assert.equal(await page.getByLabel('电脑节点',{exact:true}).locator('option').count(),1, 'refresh must not duplicate nodes');
          assert.equal(writes,0, 'refresh only reads status and targets');
        } else {
          let releaseCreate;
          const createHeld = new Promise(resolve => {releaseCreate=resolve;});
          if (scenario === 'create') await page.route('**/api/tasks', async route => {
            if (route.request().method() !== 'POST') return route.continue();
            await createHeld; await route.continue();
          });
          let rejectedTask = false;
          const taskRequests = [];
          if (scenario === 'task-recovery') {
            page.on('request', request => {if(request.method() === 'POST' && request.url().endsWith('/api/tasks')) taskRequests.push(request.postDataJSON());});
            await page.route('**/api/tasks', async route => {
              const response = await route.fetch();
              if (!rejectedTask) {rejectedTask = true; await route.abort('failed');}
              else await route.fulfill({response});
            });
          }
          await page.getByLabel('项目',{exact:true}).selectOption('agent-fleet');
          await page.getByLabel('给电脑 Agent 的消息').fill('Start a real native task');
          await page.getByRole('button',{name:'发送给电脑 Agent'}).click();
          if (scenario === 'create') {
            await page.locator('.native-delivery-text').getByText('Start a real native task',{exact:true}).waitFor();
            assert.match(await page.locator('.native-delivery-card').innerText(),/正在发送/);
            assert.equal(await page.getByRole('button',{name:'发送给电脑 Agent'}).isDisabled(),true);
            assert.equal(await page.getByLabel('电脑节点',{exact:true}).isDisabled(),true);
            assert.match(await page.locator('.native-composer-target').innerText(),/m1/);
            releaseCreate();
          }
          if (scenario === 'task-recovery') {
            await page.getByRole('button',{name:'查询或重试同一启动'}).waitFor();
            assert.equal(writes,1);
            await page.reload();
            await page.getByRole('button',{name:'查询或重试同一启动'}).waitFor();
            await page.getByRole('button',{name:'查询或重试同一启动'}).click();
            await page.waitForURL(/\/task\/[^?]+\?view=chat/);
            assert.equal(writes,2);
            assert.equal(taskRequests[0].client_token,taskRequests[1].client_token);
            assert.equal(taskRequests[0].instruction,taskRequests[1].instruction);
            assert.equal(taskRequests[0].machine,taskRequests[1].machine);
            await page.close(); continue;
          }
          await page.waitForURL(/\/task\/[^?]+\?view=chat/);
          assert.match(await page.locator('.native-delivery-card').innerText(), /启动请求已入队/);
          assert.doesNotMatch(await page.locator('.native-delivery-card').innerText(), /已交付到原会话/);
          assert.equal(await page.locator('.native-delivery-text').isVisible(),true,
            'accepted startup must keep the user prompt visible while native history is unavailable');
          const binding = await page.request.post(origin + '/_fixture/bind-task');
          assert.equal(binding.status(),200);
          await page.waitForURL(/\/session\/runner_fixture_[^?]+\?view=chat/,{timeout:16000});
          assert.equal(writes,1);
          await page.reload(); await page.locator('.native-chat-view').waitFor();
        }
      } else {
        if (['agf-history-recovery','agf-live-recovery','agf-window-recovery'].includes(scenario)) {
          let metadataFailing = false, failedReads = 0;
          const historyCursors = [];
          await page.route('**/api/sessions/' + sid, route => metadataFailing
            ? route.fulfill({status:503,json:{error:'metadata_unavailable'}}) : route.continue());
          page.on('request', request => {
            const url = new URL(request.url());
            if (!url.pathname.endsWith('/sessions/' + sid + '/events')) return;
            if (metadataFailing) failedReads++;
            if (url.searchParams.has('before_cursor')) historyCursors.push(url.searchParams.get('before_cursor'));
          });
          await page.goto(origin + '/session/' + sid + '?view=chat');
          await page.locator('.native-capture-notice').filter({hasText:'本机交互终端'}).waitFor();
          if (scenario === 'agf-window-recovery') {
            const older = page.getByRole('button',{name:'加载更早记录',exact:true});
            // Load a full retained window, then let an outage's readable page
            // displace old records. Those discarded rows must stay reloadable.
            let count = await page.locator('.native-terminal-record').count();
            while (count < 500) {
              await older.click();
              count += 100;
              await page.waitForFunction(expected=>document.querySelectorAll('.native-terminal-record').length===expected,count);
            }
            const retained = page.locator('.native-terminal-record').filter({hasText:'HISTORY_RECORD_150'});
            await retained.waitFor(); metadataFailing = true;
            const response = await page.request.post(origin + '/_fixture/native-event');
            assert.deepEqual((await response.json()).rejected,[]);
            await page.evaluate(() => window.dispatchEvent(new Event('focus')));
            await page.locator('.native-chat-notice .err').waitFor();
            assert.equal(await retained.count(),0,'the bounded live window actually discarded this old record');
            metadataFailing = false;
            await page.getByRole('button',{name:'重新连接',exact:true}).click();
            await page.waitForFunction(()=>!document.querySelector('.native-chat-notice .err'));
            // Mobile may have one additional retained batch from desktop.
            for (let n=0;n<3 && !await retained.count();n++) {
              await older.click();
              await page.waitForFunction(()=>!document.querySelector('.native-thread > button:not([hidden])')?.disabled);
            }
            await retained.waitFor();
          } else if (scenario === 'agf-history-recovery') {
            const older = page.getByRole('button',{name:'加载更早记录',exact:true});
            await older.waitFor();
            // Let initial directory/focus wakeups finish before injecting the
            // history outage; their onError handler cancels queued history work.
            await page.waitForLoadState('networkidle');
            metadataFailing = true;
            const isHistoryResponse = response => {
              const url = new URL(response.url());
              return url.pathname.endsWith('/sessions/' + sid + '/events') && url.searchParams.has('before_cursor');
            };
            // A concurrent live read can report its error before the queued
            // historical read completes. Keep the outage until that page arrives.
            const failedHistory = page.waitForResponse(isHistoryResponse);
            await older.click();
            await (await failedHistory).finished();
            await page.locator('.native-chat-notice .err').waitFor();
            assert.equal(await older.isVisible(),true,'unverified filtered history cannot exhaust the terminal history');
            const recoveredHistory = page.waitForResponse(isHistoryResponse);
            metadataFailing = false; await older.click();
            await (await recoveredHistory).finished();
            await page.locator('.native-terminal-record').filter({hasText:'HISTORY_RECORD_020'}).waitFor();
            assert.equal(historyCursors.length,2,'both failed and recovered history pages must be observed');
            assert.equal(historyCursors[0],historyCursors[1],'history recovery must reread the original trusted boundary');
            await older.click();
            await page.locator('.native-terminal-record').filter({hasText:'HISTORY_RECORD_000'}).waitFor();
            assert.equal(await page.locator('.native-terminal-record').count(),206,'no terminal record is skipped by metadata failure');
          } else {
            const generation = width === 1440 ? 1 : 2;
            metadataFailing = true;
            const response = await page.request.post(origin + '/_fixture/native-event');
            assert.deepEqual((await response.json()).rejected,[]);
            await page.evaluate(() => window.dispatchEvent(new Event('focus')));
            await page.locator('.native-chat-notice .err').waitFor();
            await page.waitForTimeout(450);
            assert.ok(failedReads <= 2,'metadata outage must back off instead of spinning on the same backlog: ' + failedReads);
            metadataFailing = false;
            await page.getByRole('button',{name:'重新连接',exact:true}).click();
            await page.locator('.native-terminal-record').filter({hasText:'BACKLOG_' + generation + '_001'}).waitFor();
            await page.getByText('BACKLOG_' + generation + '_150',{exact:true}).waitFor();
          }
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'local-profile' || scenario === 'profile-revocation') await page.route('**/api/machines/m1', async route => {
          const response = await route.fetch(), body = await response.json();
          body.current.local_profiles = [
            {profile_id:'local-a',family:'codex',label:'Primary provider',current:true},
            {profile_id:'local-b',family:'codex',label:'Alternate provider',current:false},
            {profile_id:'foreign',family:'claude_code',label:'Other Agent',current:false},
          ];
          await route.fulfill({response,json:body});
        });
        const sourceResponse = scenario === 'source-record' ? page.waitForResponse(response =>
          response.url().includes('/api/sessions/' + sid + '/events') &&
          response.url().includes('include_source=0')) : null;
        if (scenario === 'snapshot-revision') await page.request.post(origin + '/_fixture/native-event',{data:{reset_snapshot:true}});
        if (scenario === 'task-results-binding') {
          let release;
          const held = new Promise(resolve => {release=resolve;});
          await page.route('**/api/sessions/' + sid, async route => {
            const response = await route.fetch(); await held; await route.fulfill({response});
          },{times:1});
          await page.goto(origin + '/task/' + taskId + '?view=chat');
          if (width === 390) await page.getByRole('button',{name:'工作面板',exact:true}).click();
          await page.getByRole('tab',{name:'任务结果',exact:true}).click();
          await page.getByRole('button',{name:'查看原任务结果',exact:true}).click();
          const status = page.locator('.native-results > [role=status]');
          await status.filter({hasText:'原任务状态：已完成'}).waitFor();
          release();
          await page.getByText('Native answer from persisted transcript',{exact:true}).waitFor();
          assert.equal(await status.textContent(),'原任务状态：已完成','session detail must not invalidate a result already bound by the task response');
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'native-stream-interruption') {
          const response = await page.request.post(origin + '/_fixture/native-event',{data:{phase:'start'}});
          assert.deepEqual((await response.json()).rejected,[]);
        }
        const pendingHistoryCursors = [];
        if (scenario === 'history-pending-retry') await page.route('**/api/sessions/' + sid + '/events?*', route => {
          const before = new URL(route.request().url()).searchParams.get('before_cursor');
          if (!before) return route.continue();
          pendingHistoryCursors.push(before);
          if (pendingHistoryCursors.length <= 2) return route.fulfill({status:503,
            headers:{'Retry-After':'2'}, json:{ok:false,error:'native_history_pending',detail:'History is being recovered',request_id:null}});
          return route.continue();
        });
        await page.goto(origin + '/session/' + sid + '?view=chat');
        if (scenario === 'agf-terminal') {
          await page.locator('.native-capture-notice').filter({hasText:'本机交互终端'}).waitFor();
          const record = page.locator('.native-terminal-record');
          await record.waitFor();
          assert.equal(await record.locator('details').evaluate(node => node.open),false,
            'raw terminal output stays collapsed alongside canonical messages');
          await record.locator('summary').click();
          await record.getByText('TERMINAL_RECORD_LITERAL <script>not markup</script>',{exact:false}).waitFor();
          assert.equal(await record.locator('script').count(),0);
          if (width < 1100) await page.getByRole('button',{name:'工作面板',exact:true}).click();
          await page.getByRole('button',{name:'管理会话与本机配置'}).click();
          await page.getByRole('tab',{name:'会话',exact:true}).click();
          const context = page.locator('.native-context');
          await context.getByText('本机交互启动 · agf',{exact:true}).waitFor();
          await context.getByText('PTY · macOS / Linux',{exact:true}).waitFor();
          await context.getByText('尚未绑定原生会话',{exact:true}).waitFor();
          assert.equal(await page.getByText('Native answer from persisted transcript',{exact:true}).count(),1,
            'terminal records remain distinct from canonical assistant turns');
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'native-stream-interruption') {
          const generation = width === 1440 ? 1 : 2;
          const message = page.locator('.assistant-message.assistant').filter({hasText:'LIVE_' + generation});
          const tool = page.locator('tool-call-badge[name="Read ' + generation + '"]');
          await message.waitFor(); await tool.waitFor();
          const thinking = page.locator('thinking-block').filter({hasText:'Agent 正在执行'}).last();
          await thinking.waitFor();
          assert.equal(await tool.locator('#drawer').isVisible(),true,'tool details are visible without an extra click');
          assert.equal(await message.locator('stream-markdown').getAttribute('is-streaming'),'');
          assert.equal(await tool.getAttribute('status'),'running');
          await tool.getByRole('button').click();
          assert.equal(await tool.getByRole('button').getAttribute('aria-expanded'),'false');
          await tool.getByRole('button').click();
          const push = async phase => {
            const response = await page.request.post(origin + '/_fixture/native-event',{data:{phase}});
            assert.deepEqual((await response.json()).rejected,[]);
            await page.evaluate(() => window.dispatchEvent(new Event('focus')));
          };
          await push('delta');
          await message.locator('stream-markdown[content="LIVE_' + generation + ' 🌲 incremental"]').waitFor();
          assert.equal(await message.locator('stream-markdown').getAttribute('is-streaming'),'');
          assert.equal(await message.count(),1,'incremental text must update its existing native message');
          await push('fail');
          await message.getByText('输出已中断，已收到的内容保留。',{exact:true}).waitFor();
          assert.equal(await message.locator('stream-markdown').getAttribute('is-streaming'),null);
          assert.equal(await tool.getAttribute('status'),'unknown');
          assert.equal(await tool.getByRole('button').getAttribute('aria-expanded'),'true');
          await push('late-result');
          await tool.getByText('late <img src=x onerror=alert(1)>',{exact:true}).waitFor();
          assert.equal(await tool.getAttribute('status'),'success');
          assert.equal(await tool.locator('img').count(),0);
          assert.equal(await tool.getByRole('button').getAttribute('aria-expanded'),'true');
          await page.screenshot({path:'/tmp/fleet-native-web/native-stream-interruption-' + width + '.png',fullPage:true});
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'zcode-desktop-tools') {
          const notice = page.locator('.native-capture-notice');
          await notice.filter({hasText:'空闲后同步正文与工具记录'}).waitFor();
          assert.match(await notice.innerText(), /不代表完整历史/);
          const read = page.locator('tool-call-badge').filter({hasText:'Read · README.md'});
          assert.equal(await read.getByRole('button').getAttribute('aria-expanded'),'true');
          await read.getByText('README <script>literal</script>',{exact:true}).waitFor();
          assert.match(await read.innerText(), /已完成/);
          assert.match(await read.getAttribute('args'), /file_path/);
          assert.equal(await page.locator('tool-call-badge').count(),width === 1440 ? 1 : 2);
          assert.equal(await read.locator('script').count(),0);
          const response = await page.request.post(origin + '/_fixture/native-event');
          assert.equal(response.status(),200);
          const bash = page.locator('tool-call-badge').filter({hasText:'Bash · npm test'});
          await bash.waitFor({timeout:16000});
          assert.equal(await bash.getByRole('button').getAttribute('aria-expanded'),'true');
          await bash.getByText('Tests failed <img src=x onerror=alert(1)>',{exact:true}).waitFor();
          assert.match(await bash.innerText(), /失败/);
          assert.equal(await bash.locator('img').count(),0);
          assert.equal(await read.getByRole('button').getAttribute('aria-expanded'),'true');
          await page.request.post(origin + '/_fixture/native-event');
          await page.waitForTimeout(4500);
          assert.equal(await page.locator('tool-call-badge').count(),2,'replayed native tools remain unique');
          assert.equal(await page.getByText('PRIVATE_REASONING_SENTINEL',{exact:true}).count(),0);
          assert.equal(await page.locator('.native-capture-notice').count(),1);
          assert.equal(await notice.evaluate(node => {
            const rect = node.getBoundingClientRect();
            return rect.top >= 0 && rect.bottom <= innerHeight;
          }),true,'the sync explanation stays visible when the transcript follows new tool records');
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
          await page.screenshot({path:'/tmp/fleet-native-web/' + scenario + '-' + width + '.png',fullPage:true});
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'source-record') {
          const body = await (await sourceResponse).json();
          assert.equal(body.events.some(event => event.kind === 'source_record'), false);
          assert.equal(JSON.stringify(body).includes('PRIVATE_REASONING_SENTINEL'), false);
          assert.equal(await page.getByText('PRIVATE_REASONING_SENTINEL',{exact:true}).count(),0);
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'native-metadata') {
          await page.getByRole('heading',{name:'VM native title',exact:true}).waitFor();
          const context = page.locator('.native-context');
          const detail = await context.innerText();
          for (const fact of ['client-1.2','provider-y','model-x','原生开始','持续时间',
            '接入协议','已采集信息','历史完整度','会话正文','工具调用','工具结果',
            '原生会话名','尚未确认','操作权限以当前授权为准']) {
            assert.ok(detail.includes(fact), 'missing session detail fact: ' + fact + '\n' + detail);
          }
          await page.getByText('会话信息更新 · model-x / provider-y',{exact:true}).waitFor();
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'history-pending-retry') {
          await page.getByText('History page message 204',{exact:true}).waitFor();
          const older = page.getByRole('button',{name:'加载更早记录',exact:true});
          await older.click();
          await page.locator('.native-chat-notice .err').waitFor();
          assert.equal(await page.getByText('History page message 204',{exact:true}).count(),1);
          await page.getByText('History page message 5',{exact:true}).waitFor({timeout:16000});
          assert.equal(pendingHistoryCursors.length,3,'pending history must retry automatically');
          assert.equal(new Set(pendingHistoryCursors).size,1,'all recovery retries retain the original before cursor');
          await page.getByRole('button',{name:'加载更早记录',exact:true}).click();
          await page.getByText('History page message 0',{exact:true}).waitFor();
          assert.equal(await page.locator('.assistant-message.assistant').count(),206,'all history survives with no repeated messages');
          assert.equal(writes,0,'read retries never resend a message or control command');
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'history-pagination') {
          await page.getByText('History page message 104',{exact:true}).waitFor();
          const loadOlder = page.getByRole('button',{name:'加载更早记录'});
          if (!await loadOlder.isVisible().catch(() => false)) throw new Error('tail page has no older-history action; notice=' + await page.locator('.native-history-notice').innerText() + ', button=' + await page.locator('.native-thread button').first().evaluate(node => node.outerHTML).catch(() => '' ) + ', messages=' + await page.locator('.assistant-message').count());
          await page.getByRole('button',{name:'加载更早记录'}).click();
          await page.getByText('History page message 0',{exact:true}).waitFor();
          assert.equal(await page.locator('.assistant-message').count() >= 105,true);
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        await page.getByText('Native answer from persisted transcript', {exact:true}).waitFor();
        if (['local-profile','stale-authority','control-confirmation','profile-revocation'].includes(scenario)) {
          if (scenario === 'stale-authority') await page.getByLabel('自定义回答').fill('preserve answer during reconnect');
          if (width === 390) await page.getByRole('button',{name:'工作面板',exact:true}).click();
          await page.getByRole('tab',{name:'操作',exact:true}).click();
          if (scenario === 'local-profile' || scenario === 'profile-revocation') {
            const picker = page.getByLabel('本机模型配置',{exact:true});
            await picker.selectOption('local-b');
            assert.equal(await picker.locator('option').count(),2,'profiles are scoped to the current Agent family');
            await page.waitForTimeout(4500);
            assert.equal(await picker.inputValue(),'local-b','read polling preserves unsent profile choice');
            if (scenario === 'profile-revocation') {
              await page.route('**/api/sessions/' + sid, async route => {
                const response = await route.fetch(), body = await response.json();
                body.session.adoption_status = 'revoked';
                body.session.allowed_actions = []; body.session.control_capability = 'unavailable';
                await route.fulfill({response,json:body});
              });
              await page.evaluate(() => window.dispatchEvent(new Event('focus')));
              await page.locator('.native-access').filter({hasText:'纳管已撤销'}).waitFor();
              assert.equal(await picker.isVisible(),false);
              assert.equal(await page.getByRole('button',{name:'暂停会话',exact:true}).count(),0);
              assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
            }
            const posted = page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/source/control'));
            await page.getByRole('button',{name:'应用本机配置',exact:true}).click();
            const request = await posted;
            assert.deepEqual(request.postDataJSON(), {action:'apply_local_profile',reason_code:'operator_requested',payload:{profile_id:'local-b'}});
            await page.locator('.native-operation-feedback').filter({hasText:'已入队'}).waitFor();
            assert.equal(writes,1);
          } else if (scenario === 'control-confirmation') {
            await page.getByRole('button',{name:'终止会话',exact:true}).click();
            const dialog = page.getByRole('dialog',{name:'确认会话控制',exact:true});
            await dialog.getByRole('button',{name:'取消',exact:true}).click();
            assert.equal(writes,0,'cancel does not enqueue control');
            await page.getByRole('button',{name:'终止会话',exact:true}).click();
            await page.keyboard.press('Escape');
            assert.equal(await dialog.isVisible(),false,'Escape closes the confirmation only');
            assert.equal(await page.locator('.assistant-inspector').isVisible(),true,'Escape must preserve the inspector');
            assert.equal(writes,0);
            await page.getByRole('button',{name:'终止会话',exact:true}).click();
            const posted = page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/source/control'));
            await dialog.getByRole('button',{name:'确认执行',exact:true}).click();
            assert.deepEqual((await posted).postDataJSON(),{action:'terminate_session',reason_code:'operator_requested'});
            await page.locator('.native-operation-feedback').filter({hasText:'已入队'}).waitFor();
            assert.equal(writes,1);
            assert.equal(await page.getByRole('button',{name:'终止会话',exact:true}).isDisabled(),true);
          } else {
            await page.getByRole('button',{name:'暂停会话',exact:true}).waitFor();
            await page.route('**/api/sessions/' + sid, route => route.fulfill({status:503,json:{error:'temporarily_unavailable'}}));
            await page.evaluate(() => window.dispatchEvent(new Event('focus')));
            await page.getByText('权限状态暂不可确认，请重新连接后再操作。',{exact:true}).waitFor();
            assert.equal(await page.getByRole('button',{name:'暂停会话',exact:true}).isDisabled(),true);
            if (width === 390) await page.getByRole('button',{name:'收起工作面板',exact:true}).click();
            assert.equal(await page.getByRole('button',{name:'发送给电脑 Agent'}).isDisabled(),true);
            assert.equal(await page.getByLabel('自定义回答').isDisabled(),true,'authority failure also disables question answers');
            assert.equal(await page.getByLabel('自定义回答').inputValue(),'preserve answer during reconnect');
            assert.equal(writes,0);
          }
          await page.screenshot({path:'/tmp/fleet-native-web/' + scenario + '-' + width + '.png',fullPage:true});
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false,'no operation panel overflow');
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'continuation-results') {
          let turnReads = 0, patchReads = 0;
          page.on('request', request => {
            if (/\/results(?:\?|$)/.test(request.url())) turnReads++;
            if (/\/results\/cmd_/.test(request.url())) patchReads++;
          });
          if (width < 1100) await page.getByRole('button',{name:'工作面板',exact:true}).click();
          await page.getByRole('tab',{name:'任务结果',exact:true}).click();
          assert.equal(turnReads,0, 'turn results remain on demand');
          await page.getByRole('button',{name:'查看续聊成果',exact:true}).click();
          const body = page.locator('.native-turn-result-body');
          await body.locator(':scope > details').first().waitFor();
          assert.equal(await body.locator(':scope > details').count(),20);
          assert.equal(patchReads,0, 'directory never downloads patch bodies');
          await page.getByRole('button',{name:'加载更早成果',exact:true}).click();
          await page.waitForFunction(() => document.querySelectorAll('.native-turn-result-body > details').length === 23);
          assert.equal(await page.getByRole('button',{name:'加载更早成果',exact:true}).isVisible(),false);
          assert.equal(await body.getByText('cmd_turn_00',{exact:true}).count(),1);
          const first = body.locator(':scope > details').first();
          await first.locator(':scope > summary').click();
          await first.getByRole('button',{name:'读取本轮详情',exact:true}).click();
          await first.getByText('本轮 diff',{exact:true}).click();
          assert.ok((await first.innerText()).includes('<img src=x onerror=alert(1)> TURN_DETAIL'));
          assert.equal(await body.locator('img,script').count(),0);
          assert.equal(patchReads,1);
          await page.evaluate(async () => {
            const {mountTurnResults} = await import('/assets/views/agent-chat/turn-results.js');
            const host = document.createElement('div'); document.body.append(host);
            const pending = [], settle = () => new Promise(resolve => setTimeout(resolve,0));
            const row = {command_id:'cmd_fixture',execution_state:'succeeded',duration_s:1,finished_at:'2026-11-23T12:00:00Z'};
            const ui = mountTurnResults(host,{
              readContinuationResults:async () => ({results:[row],has_more:false,before_cursor:'1'}),
              readContinuationResult:(_sid,_cid,signal) => new Promise(resolve => pending.push({signal,resolve})),
            });
            ui.update('s'); host.querySelector('button').click(); await settle();
            const action = host.querySelector('.native-turn-result-body button');
            action.click(); ui.suspend();
            if (!pending[0].signal.aborted || action.disabled) throw new Error('turn detail not aborted and reenabled');
            ui.resume(); action.click();
            pending[0].resolve({collection_state:'complete',diff_patch:'STALE_TURN'}); await settle();
            if (!action.disabled || host.textContent.includes('STALE_TURN')) throw new Error('old turn request altered resumed request');
            pending[1].resolve({collection_state:'complete',diff_patch:'CURRENT_TURN'}); await settle();
            if (action.disabled || !host.textContent.includes('CURRENT_TURN')) throw new Error('current turn request not published');
            ui.dispose(); host.remove();
          });
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'results' || scenario === 'result-file-concurrency') {
          let resultGets = 0;
          page.on('request', request => {if (/\/api\/tasks\/.+\/(files|diff)/.test(request.url())) resultGets++;});
          if (width < 1100) await page.getByRole('button',{name:'工作面板',exact:true}).click();
          await page.getByRole('tab',{name:'任务结果',exact:true}).click();
          assert.equal(resultGets,0,'result snapshots are fetched only on request');
          await page.getByRole('button',{name:'查看原任务结果',exact:true}).click();
          await page.getByText('pytest · 通过 12 · 失败 0 · 跳过 1 · 错误 0 · 1.2 秒',{exact:true}).waitFor();
          if (scenario === 'result-file-concurrency') {
            let release;
            const held = new Promise(resolve => {release=resolve;});
            await page.route('**/api/tasks/*/files/test.py', async route => {
              const response = await route.fetch();
              await held; await route.fulfill({response}).catch(() => {});
            });
            const first = page.locator('.native-result-files details').filter({has:page.locator('summary',{hasText:/^test.py/})});
            const second = page.locator('.native-result-files details').filter({has:page.locator('summary',{hasText:/^other.py/})});
            await first.locator('summary').click();
            const requested = page.waitForRequest('**/api/tasks/*/files/test.py');
            await first.getByRole('button',{name:'读取文件快照',exact:true}).click();
            await requested;
            await second.locator('summary').click();
            await second.getByRole('button',{name:'读取文件快照',exact:true}).click();
            await second.locator('pre').waitFor();
            release();
            await first.locator('pre').waitFor();
            assert.equal(await first.locator('pre').innerText(),'print("<img src=x onerror=alert(1)>")\n');
            assert.equal(await second.locator('pre').innerText(),'second retained snapshot\n');
            await page.evaluate(async () => {
              const {mountNativeResults} = await import('/assets/views/agent-chat/results.js');
              const host = document.createElement('div'); document.body.append(host);
              const pending = [];
              const settle = () => new Promise(resolve => setTimeout(resolve,0));
              const ui = mountNativeResults(host,{
                readResults:async () => ({task:{state:'succeeded'},files:[{path:'fixture.py'}]}),
                readResultFile:(_id,_sid,_path,signal) => new Promise(resolve => pending.push({signal,resolve})),
              });
              ui.update('t','s'); host.querySelector('button').click(); await settle();
              const action = host.querySelector('.native-result-files button');
              action.click(); ui.suspend();
              if (!pending[0].signal.aborted || action.disabled) throw new Error('file read was not cancelled on suspension');
              ui.resume(); action.click();
              pending[0].resolve({content:'STALE_FILE'}); await settle();
              if (!action.disabled || host.textContent.includes('STALE_FILE')) throw new Error('late read changed the resumed file request');
              pending[1].resolve({content:'CURRENT_FILE'}); await settle();
              if (action.disabled || !host.textContent.includes('CURRENT_FILE')) throw new Error('resumed file read did not publish');
              action.click(); ui.update('new','new-session');
              if (!pending[2].signal.aborted) throw new Error('identity change did not abort file read');
              pending[2].resolve({content:'WRONG_SESSION_FILE'}); await settle();
              if (host.textContent.includes('WRONG_SESSION_FILE')) throw new Error('file published to a different session');
              ui.dispose(); host.remove();
            });
            assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
          }
          await page.getByText('保留的 diff',{exact:true}).click();
          assert.ok((await page.locator('.native-result-body').innerText()).includes('<img src=x onerror=alert(1)>'));
          assert.equal(await page.locator('.native-result-body img,.native-result-body script').count(),0);
          const file = page.locator('.native-result-files details').filter({has:page.locator('summary',{hasText:/^test.py/})});
          await file.locator('summary').click();
          await file.getByRole('button',{name:'读取文件快照',exact:true}).click();
          await file.locator('pre').waitFor();
          assert.equal(await file.locator('pre').innerText(),'print("<img src=x onerror=alert(1)>")\n');
          assert.equal(await page.locator('.native-result-body img,.native-result-body script').count(),0);
          assert.equal(writes,0);
          assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'result panel must fit narrow screens');
          // Exercise lifecycle with an actual module and delayed service: abort
          // plus generation guard must prevent a late result from painting.
          await page.evaluate(async () => {
            const {mountNativeResults} = await import('/assets/views/agent-chat/results.js');
            const host = document.createElement('div'); document.body.append(host);
            let release, signal;
            const pending = new Promise(resolve => {release=resolve;});
            const ui = mountNativeResults(host,{readResults:async (_id,_sid,s) => {signal=s;return pending;}});
            ui.update('old','old-session'); host.querySelector('button').click();
            ui.suspend(); if (!signal.aborted) throw new Error('suspend did not abort');
            ui.resume(); ui.update('new','new-session');
            release({task:{state:'succeeded',result:{log_summary:'STALE_RESULT'}},files:[]});
            await new Promise(resolve => setTimeout(resolve,0));
            if (host.textContent.includes('STALE_RESULT')) throw new Error('stale result painted');
            ui.dispose(); host.remove();
          });
          await page.screenshot({path:'/tmp/fleet-native-web/results-' + width + '.png',fullPage:true});
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'snapshot-revision') {
          await page.getByText('查看完整原文',{exact:true}).click();
          await page.request.post(origin + '/_fixture/native-event');
          await page.waitForFunction(() => document.querySelectorAll('.assistant-message.assistant').length === 2 &&
            document.querySelectorAll('.assistant-message.assistant')[1].querySelector('stream-markdown')?.getAttribute('content') === 'Live native update',null,{timeout:12000});
          assert.equal(await page.locator('.native-full-text').count(),0,'final short snapshot must remove the superseded full-text disclosure');
          assert.equal((await page.locator('.native-chat-view').textContent()).includes('OLD_SNAPSHOT_'),false,'superseded content must leave the DOM');
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'long-message') {
          await page.getByText('查看完整原文',{exact:true}).click();
          const full = page.locator('.native-full-text');
          await page.request.post(origin + '/_fixture/native-event');
          await page.waitForFunction(() => document.querySelector('.native-full-text pre')?.textContent.endsWith('Live native update'));
          assert.equal(await full.evaluate(node => node.open),true, 'stream update must keep full-text disclosure open');
          assert.equal(await full.locator('pre').evaluate(node => node.textContent.length),33000 + 'Live native update'.length);
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'revoked') {
          assert.equal(await page.getByRole('button',{name:'发送给电脑 Agent'}).isDisabled(),true);
          assert.equal(await page.getByRole('button',{name:'暂停会话',exact:true}).count(),0);
          assert.equal(writes,0);
          await page.screenshot({path:'/tmp/fleet-native-web/' + scenario + '-' + width + '.png',fullPage:true});
          assert.deepEqual(errors,[]); await page.close(); continue;
        }
        if (scenario === 'question-draft') {
          const answer = page.getByLabel('自定义回答');
          await answer.fill('retain native question draft');
          await answer.evaluate(node => {window.originalNativeQuestion = node; node.focus(); node.setSelectionRange(3,9);});
          await page.waitForTimeout(4500);
          assert.equal(await answer.evaluate(node => node === window.originalNativeQuestion && document.activeElement === node && node.selectionStart === 3 && node.selectionEnd === 9),true,'read refresh must preserve question DOM, focus and selection');
          assert.equal(writes,0); assert.deepEqual(errors,[]); await page.close(); continue;
        }
        await page.waitForFunction(() => !document.querySelector('[aria-label="发送给电脑 Agent"]').disabled);
        if (scenario === 'delivery-disclosure') await page.route('**/api/supervisor/receipts/*', async route => {
          const response = await route.fetch(), body = await response.json();
          body.receipt.status = 'succeeded';
          await route.fulfill({response, json:body});
        });
        assert.equal(await page.locator('tool-call-badge').getByRole('button').getAttribute('aria-expanded'),'true');
        await page.getByText('README contents', {exact:true}).waitFor();
        let release;
        const held = new Promise(resolve => {release=resolve;});
        let rejectedFirst = false;
        const messageRequests = [];
        page.on('request', request => {
          if (request.method() === 'POST' && request.url().endsWith('/api/sessions/' + sid + '/messages')) messageRequests.push(request.postDataJSON());
        });
        await page.route('**/api/sessions/' + sid + '/messages', async route => {
          const response = await route.fetch();
          await held;
          if (['lost-response', 'reload-recovery'].includes(scenario) && !rejectedFirst) { rejectedFirst = true; await route.abort('failed'); }
          else await route.fulfill({response});
        });
        await page.getByLabel('给电脑 Agent 的消息').fill('继续');
        await page.getByRole('button',{name:'发送给电脑 Agent'}).click();
        await page.locator('.native-delivery-text').getByText('继续',{exact:true}).waitFor();
        assert.match(await page.locator('.native-delivery-card').innerText(), /正在发送/);
        release();
        if (scenario === 'lost-response' || scenario === 'reload-recovery') {
          if (scenario === 'reload-recovery') {
            assert.equal(await page.evaluate(() => Object.keys(sessionStorage).some(key => key.includes('fleet-native-message'))), true,
              'uncertain message operation must persist before the response is lost');
            await page.reload();
            await page.getByText('Native answer from persisted transcript', {exact:true}).waitFor();
          }
          const recover = page.getByRole('button',{name:'恢复原发送'});
          if (scenario === 'reload-recovery' && !await recover.isVisible().catch(() => false)) {
            throw new Error('recovery card missing after reload; journal=' + await page.evaluate(() => JSON.stringify(Object.keys(sessionStorage).map(key => [key, sessionStorage.getItem(key)]))) + '; pending=' + await page.locator('.native-pending').innerText().catch(() => 'missing'));
          }
          await recover.waitFor();
          assert.equal(writes,1,'unknown write must not retry before explicit recovery');
          await recover.click();
          await page.waitForFunction(() => document.querySelector('.native-delivery-card')?.textContent.includes('已入队'));
          assert.equal(writes,2,'recovery is an explicit replay of the same operation');
          assert.equal(messageRequests[0].client_token, messageRequests[1].client_token);
          assert.equal(messageRequests[0].text, messageRequests[1].text);
        } else {
          if (scenario === 'receipt-failure' || scenario === 'cleanup-receipt') {
            await page.waitForFunction(() => document.querySelector('.native-delivery-card').textContent.includes('已入队'));
            const failed = await page.request.post(origin + '/_fixture/fail-command');
            assert.ok((await failed.json()).commands > 0,'fixture records a real signed command failure');
            await page.evaluate(() => window.dispatchEvent(new Event('focus')));
            await page.waitForFunction(() => document.querySelector('.native-delivery-card').textContent.includes('投递失败'));
            const reason = scenario === 'cleanup-receipt' ? 'escape_unverified' : 'native_session_unbound';
            assert.ok((await page.locator('.native-operation-feedback').textContent()).includes(reason),'node failure reason must reach the operation feedback');
            assert.ok((await page.locator('.native-delivery-card').textContent()).includes(reason),'failure reason must reach the delivery card');
            if (scenario === 'cleanup-receipt') {
              assert.match(await page.locator('.native-operation-feedback').textContent(), /尚未确认原 Agent 进程已完全退出/);
              assert.match(await page.locator('.native-delivery-card').textContent(), /以节点回执确认停止/);
            }
            await page.waitForFunction(() => !document.querySelector('[aria-label="发送给电脑 Agent"]').disabled);
            assert.equal(writes,1,'failed delivery must not retry automatically');
            assert.deepEqual(errors,[]); await page.close(); continue;
          }
          if (scenario === 'delivery-disclosure') {
            const detail = page.locator('details.native-delivery-card');
            await page.waitForFunction(() => document.querySelector('details.native-delivery-card'));
            await detail.evaluate(node => {node.open = true; window.nativeReceiptDisclosure = node;});
            await page.request.post(origin + '/_fixture/native-event');
            await page.getByText('Live native update',{exact:true}).waitFor({timeout:12000});
            assert.equal(await detail.evaluate(node => node === window.nativeReceiptDisclosure && node.open),true, 'read polling must preserve receipt disclosure identity and open state');
            assert.equal(writes,1); assert.deepEqual(errors,[]); await page.close(); continue;
          }
          await page.waitForFunction(() => document.querySelector('.native-delivery-card').textContent.includes('已入队'));
          await page.request.post(origin + '/_fixture/native-event');
          await page.getByText('Live native update',{exact:true}).waitFor({timeout:12000});
          await page.evaluate(() => window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path:'/settings/general'}})));
          await page.getByRole('button',{name:'关闭设置',exact:true}).click();
          await page.waitForURL('**/session/' + sid + '?view=chat');
          assert.equal(writes,1,'settings overlay return must not resubmit');
          if(width===390) {
            await page.getByRole('button',{name:'工作面板',exact:true}).click();
            await page.evaluate(() => window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path:'/assistant?view=sessions'}})));
            await page.locator('.native-directory').waitFor();
            assert.equal(await page.locator('dialog:modal').count(),0,'suspended chat cannot leave the document modal');
            await page.evaluate(sid => window.dispatchEvent(new CustomEvent('fleet:navigate',{detail:{path:'/session/' + sid + '?view=chat'}})),sid);
            await page.getByRole('button',{name:'收起工作面板',exact:true}).click();
          }
        }
      }
      await page.screenshot({path:'/tmp/fleet-native-web/' + scenario + '-' + width + '.png',fullPage:true});
      assert.deepEqual(errors,[]);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false,'no horizontal document overflow');
      await page.close();
    }
  } finally {await browser.close();}
})().catch(error => {console.error(error);process.exit(1);});
