import { expect, test, type Page } from "@playwright/test";

function attachErrorGuards(page: Page) {
  const pageErrors: Error[] = [];
  const consoleErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  return () => {
    expect(pageErrors, pageErrors.map((e) => e.message).join("; ")).toEqual([]);
    expect(consoleErrors, consoleErrors.join("; ")).toEqual([]);
  };
}

const nodes = [
  {
    id: "w15-node-1",
    name: "Alpha Online Node",
    status: "online",
    last_seen_at: "2027-01-02T00:00:00Z",
    telemetry: { os: "linux", arch: "amd64", hostname: "alpha-w15", cpu_cores: 8, mem_total_bytes: 16e9, mem_used_bytes: 4e9, disk_total_bytes: 100e9, disk_used_bytes: 20e9, engines: { codex: true }, projects: ["agent-fleet"] },
  },
  {
    id: "w15-node-2",
    name: "Beta Offline Node",
    status: "offline",
    last_seen_at: "2027-01-01T00:00:00Z",
    telemetry: { os: "windows", arch: "amd64", hostname: "beta-w15", cpu_cores: 4, mem_total_bytes: 8e9, mem_used_bytes: 2e9, disk_total_bytes: 100e9, disk_used_bytes: 10e9, engines: { agy: true }, projects: ["docs-site"] },
  },
];

const jobs = [
  {
    id: "wf-alpha-1",
    title: "Deploy Canary Check",
    status: "running",
    execution_state: "running",
    acceptance_state: "pending",
    template: "custom",
    created_at: "2027-01-02T00:00:00Z",
    updated_at: "2027-01-02T00:00:00Z",
  },
  {
    id: "wf-beta-2",
    title: "Nightly Lint Sweep",
    status: "succeeded",
    execution_state: "succeeded",
    acceptance_state: "accepted",
    template: "review",
    created_at: "2027-01-01T00:00:00Z",
    updated_at: "2027-01-01T00:00:00Z",
  },
];

async function mockBaseAPI(page: Page) {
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
    Object.defineProperty(window, "EventSource", { value: ControlledEventSource, configurable: true });
  });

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
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ nodes }) });
      return;
    }
    if (url.pathname === "/api/v1/workflows") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ jobs }) });
      return;
    }
    if (url.pathname.startsWith("/api/v1/workflows/") && url.pathname.endsWith("/logs")) {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ logs: [] }) });
      return;
    }
    if (url.pathname.startsWith("/api/v1/workflows/")) {
      const id = url.pathname.split("/").pop();
      const job = jobs.find((j) => j.id === id) ?? jobs[0];
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ job, steps: [], artifacts: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/artifacts") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ artifacts: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [], total: 0, has_more: false }) });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });
}

test("filters fleet nodes by status pills and search query", async ({ page }) => {
  const assertNoErrors = attachErrorGuards(page);
  await mockBaseAPI(page);
  await page.goto("/fleet");

  await expect(page.locator('[data-node-id="w15-node-1"]')).toBeVisible();
  await expect(page.locator('[data-node-id="w15-node-2"]')).toBeVisible();

  await page.getByRole("button", { name: "离线 (1)" }).click();
  await expect(page.locator('[data-node-id="w15-node-1"]')).toHaveCount(0);
  await expect(page.locator('[data-node-id="w15-node-2"]')).toBeVisible();

  await page.getByRole("button", { name: "重置筛选" }).click();
  await expect(page.locator('[data-node-id="w15-node-1"]')).toBeVisible();

  await page.getByPlaceholder("搜索节点名称、主机名、项目...").fill("alpha-w15");
  await expect(page.locator('[data-node-id="w15-node-1"]')).toBeVisible();
  await expect(page.locator('[data-node-id="w15-node-2"]')).toHaveCount(0);

  assertNoErrors();
});

test("filters workflow jobs by keyword search", async ({ page }) => {
  const assertNoErrors = attachErrorGuards(page);
  await mockBaseAPI(page);
  await page.goto("/workflows");

  await expect(page.getByText("Deploy Canary Check").first()).toBeVisible();
  await expect(page.getByText("Nightly Lint Sweep").first()).toBeVisible();

  const search = page.getByPlaceholder("搜索任务标题、ID 或步骤...");
  await search.fill("Nightly");
  await expect(page.getByText("Nightly Lint Sweep").first()).toBeVisible();
  await expect(page.getByRole("button", { name: /Deploy Canary Check/ })).toHaveCount(0);

  await search.fill("");
  await expect(page.getByRole("button", { name: /Deploy Canary Check/ })).toBeVisible();

  assertNoErrors();
});
