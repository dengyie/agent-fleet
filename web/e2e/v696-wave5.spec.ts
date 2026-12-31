import { expect, test, type Page } from "@playwright/test";

function attachErrorGuards(page: Page, allowedConsoleErrors: RegExp[] = []) {
  const pageErrors: Error[] = [];
  const consoleErrors: string[] = [];

  page.on("pageerror", (err) => {
    pageErrors.push(err);
  });
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      const text = msg.text();
      if (!allowedConsoleErrors.some((re) => re.test(text))) {
        consoleErrors.push(text);
      }
    }
  });

  return () => {
    expect(
      pageErrors,
      `Unexpected pageerror(s): ${pageErrors.map((e) => e.message).join("; ")}`
    ).toEqual([]);
    expect(
      consoleErrors,
      `Unexpected console.error(s): ${consoleErrors.join("; ")}`
    ).toEqual([]);
  };
}

const baseUser = {
  id: "u-admin",
  username: "admin",
  display_name: "Admin",
  role: "admin",
};

const baseNode = {
  id: "w5-node-1",
  name: "Wave5 Node Alpha",
  status: "online",
  last_seen_at: "2026-12-31T08:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w5",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.6",
    agy_slots: [
      {
        slot: 1,
        status: "logged_in",
        logged_in: true,
        auth_method: "oauth-personal",
        has_api_key: false,
      },
    ],
    agy_policy: {
      auto_quota_probe: false,
      quota_probe_interval_minutes: 30,
      quota_probe_jitter_seconds: 15,
      max_concurrent_active_slots: 2,
    },
  },
};

const worktreeIdleSession = {
  id: "w5-sess-wt-idle",
  node_id: "w5-node-1",
  source: "web",
  engine: "codex",
  project: "agent-fleet",
  file_search_available: true,
  use_worktree: true,
  title: "Wave 5 Worktree Idle",
  status: "idle",
  model: "gpt-4o",
  effort: "high",
  mode: "auto",
  capabilities: {
    send: true,
    queue: true,
    steer: true,
    stop: true,
    approve: true,
    diff_review: true,
    read_only: false,
  },
  updated_at: "2026-12-31T08:00:00Z",
};

const worktreeRunningSession = {
  ...worktreeIdleSession,
  id: "w5-sess-wt-running",
  title: "Wave 5 Worktree Running",
  status: "running",
};

const plainIdleSession = {
  ...worktreeIdleSession,
  id: "w5-sess-plain",
  title: "Wave 5 Plain Idle",
  use_worktree: false,
  status: "idle",
};

const allSessions = [worktreeIdleSession, worktreeRunningSession, plainIdleSession];

async function controlledStream(page: Page) {
  await page.addInitScript(() => {
    class ControlledEventSource extends EventTarget {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSED = 2;
      readyState = 1;
      constructor(public url: string) {
        super();
        (window as unknown as { stream: ControlledEventSource }).stream = this;
      }
      close() {
        this.readyState = 2;
      }
    }
    Object.defineProperty(window, "EventSource", {
      value: ControlledEventSource,
      configurable: true,
    });
  });
}

async function mockCommonAPI(
  page: Page,
  extraHandler?: (
    url: URL,
    method: string,
    bodyText: string | null
  ) => { status?: number; json: unknown } | null
) {
  await controlledStream(page);
  await page.route("**/api/v1/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const method = req.method();
    const bodyText = req.postData();

    if (extraHandler) {
      const handled = extraHandler(url, method, bodyText);
      if (handled) {
        await route.fulfill({
          status: handled.status ?? 200,
          contentType: "application/json",
          body: JSON.stringify(handled.json),
        });
        return;
      }
    }

    if (url.pathname === "/api/v1/auth/me") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          authenticated: true,
          needs_setup: false,
          user: baseUser,
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/system/info") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          version: "v6.9.6",
          commit: "wave5",
          build_date: "2026-12-31",
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/nodes") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ nodes: [baseNode] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ sessions: allSessions, has_more: false, next_cursor: "" }),
      });
      return;
    }
    const detailMatch = url.pathname.match(/^\/api\/v1\/sessions\/([^/]+)$/);
    if (detailMatch && method === "GET") {
      const found = allSessions.find((s) => s.id === detailMatch[1]);
      if (found) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ session: found }),
        });
        return;
      }
    }
    if (url.pathname.endsWith("/events")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ events: [], has_more: false, next_cursor: "" }),
      });
      return;
    }
    if (url.pathname.endsWith("/approvals") && url.pathname.startsWith("/api/v1/sessions/")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ approvals: [] }),
      });
      return;
    }
    if (url.pathname.endsWith("/questions")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ questions: [] }),
      });
      return;
    }
    if (url.pathname.endsWith("/queue")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/assistant/sessions") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ sessions: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/assistant/models") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ models: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/provider-accounts") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ accounts: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/memories") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ memories: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/schedules") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ schedules: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/mcp/connectors") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ connectors: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/settings/notifications") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          telegram_bot_token: "",
          telegram_chat_id: "",
          webhook_url: "",
          notify_on_incident: true,
          notify_on_resolve: true,
          notify_on_node_offline: true,
          notify_on_approval: true,
          notify_on_workflow: true,
        }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({}),
    });
  });
}

test.describe("v6.9.6 Wave 5 hardening", () => {
  test("1. Managed worktree cleanup happy path sends force=false and shows success banner", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const cleanupBodies: Array<Record<string, unknown>> = [];

    await mockCommonAPI(page, (url, method, bodyText) => {
      if (url.pathname === `/api/v1/sessions/${worktreeIdleSession.id}/worktree/cleanup` && method === "POST") {
        cleanupBodies.push(bodyText ? (JSON.parse(bodyText) as Record<string, unknown>) : {});
        return {
          json: {
            worktree_cleanup: {
              removed: true,
              branch_deleted: true,
            },
          },
        };
      }
      return null;
    });

    await page.goto(`/workspace?session=${worktreeIdleSession.id}`);
    const cleanupBtn = page.getByRole("button", { name: "清理托管 Worktree" });
    await expect(cleanupBtn).toBeVisible();
    await cleanupBtn.click();

    const dialog = page.getByRole("dialog", { name: "清理托管 Worktree" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "确认清理" }).click();

    await expect.poll(() => cleanupBodies.length).toBe(1);
    expect(cleanupBodies[0]).toEqual({ force: false });
    await expect(dialog).toHaveCount(0);
    await expect(page.getByRole("status").filter({ hasText: "已清理托管 Worktree 并删除临时分支" })).toBeVisible();

    assertNoErrors();
  });

  test("2. Dirty worktree transitions to two-step force confirmation dialog", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page, [
      /Failed to load resource:.*409 \(Conflict\)/,
    ]);
    const cleanupBodies: Array<Record<string, unknown>> = [];

    await mockCommonAPI(page, (url, method, bodyText) => {
      if (url.pathname === `/api/v1/sessions/${worktreeIdleSession.id}/worktree/cleanup` && method === "POST") {
        const parsed = bodyText ? (JSON.parse(bodyText) as Record<string, unknown>) : {};
        cleanupBodies.push(parsed);
        if (!parsed.force) {
          return {
            status: 409,
            json: {
              error: "worktree_dirty",
              message: "worktree has uncommitted changes (2 files)",
            },
          };
        }
        return {
          json: {
            worktree_cleanup: {
              removed: true,
              branch_deleted: true,
            },
          },
        };
      }
      return null;
    });

    await page.goto(`/workspace?session=${worktreeIdleSession.id}`);
    await page.getByRole("button", { name: "清理托管 Worktree" }).click();

    const firstDialog = page.getByRole("dialog", { name: "清理托管 Worktree" });
    await expect(firstDialog).toBeVisible();
    await firstDialog.getByRole("button", { name: "确认清理" }).click();

    const dirtyDialog = page.getByRole("dialog", {
      name: "检测到未提交修改 — 确认强制清理 Worktree？",
    });
    await expect(dirtyDialog).toBeVisible();
    await expect(dirtyDialog).toContainText("worktree has uncommitted changes (2 files)");
    await dirtyDialog.getByRole("button", { name: "强制清理（丢弃修改）" }).click();

    await expect.poll(() => cleanupBodies.length).toBe(2);
    expect(cleanupBodies[0]).toEqual({ force: false });
    expect(cleanupBodies[1]).toEqual({ force: true });
    await expect(dirtyDialog).toHaveCount(0);
    await expect(page.getByRole("status").filter({ hasText: "已清理托管 Worktree 并删除临时分支" })).toBeVisible();

    assertNoErrors();
  });

  test("3. Worktree cleanup button is hidden for running and non-worktree sessions", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await mockCommonAPI(page);

    await page.goto(`/workspace?session=${worktreeRunningSession.id}`);
    await expect(page.getByRole("heading", { name: worktreeRunningSession.title })).toBeVisible();
    await expect(page.getByRole("button", { name: "清理托管 Worktree" })).toHaveCount(0);

    await page.goto(`/workspace?session=${plainIdleSession.id}`);
    await expect(page.getByRole("heading", { name: plainIdleSession.title })).toBeVisible();
    await expect(page.getByRole("button", { name: "清理托管 Worktree" })).toHaveCount(0);

    assertNoErrors();
  });

  test("4. Decomposed AGY, Muse, and Workflows modals and panels interact cleanly", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    let screenshotFetches = 0;

    const wfJob = {
      id: "wf-w5-1",
      title: "Wave 5 DAG Job",
      kind: "custom_dag",
      status: "succeeded",
      execution_state: "succeeded",
      validation_state: "passed",
      acceptance_state: "accepted",
      created_at: "2026-12-31T08:00:00Z",
      updated_at: "2026-12-31T08:01:00Z",
    };
    const wfSteps = [
      {
        id: "st-w5-1",
        job_id: wfJob.id,
        step_index: 0,
        step_key: "audit",
        name: "Audit Step",
        status: "succeeded",
        node_id: baseNode.id,
        engine: "codex",
        prompt: "Audit decomposed components",
        output: { result: "clean" },
        started_at: "2026-12-31T08:00:00Z",
        finished_at: "2026-12-31T08:00:12Z",
      },
    ];

    await mockCommonAPI(page, (url) => {
      if (url.pathname === "/api/v1/muse/accounts") {
        return {
          json: {
            accounts: [
              {
                id: "muse-acc-w5",
                name: "Wave5 Muse",
                provider: "muse",
                status: "active",
                auto_approve: false,
                base_url: "https://muse.ai",
                updated_at: "2026-12-31T08:00:00Z",
              },
            ],
          },
        };
      }
      if (url.pathname === "/api/v1/muse/accounts/muse-acc-w5/sessions") {
        return {
          json: {
            sessions: [
              {
                session_id: "muse-sess-w5",
                title: "Muse W5 Idle Session",
                activity_state: "idle",
                browser: { active: false, status: "idle" },
              },
            ],
          },
        };
      }
      if (url.pathname === "/api/v1/muse/accounts/muse-acc-w5/sessions/muse-sess-w5/messages") {
        return { json: { messages: [], has_more: false } };
      }
      if (url.pathname === "/api/v1/muse/accounts/muse-acc-w5/approvals") {
        return { json: { approvals: [] } };
      }
      if (url.pathname.includes("/browser/screenshot")) {
        screenshotFetches += 1;
        return { status: 204, json: {} };
      }
      if (url.pathname === "/api/v1/workflows") {
        return { json: { jobs: [wfJob] } };
      }
      if (url.pathname === `/api/v1/workflows/${wfJob.id}`) {
        return { json: { job: wfJob, steps: wfSteps, artifacts: [] } };
      }
      if (url.pathname === `/api/v1/workflows/${wfJob.id}/logs`) {
        return { json: { logs: [] } };
      }
      if (url.pathname === "/api/v1/artifacts") {
        return { json: { artifacts: [] } };
      }
      return null;
    });

    // AGY SlotConfigModal opens and closes on Escape
    await page.goto("/settings?tab=agy");
    await page.getByRole("button", { name: "认证与代理" }).first().click();
    const agyModal = page.getByRole("dialog", { name: "AGY 槽位认证与代理配置" });
    await expect(agyModal).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(agyModal).toHaveCount(0);

    // MuseRightPanel skips inactive screenshot fetch and MuseAccountModal closes on Escape
    await page.goto("/muse");
    await expect(page.getByText("暂无可用浏览器截图")).toBeVisible();
    await page.waitForTimeout(200);
    expect(screenshotFetches).toBe(0);

    await page.getByRole("button", { name: "导入 Cookie" }).first().click();
    const museModal = page.getByRole("dialog", { name: "导入 Cookie / 添加账号" });
    await expect(museModal).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(museModal).toHaveCount(0);

    // WorkflowStepInspector opens when clicking a DAG step and closes via close button
    await page.goto("/workflows");
    await page.getByRole("button", { name: /audit · Audit Step/i }).click();
    const inspector = page.getByRole("region", { name: "步骤详情" });
    await expect(inspector).toBeVisible();
    await expect(inspector).toContainText("Audit decomposed components");
    await expect(inspector).toContainText("clean");
    await inspector.getByRole("button", { name: "关闭步骤详情" }).click();
    await expect(inspector).toHaveCount(0);

    assertNoErrors();
  });
});
