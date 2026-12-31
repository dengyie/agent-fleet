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
  id: "w8-node-1",
  name: "Wave8 Node Alpha",
  status: "online",
  last_seen_at: "2026-12-31T08:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w8",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.9",
  },
};

function makeSession(overrides: Record<string, unknown> = {}) {
  return {
    id: "w8-sess-1",
    node_id: "w8-node-1",
    source: "web",
    engine: "codex",
    project: "agent-fleet",
    file_search_available: true,
    use_worktree: true,
    title: "Wave 8 Initial Title",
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
  sessionsRef: { list: Record<string, unknown>[] },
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
          version: "v6.9.9",
          commit: "wave8",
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
    if (url.pathname === "/api/v1/sessions" && method === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          sessions: sessionsRef.list,
          total: sessionsRef.list.length,
          has_more: false,
        }),
      });
      return;
    }
    const sessMatch = url.pathname.match(/^\/api\/v1\/sessions\/([^/]+)$/);
    if (sessMatch && method === "GET") {
      const found = sessionsRef.list.find((s) => s.id === sessMatch[1]);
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
    if (url.pathname.endsWith("/comments")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ comments: [] }),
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

test("inline session rename via Enter updates header and calls PATCH", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const sessionsRef = { list: [makeSession()] };
  const patchCalls: Array<{ path: string; body: Record<string, unknown> }> = [];

  await mockCommonAPI(page, sessionsRef, (url, method, bodyText) => {
    if (url.pathname === "/api/v1/sessions/w8-sess-1" && method === "PATCH") {
      const body = JSON.parse(bodyText || "{}") as Record<string, unknown>;
      patchCalls.push({ path: url.pathname, body });
      const updated = { ...sessionsRef.list[0], title: String(body.title ?? "") };
      sessionsRef.list = [updated];
      return { json: { session: updated } };
    }
    return null;
  });

  await page.goto("/?session=w8-sess-1");
  await expect(page.getByRole("heading", { name: "Wave 8 Initial Title" })).toBeVisible();

  await page.getByRole("button", { name: "重命名会话" }).click();
  const input = page.getByRole("textbox", { name: "会话标题" });
  await expect(input).toBeVisible();
  await input.fill("Wave 8 重命名测试");
  await input.press("Enter");

  await expect(input).toBeHidden();
  await expect(page.getByRole("heading", { name: "Wave 8 重命名测试" })).toBeVisible();
  expect(patchCalls).toEqual([
    { path: "/api/v1/sessions/w8-sess-1", body: { title: "Wave 8 重命名测试" } },
  ]);

  assertNoErrors();
});

test("inline rename Escape cancels and API error keeps form open for retry", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page, [/400 \(Bad Request\)/]);
  const sessionsRef = { list: [makeSession()] };
  let patchCount = 0;

  await mockCommonAPI(page, sessionsRef, (url, method, bodyText) => {
    if (url.pathname === "/api/v1/sessions/w8-sess-1" && method === "PATCH") {
      patchCount += 1;
      const body = JSON.parse(bodyText || "{}") as Record<string, unknown>;
      if (patchCount === 1) {
        return {
          status: 400,
          json: {
            error: "invalid_request",
            message: "title rejected by server",
          },
        };
      }
      const updated = { ...sessionsRef.list[0], title: String(body.title ?? "") };
      sessionsRef.list = [updated];
      return { json: { session: updated } };
    }
    return null;
  });

  await page.goto("/?session=w8-sess-1");
  await expect(page.getByRole("heading", { name: "Wave 8 Initial Title" })).toBeVisible();

  // Escape cancels without firing PATCH.
  await page.getByRole("button", { name: "重命名会话" }).click();
  const input = page.getByRole("textbox", { name: "会话标题" });
  await input.fill("Should Not Save");
  await input.press("Escape");
  await expect(input).toBeHidden();
  await expect(page.getByRole("heading", { name: "Wave 8 Initial Title" })).toBeVisible();
  expect(patchCount).toBe(0);

  // First PATCH fails -> inline alert visible and form remains open.
  await page.getByRole("button", { name: "重命名会话" }).click();
  await input.fill("Retry Title");
  await page.getByRole("button", { name: "保存会话标题" }).click();
  await expect(page.getByRole("alert")).toContainText("title rejected by server");
  await expect(input).toBeVisible();
  expect(patchCount).toBe(1);

  // Retry succeeds -> header updates and input closes.
  await page.getByRole("button", { name: "保存会话标题" }).click();
  await expect(input).toBeHidden();
  await expect(page.getByRole("heading", { name: "Retry Title" })).toBeVisible();
  expect(patchCount).toBe(2);

  assertNoErrors();
});

test("extracted worktree cleanup UI preserves two-step dirty force confirmation", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page, [/409 \(Conflict\)/]);
  const sessionsRef = { list: [makeSession()] };
  const cleanupBodies: Array<{ force?: boolean }> = [];

  await mockCommonAPI(page, sessionsRef, (url, method, bodyText) => {
    if (
      url.pathname === "/api/v1/sessions/w8-sess-1/worktree/cleanup" &&
      method === "POST"
    ) {
      const body = JSON.parse(bodyText || "{}") as { force?: boolean };
      cleanupBodies.push(body);
      if (!body.force) {
        return {
          status: 409,
          json: {
            error: "worktree_dirty",
            message: "worktree has uncommitted changes",
          },
        };
      }
      return {
        json: {
          worktree_cleanup: {
            removed: true,
            branch_deleted: true,
            message: "已强制清理托管 Worktree 并删除临时分支",
          },
        },
      };
    }
    return null;
  });

  await page.goto("/?session=w8-sess-1");
  await page.getByRole("button", { name: "清理托管 Worktree" }).click();
  await expect(page.getByRole("heading", { name: "清理托管 Worktree" })).toBeVisible();
  await page.getByRole("button", { name: "确认清理" }).click();

  await expect(
    page.getByRole("heading", { name: "检测到未提交修改 — 确认强制清理 Worktree？" })
  ).toBeVisible();
  await page.getByRole("button", { name: "强制清理（丢弃修改）" }).click();

  const statusBanner = page.getByRole("status");
  await expect(statusBanner).toContainText("已强制清理托管 Worktree 并删除临时分支");
  await page.getByRole("button", { name: "关闭 Worktree 提示" }).click();
  await expect(statusBanner).toBeHidden();

  expect(cleanupBodies).toEqual([{ force: false }, { force: true }]);
  assertNoErrors();
});
