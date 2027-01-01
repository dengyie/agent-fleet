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
  id: "w9-node-1",
  name: "Wave9 Node Alpha",
  status: "online",
  last_seen_at: "2027-01-01T08:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w9",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.10",
  },
};

const exportSession = {
  id: "w9-sess-1",
  node_id: "w9-node-1",
  source: "native_agent",
  engine: "codex",
  project: "agent-fleet",
  file_search_available: true,
  use_worktree: false,
  title: "Wave 9 Export Session",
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
    if (url.pathname === "/api/v1/system/info") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          version: "v6.9.10",
          commit: "wave9",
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
          sessions: [exportSession],
          total: 1,
          has_more: false,
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/sessions/w9-sess-1" && method === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ session: exportSession }),
      });
      return;
    }
    if (url.pathname.endsWith("/events")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          events: [
            {
              event_id: "ev-1",
              cursor: "c-1",
              kind: "user_message",
              payload: { text: "Please run verification" },
              emitted_at: "2027-01-01T08:01:00Z",
            },
            {
              event_id: "ev-2",
              cursor: "c-2",
              kind: "tool_call",
              payload: { call_id: "tc-1", name: "run_shell", args: { cmd: "go test ./..." } },
              emitted_at: "2027-01-01T08:01:05Z",
            },
            {
              event_id: "ev-3",
              cursor: "c-3",
              kind: "tool_result",
              payload: { call_id: "tc-1", name: "run_shell", output: "PASS", status: "success" },
              emitted_at: "2027-01-01T08:01:06Z",
            },
            {
              event_id: "ev-4",
              cursor: "c-4",
              kind: "assistant_message",
              payload: { text: "Verification succeeded cleanly." },
              emitted_at: "2027-01-01T08:01:10Z",
            },
          ],
          has_more: false,
        }),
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
    if (url.pathname.endsWith("/queue")) {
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

test("admin audit log tab lists, filters, expands detail, and paginates", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const requests: string[] = [];

  await mockCommonAPI(page, (url, method) => {
    if (url.pathname === "/api/v1/audit" && method === "GET") {
      requests.push(url.search);
      const offset = Number(url.searchParams.get("offset") || "0");
      if (offset >= 25) {
        return {
          json: {
            entries: [
              {
                id: 1,
                actor_name: "admin",
                action: "session.create",
                target_type: "session",
                target_id: "s-page-2",
                detail: { title: "Page 2 entry" },
                remote_addr: "127.0.0.1",
                created_at: "2027-01-01T07:00:00Z",
              },
            ],
            total: 26,
            limit: 25,
            offset: 25,
            has_more: false,
          },
        };
      }
      return {
        json: {
          entries: [
            {
              id: 26,
              actor_name: "admin",
              action: "session.rename",
              target_type: "session",
              target_id: "s-page-1",
              detail: { previous_title: "Old", title: "New Renamed" },
              remote_addr: "127.0.0.1",
              created_at: "2027-01-01T08:00:00Z",
            },
          ],
          total: 26,
          limit: 25,
          offset: 0,
          has_more: true,
        },
      };
    }
    return null;
  });

  await page.goto("/settings?tab=audit");
  await expect(page.getByRole("heading", { name: "系统审计日志" })).toBeVisible();
  await expect(page.getByText("session.rename")).toBeVisible();
  await expect(page.getByText("共 26 条")).toBeVisible();

  await page.getByRole("button", { name: "查看审计详情" }).click();
  await expect(page.getByText('"title": "New Renamed"')).toBeVisible();

  await page.getByRole("combobox", { name: "对象类型过滤" }).selectOption("session");
  await page.getByRole("textbox", { name: "搜索审计日志" }).fill("rename");
  await expect.poll(() =>
    requests.some((s) => s.includes("target_type=session") && s.includes("q=rename"))
  ).toBe(true);

  await page.getByRole("button", { name: "下一页" }).click();
  await expect(page.getByText("session.create")).toBeVisible();
  expect(requests.some((s) => s.includes("offset=25"))).toBe(true);

  assertNoErrors();
});

test("session header exports transcript as Markdown file", async ({ page }) => {
  const assertNoErrors = attachErrorGuards(page);
  await mockCommonAPI(page);

  await page.goto("/?session=w9-sess-1");
  await expect(page.getByText("Verification succeeded cleanly.")).toBeVisible();

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "导出会话 Markdown" }).click(),
  ]);

  expect(download.suggestedFilename()).toBe("Wave-9-Export-Session.md");
  const path = await download.path();
  expect(path).toBeTruthy();
  const content = await fs.readFile(path!, "utf8");
  expect(content).toContain("# Wave 9 Export Session");
  expect(content).toContain("## User");
  expect(content).toContain("Please run verification");
  expect(content).toContain("### Tool: run_shell");
  expect(content).toContain("## Assistant");
  expect(content).toContain("Verification succeeded cleanly.");

  assertNoErrors();
});

test("extracted NodeEnrollModal generates enroll command on /fleet", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const enrollBodies: Array<Record<string, unknown>> = [];

  await mockCommonAPI(page, (url, method, bodyText) => {
    if (url.pathname === "/api/v1/nodes/enroll-token" && method === "POST") {
      enrollBodies.push(JSON.parse(bodyText || "{}") as Record<string, unknown>);
      return {
        json: {
          token: "w9-enroll-sample-tok",
          expires_at: "2027-01-02T00:00:00Z",
          command: "agf node init --hub https://example.test --token w9-enroll-sample-tok --name gpu-worker-w9",
        },
      };
    }
    return null;
  });

  await page.goto("/fleet");
  await page.getByRole("button", { name: "添加节点" }).first().click();
  const dialog = page.getByRole("dialog", { name: "添加节点" });
  await expect(dialog).toBeVisible();

  await dialog.getByPlaceholder("例如 mac-studio 或 gpu-worker-01").fill("gpu-worker-w9");
  await dialog.getByRole("button", { name: "生成命令" }).click();

  await expect(dialog.getByText(/agf node init.*w9-enroll-sample-tok/)).toBeVisible();
  expect(enrollBodies).toEqual([{ label: "gpu-worker-w9" }]);

  await dialog.getByRole("button", { name: "关闭添加节点弹窗" }).click();
  await expect(dialog).toBeHidden();

  assertNoErrors();
});
