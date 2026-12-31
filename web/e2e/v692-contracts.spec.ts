import { expect, test, type Page } from "@playwright/test";

function attachErrorGuards(page: Page) {
  const pageErrors: Error[] = [];
  const consoleErrors: string[] = [];
  const failedResponses: string[] = [];

  page.on("pageerror", (err) => pageErrors.push(err));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("response", (res) => {
    const url = res.url();
    if (url.includes("/api/") && res.status() >= 400) {
      failedResponses.push(`${res.status()} ${new URL(url).pathname}`);
    }
  });

  return () => {
    expect(pageErrors, `pageerror: ${pageErrors.map((e) => e.message).join("; ")}`).toEqual([]);
    expect(consoleErrors, `console.error: ${consoleErrors.join("; ")}`).toEqual([]);
    expect(failedResponses, `failed API: ${failedResponses.join("; ")}`).toEqual([]);
  };
}

async function controlledStream(page: Page) {
  await page.addInitScript(() => {
    class ControlledEventSource extends EventTarget {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSED = 2;
      readyState = 1;
      constructor(public url: string) {
        super();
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

const adminUser = {
  id: "u-admin",
  username: "admin",
  display_name: "Admin",
  role: "admin",
};

const baseNode = {
  id: "node-v692",
  name: "Node V692",
  status: "online",
  last_seen_at: new Date().toISOString(),
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "v692-box",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.2",
    agy_slots: [
      {
        slot: 1,
        logged_in: true,
        rotation_group: "pro",
        quota: {
          gemini_5h: { remaining_pct: 92 },
          claude_5h: { remaining_pct: 85 },
        },
      },
    ],
    engine_capabilities: {
      codex: {
        engine: "codex",
        installed: true,
        available: true,
        protocol: "jsonl",
        capabilities: {
          file_broker: { status: "supported", source: "live_probe" },
          terminal_broker: { status: "supported", source: "live_probe" },
        },
      },
    },
  },
};

test.describe("v6.9.2 contract & monitoring convergence regressions", () => {
  test("1. NodeCapabilityMatrix renders file_broker and terminal_broker as supported", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    await page.route("**/api/v1/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/v1/auth/me") return route.fulfill({ json: { authenticated: true, user: adminUser } });
      if (path === "/api/v1/sessions") return route.fulfill({ json: { sessions: [], has_more: false, next_cursor: "" } });
      if (path === "/api/v1/assistant/sessions") return route.fulfill({ json: { sessions: [] } });
      if (path === "/api/v1/nodes") return route.fulfill({ json: { nodes: [baseNode] } });
      return route.fulfill({ json: {} });
    });

    await page.goto("/fleet");
    await expect(page.getByRole("heading", { name: "计算节点" })).toBeVisible();
    await expect(page.getByText("MangoHub").first()).toBeVisible();
    await expect(page.locator('a[href="https://vps.mangoqwq.com"]')).toBeVisible();

    await page.getByRole("button", { name: /T3 引擎能力账本/ }).click();
    const matrix = page.getByRole("region", { name: "节点 T3 能力账本" });
    await expect(matrix.getByText("File Broker")).toBeVisible();
    await expect(matrix.getByText("Term Broker")).toBeVisible();

    const fileBrokerRow = matrix.locator("tr", { hasText: "File Broker" });
    const termBrokerRow = matrix.locator("tr", { hasText: "Term Broker" });
    await expect(fileBrokerRow).toContainText("支持");
    await expect(termBrokerRow).toContainText("支持");

    assertNoErrors();
  });

  test("2. AGY rotation-group create and message send omit account_slot", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    let createPayload: Record<string, unknown> | null = null;
    let sendPayload: Record<string, unknown> | null = null;

    const agySession = {
      id: "sess-agy-group",
      node_id: baseNode.id,
      source: "native_agent",
      engine: "agy",
      project: "agent-fleet",
      title: "AGY Group Session",
      status: "idle",
      account_slot: 0,
      account_slot_explicit: false,
      rotation_group: "pro",
      capabilities: {
        send: true,
        queue: true,
        steer: true,
        stop: true,
        approve: true,
        diff_review: true,
        read_only: false,
      },
      updated_at: new Date().toISOString(),
    };

    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (path === "/api/v1/auth/me") return route.fulfill({ json: { authenticated: true, user: adminUser } });
      if (path === "/api/v1/nodes") return route.fulfill({ json: { nodes: [baseNode] } });
      if (path === "/api/v1/assistant/sessions") return route.fulfill({ json: { sessions: [] } });
      if (path === "/api/v1/sessions" && req.method() === "GET") {
        return route.fulfill({ json: { sessions: [agySession], has_more: false, next_cursor: "" } });
      }
      if (path === "/api/v1/sessions" && req.method() === "POST") {
        createPayload = req.postDataJSON() as Record<string, unknown>;
        return route.fulfill({ json: { session: agySession } });
      }
      if (path === `/api/v1/sessions/${agySession.id}` && req.method() === "GET") {
        return route.fulfill({ json: { session: agySession } });
      }
      if (path === `/api/v1/sessions/${agySession.id}/events`) {
        return route.fulfill({ json: { events: [], has_more: false } });
      }
      if (path === `/api/v1/sessions/${agySession.id}/messages` && req.method() === "POST") {
        sendPayload = req.postDataJSON() as Record<string, unknown>;
        return route.fulfill({ json: { ok: true, status: "dispatched", command_id: "cmd-1" } });
      }
      return route.fulfill({ json: { items: [], files: [], approvals: [], questions: [] } });
    });

    await page.goto("/workspace");
    await page.getByRole("button", { name: "新建对话" }).first().click();
    const dialog = page.getByRole("dialog", { name: "新建对话" });
    await dialog.getByRole("button", { name: /AGY/i }).click();
    await dialog.getByRole("button", { name: /自动轮换分组/ }).click();
    await dialog.getByRole("button", { name: "启动对话" }).click();

    await expect.poll(() => createPayload).not.toBeNull();
    expect(createPayload).toMatchObject({ engine: "agy", rotation_group: "pro" });
    expect("account_slot" in (createPayload ?? {})).toBe(false);

    await expect(dialog).toBeHidden();
    await expect(page.getByRole("heading", { name: "AGY Group Session" })).toBeVisible();

    const composer = page.locator("textarea").last();
    await composer.fill("Hello rotation group");
    await composer.press("Enter");

    await expect.poll(() => sendPayload).not.toBeNull();
    expect("account_slot" in (sendPayload ?? {})).toBe(false);

    assertNoErrors();
  });

  test("3. SettingsPage preserves blank provider secret, PUTs memory edit, shows MangoHub notice & future schedule time", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    let paPostPayload: Record<string, unknown> | null = null;
    let memoryPutPayload: Record<string, unknown> | null = null;
    let memoryPutPath = "";
    const futureNextRun = new Date(Date.now() + 2 * 60 * 60 * 1000).toISOString();

    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (path === "/api/v1/auth/me") return route.fulfill({ json: { authenticated: true, user: adminUser } });
      if (path === "/api/v1/sessions") return route.fulfill({ json: { sessions: [], has_more: false, next_cursor: "" } });
      if (path === "/api/v1/assistant/sessions") return route.fulfill({ json: { sessions: [] } });
      if (path === "/api/v1/nodes") return route.fulfill({ json: { nodes: [baseNode] } });
      if (path === "/api/v1/assistant/models") return route.fulfill({ json: { models: [] } });
      if (path === "/api/v1/provider-accounts" && req.method() === "GET") {
        return route.fulfill({
          json: {
            accounts: [
              {
                id: "pa-1",
                provider: "anthropic",
                slot: 0,
                label: "Primary Claude",
                status: "active",
                metadata: {},
                updated_at: new Date().toISOString(),
              },
            ],
          },
        });
      }
      if (path === "/api/v1/provider-accounts" && req.method() === "POST") {
        paPostPayload = req.postDataJSON() as Record<string, unknown>;
        return route.fulfill({
          json: {
            account: {
              id: "pa-1",
              provider: "anthropic",
              slot: 0,
              label: String(paPostPayload.label ?? "Primary Claude"),
              status: "active",
              metadata: {},
              updated_at: new Date().toISOString(),
            },
          },
        });
      }
      if (path === "/api/v1/memories" && req.method() === "GET") {
        return route.fulfill({
          json: {
            memories: [
              {
                id: "mem-1",
                scope: "global",
                scope_id: "",
                key: "release_policy",
                content: "Stay on v6.9.1",
                tags: ["ops"],
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString(),
              },
            ],
          },
        });
      }
      if (path.startsWith("/api/v1/memories/") && req.method() === "PUT") {
        memoryPutPath = path;
        memoryPutPayload = req.postDataJSON() as Record<string, unknown>;
        return route.fulfill({
          json: {
            memory: {
              id: "mem-1",
              scope: "global",
              scope_id: "",
              key: "release_policy",
              content: String(memoryPutPayload.content ?? ""),
              tags: ["ops"],
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
            },
          },
        });
      }
      if (path === "/api/v1/schedules" && req.method() === "GET") {
        return route.fulfill({
          json: {
            schedules: [
              {
                id: "sch-1",
                name: "Nightly Audit",
                cron_expr: "0 2 * * *",
                action: "node_command",
                enabled: true,
                next_run_at: futureNextRun,
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString(),
              },
            ],
          },
        });
      }
      if (path === "/api/v1/mcp/connectors") return route.fulfill({ json: { connectors: [] } });
      if (path === "/api/v1/settings/notifications") {
        return route.fulfill({
          json: {
            telegram_bot_token: "",
            telegram_chat_id: "",
            webhook_url: "",
            notify_on_incident: true,
            notify_on_resolve: true,
            notify_on_node_offline: true,
            notify_on_approval: true,
            notify_on_workflow: true,
          },
        });
      }
      return route.fulfill({ json: {} });
    });

    await page.goto("/settings");

    // Provider Account edit with blank credentials omits credentials key
    await expect(page.getByText("Primary Claude")).toBeVisible();
    await page.getByRole("button", { name: "编辑" }).first().click();
    await page.getByPlaceholder("留空则保留现有加密密钥").waitFor({ state: "visible" });
    await page.getByPlaceholder("例如：Primary Claude").fill("Primary Claude Updated");
    await page.getByRole("button", { name: "更新供应商凭据" }).click();

    await expect.poll(() => paPostPayload).not.toBeNull();
    const paPayload = paPostPayload as Record<string, unknown> | null;
    expect(paPayload?.label).toBe("Primary Claude Updated");
    expect("credentials" in (paPayload ?? {})).toBe(false);

    // Memories & Schedules tab
    await page.getByRole("tab", { name: /记忆与定时/ }).click();
    await expect(page.getByText(/下次运行:.*后/)).toBeVisible();
    await expect(page.getByText(/下次运行:.*刚刚/)).toHaveCount(0);

    await page.getByText("release_policy").locator("..").locator("..").getByRole("button", { name: "编辑" }).click();
    await page.getByPlaceholder("记忆内容...").fill("Updated policy content");
    await page.getByRole("button", { name: "更新记忆" }).click();

    await expect.poll(() => memoryPutPath).toBe("/api/v1/memories/mem-1");
    const memPayload = memoryPutPayload as Record<string, unknown> | null;
    expect(memPayload?.content).toBe("Updated policy content");

    // Notifications tab shows MangoHub notice without Komari/incident controls
    await page.getByRole("tab", { name: "告警通知 (Notifications)" }).click();
    await expect(page.getByText("主机与服务 4D 监控已归口 MangoHub")).toBeVisible();
    await expect(page.locator('a[href="https://vps.mangoqwq.com"]')).toBeVisible();
    await expect(page.getByText("Komari API Token")).toHaveCount(0);

    assertNoErrors();
  });

  test("4. SessionPane coalesces reasoning_delta into one ThinkingBlock and renders plan_update.entries", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    const thinkSession = {
      id: "sess-think",
      node_id: baseNode.id,
      source: "native_agent",
      engine: "codex",
      project: "agent-fleet",
      title: "Thinking & Plan Session",
      status: "idle",
      capabilities: {
        send: true,
        queue: true,
        steer: true,
        stop: true,
        approve: true,
        diff_review: true,
        read_only: false,
      },
      updated_at: new Date().toISOString(),
    };

    await page.route("**/api/v1/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/v1/auth/me") return route.fulfill({ json: { authenticated: true, user: adminUser } });
      if (path === "/api/v1/nodes") return route.fulfill({ json: { nodes: [baseNode] } });
      if (path === "/api/v1/assistant/sessions") return route.fulfill({ json: { sessions: [] } });
      if (path === "/api/v1/sessions") return route.fulfill({ json: { sessions: [thinkSession], has_more: false, next_cursor: "" } });
      if (path === `/api/v1/sessions/${thinkSession.id}`) return route.fulfill({ json: { session: thinkSession } });
      if (path === `/api/v1/sessions/${thinkSession.id}/events`) {
        return route.fulfill({
          json: {
            events: [
              {
                session_id: thinkSession.id,
                seq: 1,
                kind: "reasoning_delta",
                payload: { text: "First step. " },
                emitted_at: "2026-12-29T10:00:00Z",
              },
              {
                session_id: thinkSession.id,
                seq: 2,
                kind: "reasoning_delta",
                payload: { text: "Second step." },
                emitted_at: "2026-12-29T10:00:01Z",
              },
              {
                session_id: thinkSession.id,
                seq: 3,
                kind: "plan_update",
                payload: {
                  title: "Release Plan",
                  entries: [{ id: "e1", title: "Verify contracts", status: "in_progress" }],
                },
                emitted_at: "2026-12-29T10:00:02Z",
              },
            ],
            has_more: false,
          },
        });
      }
      return route.fulfill({ json: { items: [], files: [], approvals: [], questions: [] } });
    });

    await page.goto(`/workspace?session=${thinkSession.id}`);
    await expect(page.getByRole("heading", { name: "Thinking & Plan Session" })).toBeVisible();

    const thoughtButtons = page.getByRole("button", { name: /Thought process/ });
    await expect(thoughtButtons).toHaveCount(1);
    await thoughtButtons.click();
    await expect(page.getByText("First step. Second step.")).toBeVisible();
    await expect(page.getByText("Verify contracts")).toBeVisible();

    assertNoErrors();
  });

  test("5. SessionTerminalPane reattaches existing terminal and detaches via 收起 without DELETE", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    let openedCount = 0;
    let deletedCount = 0;

    const termSession = {
      id: "sess-term-reattach",
      node_id: baseNode.id,
      source: "native_agent",
      engine: "codex",
      project: "agent-fleet",
      file_search_available: true,
      title: "Terminal Reattach Session",
      status: "idle",
      capabilities: {
        send: true,
        queue: true,
        steer: true,
        stop: true,
        approve: true,
        diff_review: true,
        read_only: false,
      },
      updated_at: new Date().toISOString(),
    };

    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (path === "/api/v1/auth/me") return route.fulfill({ json: { authenticated: true, user: adminUser } });
      if (path === "/api/v1/nodes") return route.fulfill({ json: { nodes: [baseNode] } });
      if (path === "/api/v1/assistant/sessions") return route.fulfill({ json: { sessions: [] } });
      if (path === "/api/v1/sessions") return route.fulfill({ json: { sessions: [termSession], has_more: false, next_cursor: "" } });
      if (path === `/api/v1/sessions/${termSession.id}`) return route.fulfill({ json: { session: termSession } });
      if (path === `/api/v1/sessions/${termSession.id}/events`) return route.fulfill({ json: { events: [], has_more: false } });
      if (path === `/api/v1/sessions/${termSession.id}/terminals` && req.method() === "GET") {
        return route.fulfill({
          json: {
            terminals: [
              {
                terminal_id: "term-existing-1",
                session_id: termSession.id,
                node_id: baseNode.id,
                shell: "bash",
                pty_mode: "pty",
                cols: 100,
                rows: 24,
              },
            ],
          },
        });
      }
      if (path === `/api/v1/sessions/${termSession.id}/terminals` && req.method() === "POST") {
        openedCount += 1;
        return route.fulfill({ status: 201, json: { terminal_id: "term-new" } });
      }
      if (path === "/api/v1/terminals/term-existing-1/snapshot") {
        return route.fulfill({
          json: {
            terminal_id: "term-existing-1",
            seq: 5,
            running: true,
            cols: 100,
            rows: 24,
            data_b64: Buffer.from("reattached-output\r\n", "utf8").toString("base64"),
          },
        });
      }
      if (path.startsWith("/api/v1/terminals/") && req.method() === "DELETE") {
        deletedCount += 1;
        return route.fulfill({ json: { ok: true } });
      }
      return route.fulfill({ json: { items: [], files: [], approvals: [], questions: [] } });
    });

    await page.goto(`/workspace?session=${termSession.id}`);
    await page.getByRole("button", { name: "终端", exact: true }).click();
    const termSection = page.getByRole("region", { name: "交互式终端" });
    await expect(termSection).toBeVisible();
    await expect(termSection).toContainText("reattached-output");
    expect(openedCount).toBe(0);

    await termSection.getByRole("button", { name: "收起" }).click();
    await expect(termSection).toBeHidden();
    expect(deletedCount).toBe(0);

    assertNoErrors();
  });

  test("6. SettingsPage lazy-loads tab queries instead of firing all 10 endpoints on mount", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    const requestedPaths = new Set<string>();
    await page.route("**/api/v1/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      requestedPaths.add(path);
      if (path === "/api/v1/auth/me") return route.fulfill({ json: { authenticated: true, user: adminUser } });
      if (path === "/api/v1/sessions") return route.fulfill({ json: { sessions: [], has_more: false, next_cursor: "" } });
      if (path === "/api/v1/assistant/sessions") return route.fulfill({ json: { sessions: [] } });
      if (path === "/api/v1/settings/models") return route.fulfill({ json: { models: [] } });
      if (path === "/api/v1/provider-accounts") return route.fulfill({ json: { accounts: [] } });
      if (path === "/api/v1/nodes") return route.fulfill({ json: { nodes: [baseNode] } });
      if (path === "/api/v1/memories") return route.fulfill({ json: { memories: [] } });
      if (path === "/api/v1/schedules") return route.fulfill({ json: { schedules: [] } });
      if (path === "/api/v1/mcp/connectors") return route.fulfill({ json: { connectors: [] } });
      if (path === "/api/v1/usage/summary") return route.fulfill({ json: { days: 7, total_tokens: 0, buckets: [] } });
      if (path === "/api/v1/api-keys") return route.fulfill({ json: { api_keys: [] } });
      if (path === "/api/v1/system/info") return route.fulfill({ json: { version: "v6.9.2" } });
      if (path === "/api/v1/settings/notifications") return route.fulfill({ json: { notify_on_approval: true } });
      return route.fulfill({ json: {} });
    });

    await page.goto("/settings");
    await expect(page.getByRole("tab", { name: /模型源/ })).toBeVisible();
    await page.waitForTimeout(300);

    expect(requestedPaths.has("/api/v1/settings/models")).toBe(true);
    expect(requestedPaths.has("/api/v1/provider-accounts")).toBe(true);
    expect(requestedPaths.has("/api/v1/memories")).toBe(false);
    expect(requestedPaths.has("/api/v1/schedules")).toBe(false);
    expect(requestedPaths.has("/api/v1/mcp/connectors")).toBe(false);
    expect(requestedPaths.has("/api/v1/usage/summary")).toBe(false);
    expect(requestedPaths.has("/api/v1/api-keys")).toBe(false);
    expect(requestedPaths.has("/api/v1/settings/notifications")).toBe(false);
    expect(requestedPaths.has("/api/v1/system/info")).toBe(false);

    // Switching to automation triggers memories & schedules lazily.
    await page.getByRole("tab", { name: /记忆与定时/ }).click();
    await expect.poll(() => requestedPaths.has("/api/v1/memories")).toBe(true);
    await expect.poll(() => requestedPaths.has("/api/v1/schedules")).toBe(true);

    assertNoErrors();
  });
});
