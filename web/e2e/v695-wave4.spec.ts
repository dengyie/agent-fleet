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
  id: "w4-node-1",
  name: "Wave4 Node Alpha",
  status: "online",
  last_seen_at: "2026-12-31T08:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w4",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.5",
  },
};

const sessionA = {
  id: "w4-sess-a",
  node_id: "w4-node-1",
  source: "web",
  engine: "codex",
  project: "agent-fleet",
  file_search_available: true,
  title: "Wave 4 Session A",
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

const sessionB = {
  ...sessionA,
  id: "w4-sess-b",
  title: "Wave 4 Session B",
  status: "running",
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
  ) =>
    | { status?: number; json: unknown }
    | "abort_delay"
    | null
) {
  await controlledStream(page);
  await page.route("**/api/v1/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const method = req.method();
    const bodyText = req.postData();

    if (extraHandler) {
      const handled = extraHandler(url, method, bodyText);
      if (handled === "abort_delay") {
        await new Promise((r) => setTimeout(r, 15000));
        await route.abort("aborted").catch(() => {});
        return;
      }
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
          version: "v6.9.5",
          commit: "wave4",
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
        body: JSON.stringify({ sessions: [sessionA, sessionB] }),
      });
      return;
    }
    if (url.pathname === `/api/v1/sessions/${sessionA.id}`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ session: sessionA }),
      });
      return;
    }
    if (url.pathname === `/api/v1/sessions/${sessionB.id}`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ session: sessionB }),
      });
      return;
    }
    if (
      url.pathname.endsWith("/events") ||
      url.pathname.endsWith("/turns") ||
      url.pathname.endsWith("/approvals") ||
      url.pathname.endsWith("/questions") ||
      url.pathname.endsWith("/comments") ||
      url.pathname.endsWith("/queue")
    ) {
      const key = url.pathname.split("/").pop() === "queue" ? "items" : url.pathname.split("/").pop()!;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ [key]: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/assistant/sessions") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          sessions: [
            {
              id: "asst-w4-1",
              title: "Wave4 Assistant",
              source: "assistant",
              status: "idle",
              updated_at: "2026-12-31T08:00:00Z",
            },
          ],
        }),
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

test("HubAssistantPane Stop button aborts in-flight request and refetches messages", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  let messageFetches = 0;

  await mockCommonAPI(page, (url, method) => {
    if (url.pathname === "/api/v1/assistant/sessions/asst-w4-1/messages" && method === "GET") {
      messageFetches += 1;
      return { json: { messages: [] } };
    }
    if (url.pathname === "/api/v1/assistant/sessions/asst-w4-1/messages" && method === "POST") {
      return "abort_delay";
    }
    return null;
  });

  await page.goto("/workspace");
  await page.getByRole("tab", { name: "主助手" }).click();
  await expect(page.getByText("Wave4 Assistant").first()).toBeVisible();
  await expect.poll(() => messageFetches).toBeGreaterThanOrEqual(1);
  const fetchesBeforeSend = messageFetches;

  const input = page.getByPlaceholder(/向 Hub 主助手提问/i);
  await input.fill("Long running question");
  await input.press("Enter");

  const stopBtn = page.getByRole("button", { name: /停止生成|Stop/i }).first();
  await expect(stopBtn).toBeVisible();
  await stopBtn.click();

  await expect(page.getByText("已取消当前主助手请求")).toBeVisible();
  await expect.poll(() => messageFetches).toBeGreaterThan(fetchesBeforeSend);
  assertClean();
});

test("NewSessionModal and FleetPage Enroll modal close on Escape", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  await mockCommonAPI(page);

  await page.goto(`/workspace?session=${sessionA.id}`);
  await page.getByRole("button", { name: "新建对话" }).first().click();
  const newSessHeading = page.getByText("新建 Agent 会话").or(page.getByRole("dialog"));
  await expect(newSessHeading.first()).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: /启动会话|创建/i }).first()).toBeHidden();

  await page.goto("/fleet");
  await expect(page.getByText("Wave4 Node Alpha").first()).toBeVisible();
  await page.getByRole("button", { name: /接入节点|添加节点|节点令牌/i }).first().click();
  const enrollDialog = page.getByRole("dialog");
  await expect(enrollDialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(enrollDialog).toBeHidden();
  assertClean();
});

test("decomposed SettingsPage tabs stay lazy and show error banners with retry", async ({ page }) => {
  const pageErrors: Error[] = [];
  page.on("pageerror", (err) => pageErrors.push(err));
  let modelsHits = 0;
  let allowModelsSuccess = false;
  let usageHits = 0;
  let notifHits = 0;

  await mockCommonAPI(page, (url) => {
    if (url.pathname === "/api/v1/settings/models") {
      modelsHits += 1;
      if (!allowModelsSuccess) {
        return { status: 500, json: { error: "boom", message: "models temp error" } };
      }
      return {
        json: {
          models: [
            {
              id: "m1",
              name: "Recovered Model",
              provider: "openai",
              base_url: "https://api.openai.com/v1",
              api_key: "",
              model: "gpt-4o",
              max_tokens: 4096,
              is_default: true,
            },
          ],
        },
      };
    }
    if (url.pathname === "/api/v1/usage/summary") {
      usageHits += 1;
      return { status: 500, json: { error: "boom", message: "usage unavailable" } };
    }
    if (url.pathname === "/api/v1/settings/notifications") {
      notifHits += 1;
      return { json: { notify_on_node_offline: true } };
    }
    return null;
  });

  await page.goto("/settings");
  expect(usageHits).toBe(0);
  expect(notifHits).toBe(0);

  await expect(page.getByRole("alert").filter({ hasText: "加载模型配置失败" })).toBeVisible({
    timeout: 15_000,
  });
  allowModelsSuccess = true;
  await page.getByRole("button", { name: "重试" }).first().click();
  await expect(page.getByText("Recovered Model")).toBeVisible();

  await page.getByRole("tab", { name: /用量统计/i }).click();
  await expect.poll(() => usageHits).toBeGreaterThanOrEqual(1);
  await expect(page.getByRole("alert").filter({ hasText: "加载用量统计失败" })).toBeVisible({
    timeout: 15_000,
  });
  expect(pageErrors).toEqual([]);
});

test("extracted SessionComposer preserves drafts across switches and SessionRuntimePanel clears model", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  let patchedBody: Record<string, unknown> | null = null;
  let stateA = { ...sessionA };

  await mockCommonAPI(page, (url, method, bodyText) => {
    if (url.pathname === "/api/v1/sessions" && method === "GET") {
      return { json: { sessions: [stateA, sessionB] } };
    }
    if (url.pathname === `/api/v1/sessions/${sessionA.id}` && method === "GET") {
      return { json: { session: stateA } };
    }
    if (url.pathname === `/api/v1/sessions/${sessionA.id}/runtime` && method === "PATCH") {
      patchedBody = bodyText ? JSON.parse(bodyText) : null;
      stateA = { ...stateA, model: "" };
      return { json: { session: stateA } };
    }
    return null;
  });

  await page.goto(`/workspace?session=${sessionA.id}`);
  const composer = page.getByPlaceholder(/输入指令/i);
  await composer.fill("draft for A");
  await expect(page.getByText("草稿已暂存")).toBeVisible();

  await page.getByRole("button", { name: /Wave 4 Session B/i }).first().click();
  await expect(page.getByPlaceholder(/Steer|输入指令/i)).toHaveValue("");

  await page.getByRole("button", { name: /Wave 4 Session A/i }).first().click();
  await expect(page.getByPlaceholder(/输入指令/i)).toHaveValue("draft for A");

  await page.getByPlaceholder(/输入指令/i).fill("/mode full-access");
  await page.getByPlaceholder(/输入指令/i).press("Enter");
  await expect(page.getByText("Mode: full-access")).toBeVisible();

  await page.getByRole("button", { name: "运行参数" }).click();
  const modelInput = page.getByPlaceholder("默认模型");
  await expect(modelInput).toHaveValue("gpt-4o");
  await modelInput.fill("");
  await page.getByRole("button", { name: "保存参数" }).click();

  await expect.poll(() => patchedBody).not.toBeNull();
  expect(patchedBody).toEqual({ model: "", mode: "full-access" });
  assertClean();
});

test("SessionPane steer retry reuses the same client_token after transient error", async ({ page }) => {
  const tokens: string[] = [];

  await mockCommonAPI(page, (url, method, bodyText) => {
    if (url.pathname === `/api/v1/sessions/${sessionB.id}/steer` && method === "POST") {
      const parsed = bodyText ? (JSON.parse(bodyText) as { client_token?: string }) : {};
      if (parsed.client_token) tokens.push(parsed.client_token);
      if (tokens.length === 1) {
        return { status: 500, json: { error: "temp", message: "transient steer failure" } };
      }
      return { json: { status: "live_stdin" } };
    }
    return null;
  });

  await page.goto(`/workspace?session=${sessionB.id}`);
  const composer = page.getByPlaceholder(/Steer/i);
  await composer.fill("please check edge case");

  const steerBtn = page.getByRole("button", { name: "Steer（插话引导）" });
  await steerBtn.click();
  await expect(page.getByText(/transient steer failure/i)).toBeVisible();

  await steerBtn.click();
  await expect(page.getByText(/live_stdin/i)).toBeVisible();

  expect(tokens.length).toBe(2);
  expect(tokens[0]).toBe(tokens[1]);
});
