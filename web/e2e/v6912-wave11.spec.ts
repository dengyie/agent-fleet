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
  id: "w11-node-1",
  name: "Wave11 Node Alpha",
  status: "online",
  last_seen_at: "2027-01-01T08:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w11",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.12",
  },
};

const dagJob = {
  id: "w11-job-1",
  title: "Wave 11 DAG",
  kind: "dag",
  status: "succeeded",
  execution_state: "succeeded",
  validation_state: "passed",
  acceptance_state: "accepted",
  created_at: "2027-01-01T07:00:00Z",
  updated_at: "2027-01-01T07:10:00Z",
};

const dagSteps = [
  {
    id: "w11-st-1",
    job_id: "w11-job-1",
    step_index: 0,
    step_key: "plan",
    name: "规划方案",
    node_id: "w11-node-1",
    engine: "claude_code",
    project: "agent-fleet",
    prompt: "Draft the design",
    depends_on: [],
    status: "succeeded",
  },
  {
    id: "w11-st-2",
    job_id: "w11-job-1",
    step_index: 1,
    step_key: "implement",
    name: "开发实现",
    node_id: "w11-node-1",
    engine: "codex",
    project: "agent-fleet",
    prompt: "Implement the feature",
    depends_on: ["plan"],
    status: "succeeded",
  },
];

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
        body: JSON.stringify({ sessions: [], total: 0, has_more: false }),
      });
      return;
    }
    if (url.pathname === "/api/v1/workflows" && method === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ jobs: [dagJob] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/workflows/w11-job-1" && method === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ job: dagJob, steps: dagSteps }),
      });
      return;
    }
    if (url.pathname === "/api/v1/workflows/w11-job-1/logs") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ logs: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/artifacts") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ artifacts: [] }),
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

test("clones historical DAG workflow into CreateWorkflowModal and submits edited copy", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const postedWorkflows: Array<Record<string, unknown>> = [];

  await mockCommonAPI(page, (url, method, bodyText) => {
    if (url.pathname === "/api/v1/workflows" && method === "POST") {
      const parsed = JSON.parse(bodyText || "{}") as Record<string, unknown>;
      postedWorkflows.push(parsed);
      return {
        json: {
          job: { ...dagJob, id: "w11-job-2", title: String(parsed.title || "") },
          steps: dagSteps,
        },
      };
    }
    return null;
  });

  await page.goto("/workflows");
  await expect(page.getByRole("button", { name: "克隆工作流任务" })).toBeVisible();
  await page.getByRole("button", { name: "克隆工作流任务" }).click();

  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();

  const titleInput = dialog.locator('input[type="text"]').first();
  await expect(titleInput).toHaveValue("Wave 11 DAG (副本)");
  await expect(dialog.locator("textarea").first()).toHaveValue("Draft the design");

  await titleInput.fill("Wave 11 DAG v2");
  await dialog.getByRole("button", { name: /创建并启动|提交|创建/ }).last().click();

  await expect.poll(() => postedWorkflows.length).toBe(1);
  expect(postedWorkflows[0]).toMatchObject({
    kind: "dag",
    title: "Wave 11 DAG v2",
  });
  const steps = postedWorkflows[0].steps as Array<Record<string, unknown>>;
  expect(steps).toHaveLength(2);
  expect(steps[0]).toMatchObject({ step_key: "plan", prompt: "Draft the design" });
  expect(steps[1]).toMatchObject({
    step_key: "implement",
    prompt: "Implement the feature",
    depends_on: ["plan"],
  });

  assertNoErrors();
});

test("displays live Hub runtime diagnostics in SystemSettingsTab", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);

  await mockCommonAPI(page, (url, method) => {
    if (url.pathname === "/api/v1/system/info" && method === "GET") {
      return {
        json: {
          version: "v6.9.12",
          commit: "wave11",
          build_date: "2027-01-02",
          cache_stats: {
            event_count: 1200,
            session_count: 14,
            db_bytes: 2097152,
          },
          cache_policy: {
            retention_days: 30,
            max_events_per_session: 5000,
            max_bytes: 268435456,
          },
          runtime: {
            uptime_seconds: 3720,
            goroutines: 42,
            heap_alloc_bytes: 16777216,
            go_version: "go1.24.0",
            online_nodes: 2,
            active_terminals: 3,
            sse_subscribers: 5,
          },
        },
      };
    }
    return null;
  });

  await page.goto("/settings?tab=system");
  await page.getByRole("button", { name: /运行时诊断/ }).click();

  await expect(page.getByText("go1.24.0 · 42 goroutines")).toBeVisible();
  await expect(page.getByText("16 MB")).toBeVisible();
  await expect(page.getByText("2027-01-02")).toBeVisible();
  await expect(page.getByText("1h 2m")).toBeVisible();
  await expect(page.getByText("在线节点 WS 连接")).toBeVisible();
  await expect(page.getByText("SSE 实时订阅数")).toBeVisible();
  await expect(page.getByText("活跃交互终端")).toBeVisible();

  assertNoErrors();
});
