import { expect, test, type BrowserContext, type Page } from "@playwright/test";

type SavedStorageState = Awaited<ReturnType<BrowserContext["storageState"]>>;

let adminStorageState: SavedStorageState | undefined;

function attachErrorGuards(page: Page) {
  const pageErrors: Error[] = [];
  const consoleErrors: string[] = [];

  page.on("pageerror", (err) => {
    pageErrors.push(err);
  });

  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });

  return () => {
    expect(pageErrors, `Unexpected pageerror(s): ${pageErrors.map((e) => e.message).join("; ")}`).toEqual([]);
    expect(consoleErrors, `Unexpected console.error(s): ${consoleErrors.join("; ")}`).toEqual([]);
  };
}

test.describe.serial("Agent Fleet v6 E2E Suite", () => {
  test.beforeEach(async ({ context }) => {
    if (adminStorageState) {
      await context.addCookies(adminStorageState.cookies);
    }
  });

  test("1. Admin First-Run Setup & Session Persistence", async ({ page, context }) => {
    const assertNoErrors = attachErrorGuards(page);

    await page.goto("/");
    await expect(page.getByRole("heading", { name: "初始化管理员账号" })).toBeVisible();

    await page.getByPlaceholder("例如 admin").fill("admin");
    await page.getByPlaceholder("例如 管理员").fill("Admin User");
    await page.getByPlaceholder("输入密码", { exact: true }).fill("StrongPass123!");
    await page.getByPlaceholder("再次输入密码", { exact: true }).fill("StrongPass123!");

    await page.getByRole("button", { name: "创建管理员并进入" }).click();
    await expect(page).toHaveURL(/\/workspace/);
    await expect(page.getByText("Admin User").first()).toBeVisible();

    // Reload to verify cookie session persists across full page navigation
    await page.reload();
    await expect(page).toHaveURL(/\/workspace/);
    await expect(page.getByText("Admin User").first()).toBeVisible();

    adminStorageState = await context.storageState();
    assertNoErrors();
  });

  test("2. Workspace, Hub Assistant & XSS Defense", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);

    await page.goto("/workspace");
    await expect(page.getByRole("tab", { name: "节点会话" })).toBeVisible();
    await expect(page.getByRole("button", { name: "新建对话" }).first()).toBeVisible();

    // Batch cleanup popover & presets
    await page.getByRole("button", { name: "批量清理" }).click();
    await expect(page.getByText("批量归档空闲会话")).toBeVisible();
    await expect(page.getByRole("button", { name: /归档 7 天前空闲会话/ })).toBeVisible();
    await expect(page.getByRole("button", { name: /归档 14 天前空闲会话/ })).toBeVisible();
    await expect(page.getByRole("button", { name: /归档 30 天前空闲会话/ })).toBeVisible();
    await page.getByRole("button", { name: /归档 7 天前空闲会话/ }).click();
    await expect(page.getByText(/已归档 \d+ 个|暂无超过 \d+ 天的空闲会话可归档/)).toBeVisible();
    await page.getByRole("button", { name: "关闭批量清理" }).click();

    // NewSessionModal open & close
    await page.getByRole("button", { name: "新建对话" }).first().click();
    const newSessionDialog = page.getByRole("dialog", { name: "新建对话" });
    await expect(newSessionDialog).toBeVisible();
    await newSessionDialog.getByRole("button", { name: "关闭弹窗" }).click();
    await expect(newSessionDialog).toBeHidden();

    // Intercept assistant messages for XSS sanitization check via DOMPurify in StreamMarkdown
    await page.route("**/api/v1/assistant/sessions/*/messages*", async (route) => {
      if (route.request().method() === "GET") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            messages: [
              {
                id: "xss-probe-1",
                session_id: "probe",
                role: "assistant",
                content:
                  'XSS Check: <img src="/favicon.ico" alt="ok"> <script>window.__xss=1</script> <iframe src="javascript:window.__xss=2"></iframe> [link](javascript:window.__xss=3) **Safe Bold**',
                created_at: new Date().toISOString(),
              },
            ],
          }),
        });
        return;
      }
      await route.continue();
    });

    // Switch to Hub Assistant view & create a session
    await page.getByRole("tab", { name: "主助手" }).click();
    await page.getByRole("button", { name: "新建主助手对话" }).click();

    await expect(page.getByText("Safe Bold")).toBeVisible();
    await expect(page.locator(".prose script, .prose iframe")).toHaveCount(0);
    await expect(page.locator('.prose a[href^="javascript:"]')).toHaveCount(0);
    const xssValue = await page.evaluate(() => (window as unknown as { __xss?: unknown }).__xss);
    expect(xssValue).toBeUndefined();

    assertNoErrors();
  });

  test("3. Workflows Page & Mobile Responsive Drawer", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);

    await page.goto("/workflows");
    await expect(page.getByRole("heading", { name: "协作流与任务编排" })).toBeVisible();

    // Open & close Create Workflow modal
    await page.getByRole("button", { name: "新建", exact: true }).click();
    await expect(page.getByRole("heading", { name: /新建协作流/ })).toBeVisible();
    await page.getByRole("button", { name: "关闭弹窗" }).click();
    await expect(page.getByRole("heading", { name: /新建协作流/ })).toBeHidden();

    // Mobile responsive drawer check
    await page.setViewportSize({ width: 390, height: 844 });
    const mobileListBtn = page.getByRole("button", { name: /任务列表/ });
    await expect(mobileListBtn).toBeVisible();
    await mobileListBtn.click();

    const closeDrawerBtn = page.getByRole("button", { name: "关闭任务列表" });
    await expect(closeDrawerBtn).toBeVisible();
    await closeDrawerBtn.click();
    await expect(closeDrawerBtn).toBeHidden();

    // Restore desktop viewport
    await page.setViewportSize({ width: 1280, height: 800 });
    assertNoErrors();
  });

  test("4. Fleet Page", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);

    await page.goto("/fleet");
    await expect(page.getByRole("heading", { name: "节点与服务" })).toBeVisible();
    await expect(page.getByRole("tab", { name: /计算节点/ })).toBeVisible();
    await expect(page.getByRole("tab", { name: /服务健康与告警/ })).toBeVisible();

    // Switch to Services tab & open/close Create Service modal
    await page.getByRole("tab", { name: /服务健康与告警/ }).click();
    await page.getByRole("button", { name: "添加监控服务" }).first().click();

    const svcDialog = page.getByRole("dialog", { name: "添加监控服务" });
    await expect(svcDialog).toBeVisible();
    await svcDialog.getByRole("button", { name: "取消" }).click();
    await expect(svcDialog).toBeHidden();

    // Switch back to Nodes tab
    await page.getByRole("tab", { name: /计算节点/ }).click();
    await expect(page.getByText("暂无接入节点")).toBeVisible();

    assertNoErrors();
  });

  test("5. Settings Page (AGY Matrix, Notifications, API Keys, Provider Accounts)", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);

    await page.goto("/settings");
    await expect(page.getByRole("heading", { name: "控制平面设置" })).toBeVisible();

    // 1) AGY Control Matrix tab
    await page.getByRole("tab", { name: /AGY 1–10 账号位/ }).click();
    await expect(page.getByText("AGY 原生账号槽位登录指引")).toBeVisible();
    await expect(page.getByText(/暂无接入计算节点/)).toBeVisible();

    // 2) Notifications tab: enable notify_on_approval & notify_on_workflow, save, reload & verify persisted
    await page.getByRole("tab", { name: /告警通知/ }).click();
    const approvalCheckbox = page.getByLabel(/工具审批提醒/);
    const workflowCheckbox = page.getByLabel(/工作流终态通知/);
    await expect(approvalCheckbox).toBeVisible();
    await expect(workflowCheckbox).toBeVisible();

    await approvalCheckbox.check();
    await workflowCheckbox.check();
    await page.getByRole("button", { name: "保存通知配置" }).click();
    await expect(page.getByText("告警通知配置已加密保存")).toBeVisible();

    await page.reload();
    await expect(page.getByLabel(/工具审批提醒/)).toBeChecked();
    await expect(page.getByLabel(/工作流终态通知/)).toBeChecked();

    // 3) MCP & API Keys tab: create & revoke an API key
    await page.getByRole("tab", { name: /MCP 与 GitHub/ }).click();
    await page.locator("[data-api-key-create]").click();
    await page.getByPlaceholder("例如：claude-desktop-mcp").fill("e2e-mcp-key");
    await page.getByRole("button", { name: "生成密钥" }).click();

    await expect(page.getByText(/API Key 已创建/)).toBeVisible();
    await expect(page.locator("code", { hasText: /^af_/ })).toBeVisible();

    const keyRow = page.locator("[data-api-key-row]").filter({ hasText: "e2e-mcp-key" });
    await expect(keyRow).toBeVisible();
    await keyRow.locator("[data-api-key-revoke]").click();
    await expect(keyRow.locator("[data-api-key-status]")).toHaveText("Revoked");

    // 4) Models & Provider Accounts tab: create & delete a Provider Account
    await page.getByRole("tab", { name: /模型源/ }).click();
    await expect(page.getByText("供应商凭据库 (Provider Accounts)")).toBeVisible();

    await page.getByPlaceholder("例如：Primary Claude").fill("E2E Claude Account");
    await page.getByPlaceholder('sk-... 或 {"api_key":"sk-..."}').fill("sk-ant-e2e-test-key");
    await page.getByRole("button", { name: "保存供应商凭据" }).click();

    const accountCard = page
      .locator("div")
      .filter({ hasText: "E2E Claude Account" })
      .filter({ has: page.getByRole("button", { name: "删除" }) })
      .last();
    await expect(accountCard).toBeVisible();
    await accountCard.getByRole("button", { name: "删除" }).click();
    await expect(page.getByText("E2E Claude Account")).toBeHidden();

    assertNoErrors();
  });

  test("6. Muse Page", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);

    await page.goto("/muse");
    await expect(page.getByRole("heading", { name: /Muse/ })).toBeVisible();

    assertNoErrors();
  });

  test("7. Restored shell, settings overlay & preserved workspace", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    let streamConnections = 0;
    page.on("request", (req) => {
      if (new URL(req.url()).pathname === "/api/v1/stream") streamConnections++;
    });
    await page.goto("/workspace");
    await page.getByRole("tab", { name: "主助手", exact: true }).click();
    await page.getByRole("button", { name: "设置", exact: true }).click();
    const settings = page.getByRole("dialog", { name: "设置", exact: true });
    await expect(settings).toBeVisible();
    await settings.getByRole("tab", { name: /告警通知/ }).click();
    await expect(page).toHaveURL(/settings\?tab=notifications/);
    await settings.getByRole("button", { name: "关闭设置" }).click();
    await expect(settings).toBeHidden();
    await expect(page).toHaveURL(/workspace/);
    await expect(page.getByRole("tab", { name: "主助手", exact: true })).toHaveAttribute("aria-selected", "true");
    // Opening and changing tabs must not remount the shared event stream.
    expect(streamConnections).toBe(1);
    assertNoErrors();
  });

  test("8. Settings backdrop, escape, history & direct link", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await page.goto("/fleet?tab=services");
    await page.getByRole("button", { name: "设置", exact: true }).click();
    const settings = page.getByRole("dialog", { name: "设置", exact: true });
    await expect(settings).toBeVisible();
    await settings.getByRole("tab", { name: /AGY 1–10/ }).click();
    // Dragging from the content to the backdrop must not close the modal.
    const heading = settings.getByRole("heading", { name: "控制平面设置" });
    const rect = await heading.boundingBox();
    if (!rect) throw new Error("Settings heading has no bounds");
    await page.mouse.move(rect.x + 10, rect.y + 10);
    await page.mouse.down();
    await page.mouse.move(4, 4);
    await page.mouse.up();
    await expect(settings).toBeVisible();
    await page.mouse.click(4, 4);
    await expect(settings).toBeHidden();
    await expect(page).toHaveURL(/fleet\?tab=services/);
    await page.goForward();
    await expect(settings).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(settings).toBeHidden();
    await expect(page).toHaveURL(/fleet\?tab=services/);
    await page.goto("/settings?tab=notifications");
    await expect(settings).toBeVisible();
    await expect(settings.getByLabel(/工具审批提醒/)).toBeVisible();
    await settings.getByRole("button", { name: "关闭设置" }).click();
    await expect(page).toHaveURL(/workspace/);
    assertNoErrors();
  });

  test("9. Theme menu, navigation & mobile shell", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await page.goto("/workspace");
    const themeButton = page.getByRole("button", { name: /^外观主题：/ });
    await themeButton.click();
    await page.getByRole("menuitemradio", { name: "深色", exact: true }).click();
    await expect(page.locator("html")).toHaveClass(/dark/);
    await expect.poll(() => page.locator("html").evaluate((el) => getComputedStyle(el).getPropertyValue("--fleet-canvas").trim())).toBe("#171a16");
    await themeButton.click();
    await page.getByRole("menuitemradio", { name: /自动/ }).click();
    await page.emulateMedia({ colorScheme: "light" });
    await expect(page.locator("html")).not.toHaveClass(/dark/);
    await expect.poll(() => page.locator("html").evaluate((el) => getComputedStyle(el).getPropertyValue("--fleet-canvas").trim())).toBe("#f5f5ef");
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(page.locator("html")).toHaveClass(/dark/);
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "auto");
    const collapse = page.getByRole("button", { name: "收起侧边栏" });
    await expect(collapse).toBeVisible();
    const initial = await collapse.boundingBox();
    expect(initial).not.toBeNull();
    await collapse.click();
    const expand = page.getByRole("button", { name: "展开侧边栏" });
    await expect.poll(async () => (await page.locator("aside").first().boundingBox())?.width).toBe(64);
    await expect.poll(async () => {
      const final = await expand.boundingBox();
      return Math.abs((final?.x ?? 0) - (initial?.x ?? 0));
    }).toBeLessThan(1);
    await expand.click();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(themeButton).toBeVisible();
    await page.getByRole("button", { name: "打开菜单", exact: true }).click();
    await expect(page.getByRole("link", { name: "工作台" })).toBeVisible();
    await page.getByRole("button", { name: "设置", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "设置", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "关闭设置" }).click();
    await expect(page.getByRole("button", { name: "打开菜单", exact: true })).toBeVisible();
    assertNoErrors();
  });

  test("10. Hub assistant shows the sent prompt before the request completes", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await page.goto("/workspace");
    await page.getByRole("tab", { name: "主助手", exact: true }).click();
    await page.getByRole("button", { name: "新建主助手对话" }).click();

    let releaseSend: (() => void) | undefined;
    let completedSends = 0;
    let postCount = 0;
    const prompt = "检查一下在线节点的状态";
    let sendGate = new Promise<void>((resolve) => { releaseSend = resolve; });
    await page.route("**/api/v1/assistant/sessions/*/messages*", async (route) => {
      if (route.request().method() === "GET" && completedSends > 0) {
        const messages = Array.from({ length: completedSends }, (_, index) => [
          { id: `e2e-user-message-${index + 1}`, session_id: "e2e-assistant", role: "user", content: prompt, created_at: new Date().toISOString() },
          { id: `e2e-assistant-response-${index + 1}`, session_id: "e2e-assistant", role: "assistant", content: "收到", created_at: new Date().toISOString() },
        ]).flat();
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ messages }),
        });
      }
      if (route.request().method() !== "POST") return route.continue();
      postCount++;
      await sendGate;
      completedSends = postCount;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          user_message: {
            id: `e2e-user-message-${postCount}`,
            session_id: "e2e-assistant",
            role: "user",
            content: prompt,
            created_at: new Date().toISOString(),
          },
          assistant_message: {
            id: `e2e-assistant-response-${postCount}`,
            session_id: "e2e-assistant",
            role: "assistant",
            content: "收到",
            created_at: new Date().toISOString(),
          },
          usage: { tokens_in: 1, tokens_out: 1, tool_calls: 0 },
        }),
      });
    });

    const composer = page.getByPlaceholder("向 Hub 主助手提问，或下达跨节点调度指令...");
    await composer.fill(prompt);
    await page.getByTitle("Send message").click();
    await expect(page.locator("p").filter({ hasText: prompt })).toBeVisible();
    await expect(page.getByText("已发送 · 助手处理中")).toBeVisible();
    releaseSend?.();
    await expect(page.getByText("已发送 · 助手处理中")).toBeHidden();

    // Reusing the same text must not let the older persisted message confirm this send.
    sendGate = new Promise<void>((resolve) => { releaseSend = resolve; });
    await composer.fill(prompt);
    await page.getByTitle("Send message").click();
    await expect(page.locator(".flex.justify-end").filter({ hasText: prompt })).toHaveCount(2);
    releaseSend?.();
    await expect(page.getByText("已发送 · 助手处理中")).toBeHidden();
    await expect(page.locator(".flex.justify-end").filter({ hasText: prompt })).toHaveCount(2);
    assertNoErrors();
  });

  test("11. Hub assistant keeps the returned reply when history sync fails", async ({ page }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));
    await page.goto("/workspace");
    await page.getByRole("tab", { name: "主助手", exact: true }).click();
    await page.getByRole("button", { name: "新建主助手对话" }).click();

    let sendCompleted = false;
    await page.route("**/api/v1/assistant/sessions/*/messages*", async (route) => {
      if (route.request().method() === "GET") {
        if (sendCompleted) {
          return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: "temporary history failure" }) });
        }
        return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ messages: [] }) });
      }

      sendCompleted = true;
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          user_message: {
            id: "e2e-fallback-user",
            session_id: "e2e-fallback-session",
            role: "user",
            content: "请总结刚才的检查",
            created_at: "2026-12-10T08:00:00.000Z",
          },
          assistant_message: {
            id: "e2e-fallback-assistant",
            session_id: "e2e-fallback-session",
            role: "assistant",
            content: "检查已完成，所有节点均在线。",
            created_at: "2026-12-10T08:00:01.000Z",
          },
          usage: { tokens_in: 4, tokens_out: 8, tool_calls: 0 },
        }),
      });
    });

    const composer = page.getByPlaceholder("向 Hub 主助手提问，或下达跨节点调度指令...");
    await composer.fill("请总结刚才的检查");
    await page.getByTitle("Send message").click();
    await expect(page.getByText("检查已完成，所有节点均在线。", { exact: true })).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText("请总结刚才的检查", { exact: true })).toBeVisible({ timeout: 15_000 });
    expect(pageErrors, `Unexpected pageerror(s): ${pageErrors.map((error) => error.message).join("; ")}`).toEqual([]);
  });

  test("12. Creating a node session enters the returned session with AGY binding", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const createPayloads: Record<string, unknown>[] = [];
    await page.route("**/api/v1/nodes", (route) => route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ nodes: [{
        id: "e2e-node",
        name: "E2E Mac",
        status: "online",
        telemetry: {
          os: "darwin",
          engines: { agy: true },
          projects: ["agent-fleet"],
          agy_slots: [{ slot: 2, logged_in: true, account_hint: "work@example.test", rotation_group: "default", last_checked_at: new Date().toISOString() }],
        },
      }] }),
    }));
    await page.route("**/api/v1/sessions", async (route) => {
      if (route.request().method() === "GET") {
        return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [], archived_count: 1 }) });
      }
      createPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          session: {
            id: "e2e-created-session",
            node_id: "e2e-node",
            source: "native_agent",
            engine: "agy",
            project: "agent-fleet",
            account_slot: 2,
            title: "AGY E2E session",
            status: "idle",
            capabilities: { send: true, queue: true, steer: true, stop: true, approve: true, diff_review: true, read_only: false },
            updated_at: new Date().toISOString(),
          },
          command_id: "e2e-command",
        }),
      });
    });
    await page.route("**/api/v1/sessions/e2e-created-session/events**", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ events: [], has_more: false }) }));
    await page.route("**/api/v1/sessions/e2e-created-session/approvals", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ approvals: [] }) }));
    await page.route("**/api/v1/sessions/e2e-created-session/queue", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) }));

    await page.goto("/workspace");
    await page.getByRole("button", { name: "新建对话" }).first().click();
    const dialog = page.getByRole("dialog", { name: "新建对话" });
    await dialog.getByRole("button", { name: "AGY" }).click();
    await expect(dialog.getByText("Native AGY 账号调度")).toBeVisible();
    await dialog.getByRole("button", { name: /#2/ }).click();
    await dialog.getByRole("button", { name: "启动对话" }).click();

    await expect(page).toHaveURL(/session=e2e-created-session/);
    await expect(page.getByRole("heading", { name: "AGY E2E session" })).toBeVisible();
    expect(createPayloads[0]).toMatchObject({
      node_id: "e2e-node",
      engine: "agy",
      project: "agent-fleet",
      account_slot: 2,
    });

    const archivedToggle = page.getByRole("button", { name: /已归档/ });
    await archivedToggle.click();
    await expect(archivedToggle).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("button", { name: /AGY E2E session/ })).toHaveCount(0);
    await archivedToggle.click();

    await page.getByRole("button", { name: "新建对话" }).first().click();
    const rotationDialog = page.getByRole("dialog", { name: "新建对话" });
    await rotationDialog.getByRole("button", { name: "AGY" }).click();
    await rotationDialog.getByRole("button", { name: /自动轮换分组/ }).click();
    await rotationDialog.locator("select").nth(2).selectOption("default");
    await rotationDialog.getByRole("button", { name: "启动对话" }).click();
    await expect(createPayloads).toHaveLength(2);
    expect(createPayloads[1]).toMatchObject({
      node_id: "e2e-node",
      engine: "agy",
      project: "agent-fleet",
      account_slot: 0,
      rotation_group: "default",
    });
    assertNoErrors();
  });

  test("13. Session history failure is visible and can be retried", async ({ page }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));
    let historyAvailable = false;
    const session = {
      id: "e2e-history-retry",
      node_id: "e2e-history-node",
      source: "web",
      engine: "codex",
      project: "agent-fleet",
      title: "History retry session",
      status: "idle",
      capabilities: { send: true, queue: true, steer: true, stop: true, approve: true, diff_review: true, read_only: false },
      updated_at: new Date().toISOString(),
    };

    await page.route("**/api/v1/sessions?*", (route) => route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ sessions: [session], archived_count: 0 }),
    }));
    await page.route("**/api/v1/sessions/e2e-history-retry/events**", (route) => {
      return historyAvailable
        ? route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              events: [{
                event_id: "history-recovered",
                session_id: "e2e-history-retry",
                seq: 1,
                kind: "user_message",
                payload: { text: "历史恢复成功" },
                emitted_at: new Date().toISOString(),
              }],
              has_more: false,
            }),
          })
        : route.fulfill({
            status: 503,
            contentType: "application/json",
            body: JSON.stringify({ error: "temporary history outage" }),
          });
    });
    await page.route("**/api/v1/sessions/e2e-history-retry/approvals", (route) => route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ approvals: [] }),
    }));

    await page.goto("/workspace?session=e2e-history-retry");
    const historyError = page.getByRole("alert");
    await expect(historyError).toContainText("对话历史加载失败", { timeout: 15_000 });
    await expect(page.getByText("对话已就绪")).toHaveCount(0);

    historyAvailable = true;
    await historyError.getByRole("button", { name: "重新加载" }).click();
    await expect(page.getByText("历史恢复成功")).toBeVisible();
    await expect(historyError).toHaveCount(0);
    expect(pageErrors, `Unexpected pageerror(s): ${pageErrors.map((error) => error.message).join("; ")}`).toEqual([]);
  });

  test("14. Fleet T3 Capability Matrix toggle renders truthfully without errors", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const failedSameOrigin: string[] = [];
    page.on("response", (res) => {
      const u = new URL(res.url());
      if (u.origin === new URL(page.url()).origin && res.status() >= 400) {
        failedSameOrigin.push(`${res.status()} ${u.pathname}`);
      }
    });

    await page.route("**/api/v1/nodes", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          nodes: [
            {
              id: "cap-node-1",
              name: "Cap Node Alpha",
              status: "online",
              last_seen_at: new Date().toISOString(),
              telemetry: {
                os: "linux",
                arch: "amd64",
                hostname: "alpha-01",
                cpu_cores: 8,
                mem_total_bytes: 16e9,
                mem_used_bytes: 4e9,
                disk_total_bytes: 100e9,
                disk_used_bytes: 20e9,
                engines: { agy: true },
                projects: ["agent-fleet"],
                agent_version: "v6.5.0",
                engine_capabilities: {
                  agy: {
                    engine: "agy",
                    installed: true,
                    version: "agy 1.5.27",
                    protocol: "stream_json",
                    checked_at: new Date().toISOString(),
                    capabilities: {
                      generic_question: { status: "supported", source: "probe", reason: "supports question frame" },
                      active_steer: { status: "partial", source: "probe", reason: "queue fallback on oneshot" },
                      file_broker: { status: "unsupported", source: "probe", reason: "disabled in v6.5" },
                    },
                  },
                },
              },
            },
            {
              id: "cap-node-2",
              name: "Cap Node Legacy",
              status: "online",
              last_seen_at: new Date().toISOString(),
              telemetry: {
                os: "darwin",
                arch: "arm64",
                hostname: "legacy-mac",
                cpu_cores: 10,
                mem_total_bytes: 32e9,
                mem_used_bytes: 8e9,
                disk_total_bytes: 256e9,
                disk_used_bytes: 60e9,
                engines: { codex: true },
                projects: ["agent-fleet"],
                agent_version: "v6.4.0",
              },
            },
          ],
        }),
      })
    );

    await page.goto("/fleet");
    const matrixToggle = page.getByRole("button", { name: /T3 引擎能力账本/ });
    await expect(matrixToggle).toBeVisible();
    await expect(matrixToggle).toHaveAttribute("aria-expanded", "false");
    await matrixToggle.click();
    await expect(matrixToggle).toHaveAttribute("aria-expanded", "true");

    const matrixSection = page.getByRole("region", { name: "节点 T3 能力账本" });
    await expect(matrixSection.getByText("Cap Node Alpha")).toBeVisible();
    await expect(matrixSection.getByText("agy 1.5.27")).toBeVisible();
    await expect(matrixSection.getByText("stream_json")).toBeVisible();
    await expect(matrixSection.getByText("File Broker: 不支持")).toBeVisible();
    await expect(matrixSection.getByText("未上报能力账本 (unknown)")).toBeVisible();

    expect(failedSameOrigin).toEqual([]);
    assertNoErrors();
  });

  test("15. Workspace T3 question, timeline events, steer & turn diff metadata", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const answerPayloads: Record<string, unknown>[] = [];
    const steerPayloads: Record<string, unknown>[] = [];
    let sessionStatus: "waiting_input" | "running" = "waiting_input";
    let pendingQuestions = [
      {
        request_id: "q-t3-1",
        session_id: "e2e-t3-session",
        header: "选择部署环境",
        prompt: "请选择本次发布的目标环境",
        options: [
          { id: "staging", label: "Staging 预发布", description: "先在预发布集群验证" },
          { id: "prod", label: "Production 生产", description: "直接发布到生产环境" },
        ],
        multi_select: false,
        allow_freeform: true,
        created_at: new Date().toISOString(),
      },
    ];

    await page.route("**/api/v1/sessions?*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          sessions: [
            {
              id: "e2e-t3-session",
              node_id: "e2e-t3-node",
              source: "web",
              engine: "agy",
              project: "agent-fleet",
              account_slot: 2,
              title: "T3 Interactive Session",
              status: sessionStatus,
              capabilities: {
                send: true,
                queue: true,
                steer: true,
                stop: true,
                approve: true,
                diff_review: true,
                read_only: false,
                question: true,
                plan: true,
                background_tasks: true,
              },
              updated_at: new Date().toISOString(),
            },
          ],
          archived_count: 0,
        }),
      })
    );

    await page.route("**/api/v1/sessions/e2e-t3-session/events**", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          events: [
            {
              event_id: "ev-1",
              session_id: "e2e-t3-session",
              seq: 1,
              kind: "plan_update",
              payload: {
                title: "发布检查清单",
                items: [
                  { id: "p-1", label: "运行单测", status: "completed" },
                  { id: "p-2", label: "等待人工确认环境", status: "in_progress" },
                ],
              },
              emitted_at: new Date().toISOString(),
            },
            {
              event_id: "ev-2",
              session_id: "e2e-t3-session",
              seq: 2,
              kind: "subagent_event",
              payload: {
                name: "security-auditor",
                role: "reviewer",
                status: "completed",
                summary: "未发现高危漏洞",
              },
              emitted_at: new Date().toISOString(),
            },
            {
              event_id: "ev-3",
              session_id: "e2e-t3-session",
              seq: 3,
              kind: "user_steer",
              payload: { text: "优先检查 Windows 兼容性", mode: "live_stdin" },
              emitted_at: new Date().toISOString(),
            },
            {
              event_id: "ev-4",
              session_id: "e2e-t3-session",
              seq: 4,
              kind: "usage",
              payload: { tokens_in: 1200, tokens_out: 340, cost_usd: 0.0125 },
              emitted_at: new Date().toISOString(),
            },
          ],
          has_more: false,
        }),
      })
    );

    await page.route("**/api/v1/sessions/e2e-t3-session/questions", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ questions: pendingQuestions }),
      })
    );

    await page.route("**/api/v1/sessions/e2e-t3-session/answer", async (route) => {
      answerPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
      pendingQuestions = [];
      sessionStatus = "running";
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ok: true, command_id: "cmd-ans-1" }),
      });
    });

    await page.route("**/api/v1/sessions/e2e-t3-session/steer", async (route) => {
      steerPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ status: "queued_priority", command_id: "cmd-steer-1" }),
      });
    });

    await page.route("**/api/v1/sessions/e2e-t3-session/approvals", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ approvals: [] }) })
    );
    await page.route("**/api/v1/sessions/e2e-t3-session/queue", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) })
    );
    await page.route("**/api/v1/sessions/e2e-t3-session/comments", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ comments: [] }) })
    );
    await page.route("**/api/v1/sessions/e2e-t3-session/turns", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          turns: [
            {
              id: "turn-2",
              session_id: "e2e-t3-session",
              turn_index: 2,
              status: "succeeded",
              summary: "完成测试与加固",
              model: "claude-sonnet-4-5",
              account_slot: 2,
              capture_state: "partial",
              tokens_in: 800,
              tokens_out: 220,
              cost_usd: 0.015,
              plan_json: [{ id: "tp-1", label: "修复权限检查", status: "completed" }],
              test_summary_json: { command: "npm run build", passed: 12, failed: 0, skipped: 1, status: "passed" },
              subagents_json: [{ id: "sa-1", name: "audit-bot", role: "security", status: "completed" }],
              created_at: new Date().toISOString(),
            },
            {
              id: "turn-1",
              session_id: "e2e-t3-session",
              turn_index: 1,
              status: "succeeded",
              summary: "初始分析",
              capture_state: "complete",
              tokens_in: 400,
              tokens_out: 100,
              cost_usd: 0.005,
              created_at: new Date().toISOString(),
            },
          ],
        }),
      })
    );

    await page.goto("/workspace?session=e2e-t3-session");
    await expect(page.getByText("等待回复").first()).toBeVisible();
    await expect(page.getByText("发布检查清单")).toBeVisible();
    await expect(page.getByText("运行单测")).toBeVisible();
    await expect(page.getByText("security-auditor")).toBeVisible();
    await expect(page.getByText("优先检查 Windows 兼容性")).toBeVisible();
    await expect(page.getByText("In 1200")).toBeVisible();

    const clarifyCard = page.locator("[data-clarify-card]");
    await expect(clarifyCard).toBeVisible();
    await expect(clarifyCard.getByText("选择部署环境")).toBeVisible();
    await clarifyCard.getByRole("button", { name: /Staging 预发布/ }).click();
    await clarifyCard.getByRole("button", { name: "提交回复" }).click();

    await expect(clarifyCard).toBeHidden();
    expect(answerPayloads[0]).toMatchObject({
      request_id: "q-t3-1",
      selected_option_ids: ["staging"],
    });

    await expect(page.getByText("运行中", { exact: true }).first()).toBeVisible();
    const steerBtn = page.getByRole("button", { name: /Steer（插话引导）/ });
    await expect(steerBtn).toBeVisible();
    await page.getByPlaceholder(/Steer（插话引导）/).fill("请补充边界条件测试");
    await steerBtn.click();

    expect(steerPayloads[0]).toMatchObject({ text: "请补充边界条件测试", mode: "auto" });
    await expect(page.getByText("已插入优先队列 (queued_priority)")).toBeVisible();

    await page.getByRole("button", { name: "Diff & 评审" }).first().click();
    const drawer = page.getByRole("complementary", { name: "Diff 与代码评审" });
    await expect(drawer).toBeVisible();
    await expect(drawer.getByText("Turn #2 · 续聊轮次", { exact: true })).toBeVisible();
    await expect(drawer.getByText("采集: 部分采集")).toBeVisible();
    await expect(drawer.getByText("claude-sonnet-4-5")).toBeVisible();
    await expect(drawer.getByText("#2", { exact: true })).toBeVisible();
    await expect(drawer.getByText("本轮执行计划")).toBeVisible();
    await expect(drawer.getByText("通过 12")).toBeVisible();
    await expect(drawer.getByText(/audit-bot/)).toBeVisible();

    assertNoErrors();
  });

});
