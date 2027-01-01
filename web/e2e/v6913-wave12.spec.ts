import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs/promises";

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
  id: "w12-node-1",
  name: "Wave12 Node Alpha",
  status: "online",
  last_seen_at: "2027-01-02T00:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w12",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.13",
  },
};

const originSession = {
  id: "w12-sess-1",
  node_id: "w12-node-1",
  source: "native_agent",
  engine: "codex",
  project: "agent-fleet",
  file_search_available: true,
  use_worktree: true,
  title: "Wave 12 Origin",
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
  updated_at: "2027-01-02T00:00:00Z",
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
          user: adminUser,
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
          sessions: [originSession],
          total: 1,
          has_more: false,
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/sessions/w12-sess-1" && method === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ session: originSession }),
      });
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
}

test("clones session config from SessionHeaderBar into NewSessionModal", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const createdBodies: Array<Record<string, unknown>> = [];

  await mockCommonAPI(page, (url, method, bodyText) => {
    if (url.pathname === "/api/v1/sessions" && method === "POST") {
      const body = JSON.parse(bodyText || "{}") as Record<string, unknown>;
      createdBodies.push(body);
      return {
        json: {
          session: {
            ...originSession,
            id: "w12-sess-2",
            title: String(body.title || ""),
          },
        },
      };
    }
    return null;
  });

  await page.goto("/?session=w12-sess-1");
  await page.getByRole("button", { name: "基于当前配置新建会话" }).click();

  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('input[value="Wave 12 Origin (副本)"]')).toBeVisible();
  await expect(dialog.locator('input[value="gpt-4o"]')).toBeVisible();
  await expect(dialog.locator('input[type="checkbox"]').first()).toBeChecked();

  await dialog.getByRole("button", { name: "启动对话" }).click();

  await expect.poll(() => createdBodies.length).toBe(1);
  expect(createdBodies[0]).toMatchObject({
    node_id: "w12-node-1",
    engine: "codex",
    project: "agent-fleet",
    use_worktree: true,
    model: "gpt-4o",
    effort: "high",
    mode: "auto",
    title: "Wave 12 Origin (副本)",
  });

  assertNoErrors();
});

test("audit log tab renders action facets and exports formula-safe CSV", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);

  await mockCommonAPI(page, (url, method) => {
    if (url.pathname === "/api/v1/audit" && method === "GET") {
      return {
        json: {
          entries: [
            {
              id: 1,
              actor_name: "=SUM(A1)",
              action: "session.rename",
              target_type: "session",
              target_id: "w12-sess-1",
              detail: { note: "safe export check" },
              remote_addr: "127.0.0.1",
              created_at: "2027-01-02T00:00:00Z",
            },
          ],
          total: 1,
          limit: 25,
          offset: 0,
          has_more: false,
          facets: {
            actions: ["session.create", "session.rename"],
            target_types: ["session"],
            actors: ["=SUM(A1)"],
          },
        },
      };
    }
    return null;
  });

  await page.goto("/settings?tab=audit");
  await expect(page.getByText("session.rename")).toBeVisible();
  await expect(page.locator('#audit-action-facets option[value="session.create"]')).toHaveCount(1);
  await expect(page.locator('#audit-action-facets option[value="session.rename"]')).toHaveCount(1);

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "导出审计日志 CSV" }).click(),
  ]);

  expect(download.suggestedFilename()).toMatch(/^audit-logs-\d{4}-\d{2}-\d{2}\.csv$/);
  const path = await download.path();
  expect(path).toBeTruthy();
  const content = await fs.readFile(path!, "utf8");
  expect(content).toContain("id,created_at,action,actor_name,remote_addr,target_type,target_id,detail");
  expect(content).toContain("session.rename");
  expect(content).toContain("'=SUM(A1)");

  assertNoErrors();
});
