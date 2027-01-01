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

const adminUser = {
  id: "u-admin",
  username: "admin",
  display_name: "Admin",
  role: "admin",
};

const baseNode = {
  id: "w10-node-1",
  name: "Wave10 Node Alpha",
  status: "online",
  last_seen_at: "2027-01-01T08:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w10",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    project_roots: [{ name: "agent-fleet", path: "/srv/agent-fleet" }],
    terminal_broker_enabled: true,
    agent_version: "v6.9.11",
  },
};

function makeSession(overrides: Record<string, unknown> = {}) {
  return {
    id: "w10-sess-1",
    node_id: "w10-node-1",
    source: "native_agent",
    engine: "codex",
    project: "agent-fleet",
    file_search_available: true,
    use_worktree: false,
    title: "Wave 10 Session",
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
    updated_at: "2027-01-01T08:00:00Z",
    ...overrides,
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
  sessions: Record<string, unknown>[],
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
          user: adminUser,
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/system/info") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          version: "v6.9.11",
          commit: "wave10",
          build_date: "2027-01-01",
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
    if (url.pathname === "/api/v1/sessions" && method === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          sessions,
          total: sessions.length,
          has_more: false,
        }),
      });
      return;
    }
    const sessMatch = url.pathname.match(/^\/api\/v1\/sessions\/([^/]+)$/);
    if (sessMatch && method === "GET") {
      const found = sessions.find((s) => s.id === sessMatch[1]);
      await route.fulfill({
        status: found ? 200 : 404,
        contentType: "application/json",
        body: JSON.stringify(
          found
            ? { session: found }
            : { error: "not_found", message: "not found" }
        ),
      });
      return;
    }
    if (url.pathname.endsWith("/events")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ events: [], has_more: false }),
      });
      return;
    }
    if (url.pathname.endsWith("/approvals")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ approvals: [] }) });
      return;
    }
    if (url.pathname.endsWith("/questions")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ questions: [] }) });
      return;
    }
    if (url.pathname.endsWith("/queue") && method === "GET") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) });
      return;
    }
    if (url.pathname.endsWith("/comments")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ comments: [] }) });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({}),
    });
  });
}

test("multi-terminal tabs open, switch, and close sibling PTYs cleanly", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const term1 = {
    terminal_id: "term-1",
    session_id: "w10-sess-1",
    shell: "bash",
    pty_mode: "pty",
    cols: 100,
    rows: 24,
  };
  const term2 = {
    terminal_id: "term-2",
    session_id: "w10-sess-1",
    shell: "zsh",
    pty_mode: "pty",
    cols: 100,
    rows: 24,
  };
  const snapshots: string[] = [];
  const closed: string[] = [];

  await mockCommonAPI(page, [makeSession()], (url, method) => {
    if (url.pathname === "/api/v1/sessions/w10-sess-1/terminals" && method === "GET") {
      return { json: { terminals: [term1] } };
    }
    if (url.pathname === "/api/v1/sessions/w10-sess-1/terminals" && method === "POST") {
      return { json: term2 };
    }
    const snapMatch = url.pathname.match(/^\/api\/v1\/terminals\/([^/]+)\/snapshot$/);
    if (snapMatch && method === "GET") {
      snapshots.push(snapMatch[1]);
      return {
        json: {
          terminal_id: snapMatch[1],
          session_id: "w10-sess-1",
          seq: 1,
          cols: 100,
          rows: 24,
          running: true,
        },
      };
    }
    const delMatch = url.pathname.match(/^\/api\/v1\/terminals\/([^/]+)$/);
    if (delMatch && method === "DELETE") {
      closed.push(delMatch[1]);
      return { json: { ok: true } };
    }
    return null;
  });

  await page.goto("/?session=w10-sess-1");
  await page.getByRole("button", { name: "终端", exact: true }).click();

  const tab1 = page.getByRole("tab", { name: "终端 1" });
  await expect(tab1).toHaveAttribute("aria-selected", "true");

  await page.getByRole("button", { name: "新建终端" }).click();
  const tab2 = page.getByRole("tab", { name: "终端 2" });
  await expect(tab2).toHaveAttribute("aria-selected", "true");

  await tab1.click();
  await expect(tab1).toHaveAttribute("aria-selected", "true");
  await expect.poll(() => snapshots.includes("term-1")).toBe(true);

  await page.getByRole("button", { name: "关闭终端" }).click();
  await expect.poll(() => closed).toEqual(["term-1"]);
  await expect(page.getByRole("region", { name: "交互式终端" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "终端 1" })).toHaveAttribute("aria-selected", "true");

  await page.getByRole("button", { name: "关闭终端" }).click();
  await expect.poll(() => closed).toEqual(["term-1", "term-2"]);
  await expect(page.getByRole("region", { name: "交互式终端" })).toBeHidden();

  assertNoErrors();
});

test("CommandPalette searches sessions via server API and navigates to node", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const searchQueries: string[] = [];

  await mockCommonAPI(page, [makeSession()], (url, method) => {
    if (url.pathname === "/api/v1/sessions/search" && method === "GET") {
      const q = url.searchParams.get("q") || "";
      searchQueries.push(q);
      return {
        json: {
          sessions: [makeSession({ id: "w10-hit", title: "Wave10 Search Hit" })],
          events: [],
        },
      };
    }
    return null;
  });

  await page.goto("/workspace");
  await expect(page.getByRole("button", { name: /搜索会话、节点或页面/ })).toBeVisible();
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "Command palette" });
  await expect(dialog).toBeVisible();

  const input = dialog.getByPlaceholder("输入页面、会话名称或节点名...");
  await input.fill("wave10");
  await expect.poll(() => searchQueries.includes("wave10")).toBe(true);
  await expect(dialog.getByText("Wave10 Search Hit")).toBeVisible();

  await input.press("Escape");
  await expect(dialog).toBeHidden();

  await page.keyboard.press("Control+k");
  await expect(dialog).toBeVisible();
  await dialog.getByPlaceholder("输入页面、会话名称或节点名...").fill("Wave10 Node Alpha");
  await dialog.getByText("Wave10 Node Alpha").first().click();
  await expect(page).toHaveURL(/\/fleet\?node=w10-node-1/);

  assertNoErrors();
});

test("PromptQueueBar supports enqueue and delete on running session", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const queueState = [
    {
      id: "q-1",
      session_id: "w10-sess-1",
      position: 1,
      prompt: "First queued step",
      status: "queued",
      created_at: "2027-01-01T08:00:00Z",
      updated_at: "2027-01-01T08:00:00Z",
    },
  ];
  const postedPrompts: string[] = [];
  const deletedIds: string[] = [];

  await mockCommonAPI(
    page,
    [makeSession({ status: "running" })],
    (url, method, bodyText) => {
      if (url.pathname === "/api/v1/sessions/w10-sess-1/queue" && method === "GET") {
        return { json: { items: queueState } };
      }
      if (url.pathname === "/api/v1/sessions/w10-sess-1/queue" && method === "POST") {
        const body = JSON.parse(bodyText || "{}") as { prompt: string };
        postedPrompts.push(body.prompt);
        const item = {
          id: "q-2",
          session_id: "w10-sess-1",
          position: 2,
          prompt: body.prompt,
          status: "queued",
          created_at: "2027-01-01T08:01:00Z",
          updated_at: "2027-01-01T08:01:00Z",
        };
        queueState.push(item);
        return { json: { item } };
      }
      const delMatch = url.pathname.match(/^\/api\/v1\/sessions\/w10-sess-1\/queue\/([^/]+)$/);
      if (delMatch && method === "DELETE") {
        deletedIds.push(delMatch[1]);
        const idx = queueState.findIndex((i) => i.id === delMatch[1]);
        if (idx >= 0) queueState.splice(idx, 1);
        return { json: { ok: true } };
      }
      return null;
    }
  );

  await page.goto("/?session=w10-sess-1");
  await expect(page.getByText("First queued step")).toBeVisible();

  await page.getByRole("button", { name: "加入队列" }).click();
  await page.getByPlaceholder("输入要排队的后续指令...").fill("Second queued step");
  await page.getByRole("button", { name: "入队", exact: true }).click();

  await expect.poll(() => postedPrompts).toEqual(["Second queued step"]);
  await expect(page.getByText("Second queued step")).toBeVisible();

  await page.locator('button[title="删除"]').first().click();
  await expect.poll(() => deletedIds).toEqual(["q-1"]);
  await expect(page.getByText("First queued step")).toBeHidden();

  assertNoErrors();
});

test("NodeProjectsModal adds project root and dispatches PUT /projects", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const putBodies: Array<Record<string, unknown>> = [];

  await mockCommonAPI(page, [makeSession()], (url, method, bodyText) => {
    if (url.pathname === "/api/v1/nodes/w10-node-1/projects" && method === "PUT") {
      putBodies.push(JSON.parse(bodyText || "{}") as Record<string, unknown>);
      return {
        json: {
          command_id: "cmd-proj-1",
          status: "succeeded",
          projects: ["agent-fleet", "docs"],
        },
      };
    }
    return null;
  });

  await page.goto("/fleet");
  await page.getByRole("button", { name: "项目白名单" }).click();
  const dialog = page.getByRole("dialog", { name: "项目白名单 - Wave10 Node Alpha" });
  await expect(dialog).toBeVisible();

  await dialog.getByRole("button", { name: "添加项目目录" }).click();
  const nameInputs = dialog.getByPlaceholder("例如 agent-fleet");
  const pathInputs = dialog.getByPlaceholder(/\/workspace\/agent-fleet/);
  await nameInputs.last().fill("docs");
  await pathInputs.last().fill("/srv/docs");

  await dialog.getByRole("button", { name: "保存并下发" }).click();
  await expect.poll(() => putBodies.length).toBe(1);
  expect(putBodies[0]).toEqual({
    projects: [
      { name: "agent-fleet", path: "/srv/agent-fleet" },
      { name: "docs", path: "/srv/docs" },
    ],
  });

  assertNoErrors();
});

test("CliAuthorizePage approves CLI login grant with exact user_id payload", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const approveBodies: Array<Record<string, unknown>> = [];

  await mockCommonAPI(page, [makeSession()], (url, method, bodyText) => {
    if (url.pathname === "/api/v1/auth/cli/options" && method === "GET") {
      return {
        json: {
          grant: url.searchParams.get("grant"),
          accounts: [adminUser],
        },
      };
    }
    if (url.pathname === "/api/v1/auth/cli/approve" && method === "POST") {
      approveBodies.push(JSON.parse(bodyText || "{}") as Record<string, unknown>);
      return {
        json: {
          ok: true,
          state: "authorized",
        },
      };
    }
    return null;
  });

  await page.goto("/cli-authorize?grant=w10-grant-1");
  await expect(page.getByRole("heading", { name: "授权 CLI 登录 (agf login)" })).toBeVisible();
  await page.getByRole("button", { name: /Admin/ }).click();

  await expect(page.getByRole("heading", { name: "CLI 授权成功" })).toBeVisible();
  expect(approveBodies).toEqual([{ grant: "w10-grant-1", user_id: "u-admin" }]);

  assertNoErrors();
});
