import { expect, test, type Page } from "@playwright/test";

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
  id: "w3-node-1",
  name: "Wave3 Node Alpha",
  status: "online",
  last_seen_at: "2026-12-30T08:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w3",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.4",
  },
};

const baseSession = {
  id: "w3-sess-1",
  node_id: "w3-node-1",
  source: "web",
  engine: "codex",
  project: "agent-fleet",
  file_search_available: true,
  title: "Wave 3 Primary Session",
  status: "idle",
  model: "",
  effort: "",
  mode: "",
  capabilities: {
    send: true,
    queue: true,
    steer: true,
    stop: true,
    approve: true,
    diff_review: true,
    read_only: false,
  },
  updated_at: "2026-12-30T08:00:00Z",
};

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
          version: "v6.9.4",
          commit: "wave3",
          build_date: "2026-12-30",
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
        body: JSON.stringify({ sessions: [baseSession] }),
      });
      return;
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ session: baseSession }),
      });
      return;
    }
    if (url.pathname.endsWith("/events")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ events: [] }),
      });
      return;
    }
    if (url.pathname.endsWith("/turns")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ turns: [] }),
      });
      return;
    }
    if (url.pathname.endsWith("/approvals")) {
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
    if (url.pathname.endsWith("/comments")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ comments: [] }),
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
    if (url.pathname === "/api/v1/settings/models") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ models: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/provider-accounts") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ accounts: [] }),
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

test("multi-hunk diff renders real @@ line numbers and pre-fills comment line 11", async ({ page }) => {
  const assertClean = attachErrorGuards(page);

  await mockCommonAPI(page, (url) => {
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/turns`) {
      return {
        json: {
          turns: [
            {
              id: "turn-w3-1",
              session_id: baseSession.id,
              turn_index: 1,
              prompt: "edit line 11",
              status: "completed",
              diff_patch:
                "diff --git a/src/sample.ts b/src/sample.ts\n--- a/src/sample.ts\n+++ b/src/sample.ts\n@@ -10,2 +10,2 @@\n const keep = 10;\n-const oldVal = 11;\n+const newVal = 11;\n",
              diff_stat: [{ path: "src/sample.ts", additions: 1, deletions: 1 }],
              created_at: "2026-12-30T08:00:00Z",
            },
          ],
        },
      };
    }
    return null;
  });

  await page.goto(`/workspace?session=${baseSession.id}`);
  await page.getByRole("button", { name: /Diff/i }).first().click();

  await expect(page.getByText("@@ -10,2 +10,2 @@")).toBeVisible();
  await expect(page.getByText("10 10")).toBeVisible();
  await expect(page.getByRole("button", { name: /11.*const newVal = 11;/ })).toBeVisible();

  await page.getByText("const newVal = 11;").click();
  await expect(page.getByLabel("批注文件路径")).toHaveValue("src/sample.ts");
  await expect(page.getByLabel("批注行号")).toHaveValue("11");
  assertClean();
});

test("split-pane pane 2 fetches missing session detail outside loaded page", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  const pane2Session = {
    ...baseSession,
    id: "w3-pane2-sess",
    title: "Remote Pane 2 Session",
  };
  let pane2DetailFetches = 0;

  await mockCommonAPI(page, (url) => {
    if (url.pathname === "/api/v1/sessions/search") {
      return {
        json: {
          events: [],
          sessions: [pane2Session],
        },
      };
    }
    if (url.pathname === `/api/v1/sessions/${pane2Session.id}`) {
      pane2DetailFetches += 1;
      return {
        json: { session: pane2Session },
      };
    }
    return null;
  });

  await page.goto(`/workspace?session=${baseSession.id}`);
  await page.getByRole("button", { name: "双栏分屏" }).click();
  await page.getByText("窗格 2", { exact: true }).click();

  const searchInput = page.getByPlaceholder("FTS5 全文检索会话...");
  await searchInput.fill("remote");
  await searchInput.press("Enter");
  await page.getByRole("button", { name: /Remote Pane 2 Session/i }).click();

  await expect.poll(() => pane2DetailFetches).toBeGreaterThanOrEqual(1);
  await expect(
    page.getByRole("heading", { name: "Remote Pane 2 Session" })
  ).toBeVisible();
  assertClean();
});

test("session runtime panel explicitly clears saved model override", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  let sessionState = {
    ...baseSession,
    model: "gpt-4o",
    effort: "high",
    mode: "auto",
  };
  let patchedBody: Record<string, unknown> | null = null;

  await mockCommonAPI(page, (url, method, bodyText) => {
    if (url.pathname === "/api/v1/sessions" && method === "GET") {
      return { json: { sessions: [sessionState] } };
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}` && method === "GET") {
      return { json: { session: sessionState } };
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/runtime` && method === "PATCH") {
      patchedBody = bodyText ? JSON.parse(bodyText) : null;
      sessionState = {
        ...sessionState,
        model: typeof patchedBody?.model === "string" ? patchedBody.model : sessionState.model,
        effort: typeof patchedBody?.effort === "string" ? patchedBody.effort : sessionState.effort,
        mode: typeof patchedBody?.mode === "string" ? patchedBody.mode : sessionState.mode,
      };
      return { json: { session: sessionState } };
    }
    return null;
  });

  await page.goto(`/workspace?session=${baseSession.id}`);
  await page.getByRole("button", { name: "运行参数" }).click();

  const modelInput = page.getByPlaceholder("默认模型");
  await expect(modelInput).toHaveValue("gpt-4o");
  await modelInput.fill("");

  const saveBtn = page.getByRole("button", { name: "保存参数" });
  await expect(saveBtn).toBeEnabled();
  await saveBtn.click();

  await expect.poll(() => patchedBody).not.toBeNull();
  expect(patchedBody).toEqual({ model: "" });
  assertClean();
});

test("muse page skips inactive browser screenshot fetch and Escape closes cookie modal", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  let screenshotFetches = 0;

  await mockCommonAPI(page, (url) => {
    if (url.pathname === "/api/v1/muse/accounts") {
      return {
        json: {
          accounts: [
            {
              id: "muse-acc-w3",
              name: "Wave3 Muse",
              provider: "muse",
              status: "active",
              auto_approve: false,
              base_url: "https://muse.ai",
              updated_at: "2026-12-30T08:00:00Z",
            },
          ],
        },
      };
    }
    if (url.pathname === "/api/v1/muse/accounts/muse-acc-w3/sessions") {
      return {
        json: {
          sessions: [
            {
              session_id: "muse-sess-w3",
              title: "Muse Idle Browser Session",
              activity_state: "idle",
              browser: {
                active: false,
                status: "idle",
              },
            },
          ],
        },
      };
    }
    if (url.pathname === "/api/v1/muse/accounts/muse-acc-w3/sessions/muse-sess-w3/messages") {
      return { json: { messages: [], has_more: false } };
    }
    if (url.pathname === "/api/v1/muse/accounts/muse-acc-w3/approvals") {
      return { json: { approvals: [] } };
    }
    if (url.pathname.includes("/browser/screenshot")) {
      screenshotFetches += 1;
      return { status: 204, json: {} };
    }
    return null;
  });

  await page.goto("/muse");
  await expect(page.getByText("Muse Idle Browser Session").first()).toBeVisible();
  await page.waitForTimeout(300);
  expect(screenshotFetches).toBe(0);

  await page.getByRole("button", { name: "导入 Cookie" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  assertClean();
});

test("decomposed settings tabs lazy-load endpoints and render cleanly", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  let notifHits = 0;
  let usageHits = 0;
  let systemHits = 0;

  await mockCommonAPI(page, (url) => {
    if (url.pathname === "/api/v1/settings/notifications") {
      notifHits += 1;
      return {
        json: {
          telegram_bot_token: "",
          telegram_chat_id: "",
          webhook_url: "",
          notify_on_incident: true,
          notify_on_resolve: true,
          notify_on_node_offline: true,
          notify_on_approval: false,
          notify_on_workflow: false,
        },
      };
    }
    if (url.pathname === "/api/v1/usage/summary") {
      usageHits += 1;
      return {
        json: {
          summary: {
            total_requests: 12,
            total_tokens_in: 1200,
            total_tokens_out: 340,
            total_cost_usd: 0.42,
            by_model: [
              {
                key: "gpt-4o",
                requests: 12,
                tokens_in: 1200,
                tokens_out: 340,
                cost_usd: 0.42,
              },
            ],
            by_provider: [],
            by_node: [],
            by_date: [],
          },
          node_engine_quotas: [],
        },
      };
    }
    if (url.pathname === "/api/v1/system/info") {
      systemHits += 1;
      return {
        json: {
          version: "v6.9.4",
          commit: "wave3",
          build_date: "2026-12-30",
          cache_stats: {
            session_count: 5,
            event_count: 100,
            db_bytes: 4096,
          },
          cache_policy: {
            retention_days: 30,
            max_events_per_session: 5000,
            max_bytes: 536870912,
          },
        },
      };
    }
    return null;
  });

  await page.goto("/settings");
  await expect(page.getByText("控制平面设置")).toBeVisible();
  expect(notifHits).toBe(0);
  expect(usageHits).toBe(0);
  expect(systemHits).toBe(0);

  await page.getByRole("tab", { name: /告警通知/i }).click();
  await expect.poll(() => notifHits).toBe(1);
  await expect(page.getByText("告警通知渠道 (Telegram & Webhook)")).toBeVisible();

  await page.getByRole("tab", { name: /用量统计/i }).click();
  await expect.poll(() => usageHits).toBe(1);
  await expect(page.getByText("Token 与费用统计报表")).toBeVisible();

  await page.getByRole("tab", { name: /系统与缓存/i }).click();
  await expect.poll(() => systemHits).toBe(1);
  await expect(page.getByText("账户信息").first()).toBeVisible();
  assertClean();
});
