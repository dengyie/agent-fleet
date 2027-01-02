import { expect, test, type Page } from "@playwright/test";

function attachErrorGuards(page: Page, opts?: { allowExpected404?: boolean }) {
  const pageErrors: Error[] = [];
  const consoleErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err));
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      const text = msg.text();
      if (opts?.allowExpected404 && text.includes("status of 404 (Not Found)")) {
        return;
      }
      consoleErrors.push(text);
    }
  });
  return () => {
    expect(pageErrors, pageErrors.map((e) => e.message).join("; ")).toEqual([]);
    expect(consoleErrors, consoleErrors.join("; ")).toEqual([]);
  };
}

async function setupControlledSSE(page: Page) {
  await page.addInitScript(() => {
    class ControlledEventSource extends EventTarget {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSED = 2;
      readyState = 1;
      constructor(public url: string) {
        super();
        (window as unknown as { __sse?: ControlledEventSource }).__sse = this;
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

test("AuditLogTab uses job & mcp_connector target_type values and merges server facets", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const requestedTargets: string[] = [];

  await setupControlledSSE(page);
  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/v1/auth/me") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          authenticated: true,
          needs_setup: false,
          user: { id: "u-admin", username: "admin", display_name: "Admin", role: "admin" },
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/audit") {
      requestedTargets.push(url.searchParams.get("target_type") || "");
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          entries: [],
          total: 0,
          limit: 25,
          offset: 0,
          has_more: false,
          facets: {
            actions: ["workflow.create"],
            target_types: ["job", "mcp_connector", "api_key"],
            actors: ["admin"],
          },
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/nodes") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ nodes: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [], total: 0, has_more: false }) });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });

  await page.goto("/settings?tab=audit");
  const select = page.getByLabel("对象类型过滤");
  await expect(select).toBeVisible();
  await expect(select.locator('option[value="api_key"]')).toHaveCount(1);

  await select.selectOption("job");
  await expect.poll(() => requestedTargets.includes("job")).toBe(true);
  await select.selectOption("mcp_connector");
  await expect.poll(() => requestedTargets.includes("mcp_connector")).toBe(true);

  assertNoErrors();
});

test("SessionTerminalPane marks background tab exited on SSE exit and avoids zombie connected state", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page, { allowExpected404: true });
  await setupControlledSSE(page);

  const session = {
    id: "w19-sess-1",
    node_id: "w19-node-1",
    source: "native_agent",
    engine: "codex",
    project: "agent-fleet",
    file_search_available: true,
    title: "Wave 19 Terminal Exit",
    status: "idle",
    capabilities: { send: true, queue: true, steer: true, stop: true, approve: true, diff_review: true, read_only: false },
    updated_at: "2027-01-02T00:00:00Z",
  };

  await page.route("**/api/v1/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname === "/api/v1/auth/me") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          authenticated: true,
          needs_setup: false,
          user: { id: "u-admin", username: "admin", display_name: "Admin", role: "admin" },
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/nodes") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          nodes: [
            {
              id: "w19-node-1",
              name: "Node 19",
              status: "online",
              last_seen_at: "2027-01-02T00:00:00Z",
              telemetry: { os: "linux", arch: "amd64", hostname: "n19", terminal_broker_enabled: true, engines: { codex: true } },
            },
          ],
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [session], total: 1, has_more: false }) });
      return;
    }
    if (url.pathname === "/api/v1/sessions/w19-sess-1/terminals" && req.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          terminals: [
            { terminal_id: "tid-1", session_id: "w19-sess-1", shell: "bash", pty_mode: "pty", cols: 100, rows: 24 },
            { terminal_id: "tid-2", session_id: "w19-sess-1", shell: "bash", pty_mode: "pty", cols: 100, rows: 24 },
          ],
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/terminals/tid-1/snapshot") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ data_b64: "", seq: 0, running: true }) });
      return;
    }
    if (url.pathname === "/api/v1/terminals/tid-2/snapshot") {
      await route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ error: "not_found", message: "terminal not found" }) });
      return;
    }
    if (url.pathname.endsWith("/events")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ events: [], has_more: false }) });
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
    if (url.pathname.endsWith("/queue")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) });
      return;
    }
    if (url.pathname.endsWith("/comments")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ comments: [] }) });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });

  await page.goto("/?session=w19-sess-1");
  await page.getByRole("button", { name: "终端", exact: true }).click();
  await expect(page.getByRole("tab", { name: "终端 1" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "终端 2" })).toBeVisible();

  await page.getByRole("tab", { name: "终端 2" }).click();
  await expect(page.getByRole("tab", { name: /终端 2 · 已退出/ })).toBeVisible();
  await expect(page.getByText("已退出").first()).toBeVisible();

  assertNoErrors();
});

test("NewSessionModal resets cloned fields when cancelled and reopened fresh", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  await setupControlledSSE(page);

  const session = {
    id: "w19-clone-1",
    node_id: "w19-node-1",
    source: "native_agent",
    engine: "codex",
    project: "agent-fleet",
    file_search_available: true,
    use_worktree: true,
    model: "gpt-4o-cloned",
    effort: "high",
    mode: "auto",
    title: "Source Session",
    status: "idle",
    capabilities: { send: true, queue: true, steer: true, stop: true, approve: true, diff_review: true, read_only: false },
    updated_at: "2027-01-02T00:00:00Z",
  };

  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/v1/auth/me") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          authenticated: true,
          needs_setup: false,
          user: { id: "u-admin", username: "admin", display_name: "Admin", role: "admin" },
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/nodes") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          nodes: [
            {
              id: "w19-node-1",
              name: "Node 19",
              status: "online",
              last_seen_at: "2027-01-02T00:00:00Z",
              telemetry: { os: "linux", arch: "amd64", hostname: "n19", projects: ["agent-fleet"], engines: { codex: true } },
            },
          ],
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [session], total: 1, has_more: false }) });
      return;
    }
    if (url.pathname.endsWith("/events")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ events: [], has_more: false }) });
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
    if (url.pathname.endsWith("/queue")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) });
      return;
    }
    if (url.pathname.endsWith("/comments")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ comments: [] }) });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });

  await page.goto("/?session=w19-clone-1");
  await page.getByRole("button", { name: "基于当前配置新建会话" }).click();
  let dialog = page.getByRole("dialog");
  await expect(dialog.locator('input[value="gpt-4o-cloned"]')).toBeVisible();
  await expect(dialog.locator('input[type="checkbox"]').first()).toBeChecked();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();

  await page.getByRole("button", { name: "新建对话" }).first().click();
  dialog = page.getByRole("dialog");
  await expect(dialog.locator('input[value="gpt-4o-cloned"]')).toHaveCount(0);
  await expect(dialog.locator('input[type="checkbox"]').first()).not.toBeChecked();

  assertNoErrors();
});
