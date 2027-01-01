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

test("pins and unpins a session from SessionSidebar and promotes it to 已置顶 group", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);
  const pinCalls: Array<{ id: string; pinned: boolean }> = [];
  const sessionsState = [
    {
      id: "w13-sess-1",
      node_id: "w13-node-1",
      source: "native_agent",
      engine: "codex",
      project: "agent-fleet",
      title: "Alpha Older",
      status: "idle",
      pinned: false,
      capabilities: { send: true, queue: true, steer: true, stop: true, approve: true, diff_review: true, read_only: false },
      updated_at: "2027-01-01T10:00:00Z",
    },
    {
      id: "w13-sess-2",
      node_id: "w13-node-1",
      source: "native_agent",
      engine: "claude_code",
      project: "agent-fleet",
      title: "Beta Newer",
      status: "idle",
      pinned: false,
      capabilities: { send: true, queue: true, steer: true, stop: true, approve: true, diff_review: true, read_only: false },
      updated_at: "2027-01-02T10:00:00Z",
    },
  ];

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

  await page.route("**/api/v1/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const method = req.method();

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
              id: "w13-node-1",
              name: "Wave13 Node",
              status: "online",
              last_seen_at: "2027-01-02T00:00:00Z",
              telemetry: { os: "linux", arch: "amd64", hostname: "w13", engines: { codex: true, claude_code: true } },
            },
          ],
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/sessions" && method === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ sessions: sessionsState, total: sessionsState.length, has_more: false }),
      });
      return;
    }
    const pinMatch = url.pathname.match(/^\/api\/v1\/sessions\/([^/]+)\/pin$/);
    if (pinMatch && method === "POST") {
      const id = decodeURIComponent(pinMatch[1]);
      const body = JSON.parse(req.postData() || "{}") as { pinned: boolean };
      pinCalls.push({ id, pinned: body.pinned });
      const target = sessionsState.find((s) => s.id === id);
      if (target) target.pinned = body.pinned;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ session: target }),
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

  await page.goto("/?session=w13-sess-1");
  await expect(page.getByText("Alpha Older").first()).toBeVisible();
  await expect(page.getByText("Beta Newer").first()).toBeVisible();

  await page.locator("li", { hasText: "Alpha Older" }).getByRole("button", { name: "置顶会话", exact: true }).click();
  await expect.poll(() => pinCalls.length).toBe(1);
  expect(pinCalls[0]).toEqual({ id: "w13-sess-1", pinned: true });
  await expect(page.getByText("已置顶").first()).toBeVisible();

  await page.locator("li", { hasText: "Alpha Older" }).getByRole("button", { name: "取消置顶", exact: true }).click();
  await expect.poll(() => pinCalls.length).toBe(2);
  expect(pinCalls[1]).toEqual({ id: "w13-sess-1", pinned: false });

  assertNoErrors();
});
