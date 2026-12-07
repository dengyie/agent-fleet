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
});
