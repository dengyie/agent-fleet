import { expect, test, type Page } from "@playwright/test";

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

test("StreamMarkdown leaves unlabelled code blocks unhighlighted and highlights js blocks", async ({
  page,
}) => {
  await setupControlledSSE(page);
  const session = {
    id: "w20-md-1",
    node_id: "w20-node-1",
    source: "native_agent",
    engine: "codex",
    project: "agent-fleet",
    file_search_available: true,
    title: "Markdown Perf Test",
    status: "idle",
    capabilities: { send: true, queue: true, steer: true, stop: true, approve: true, diff_review: true, read_only: false },
    updated_at: "2027-01-02T00:00:00Z",
  };

  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/v1/auth/me") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          authenticated: true,
          needs_setup: false,
          user: { id: "u-admin", username: "admin", display_name: "Admin", role: "admin" },
        }),
      });
    }
    if (url.pathname === "/api/v1/nodes") {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ nodes: [] }) });
    }
    if (url.pathname === "/api/v1/sessions") {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [session], total: 1, has_more: false }) });
    }
    if (url.pathname.endsWith("/events")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          events: [
            {
              event_id: "ev-md-1",
              session_id: "w20-md-1",
              seq: 1,
              cursor: "c1",
              kind: "assistant_message",
              payload: {
                text: "```\nconst plain = 123;\n```\n\n```js\nconst typed = 456;\n```",
              },
              emitted_at: "2027-01-02T00:00:00Z",
            },
          ],
          has_more: false,
          live_cursor: "c1",
        }),
      });
    }
    if (url.pathname.endsWith("/approvals")) return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ approvals: [] }) });
    if (url.pathname.endsWith("/questions")) return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ questions: [] }) });
    if (url.pathname.endsWith("/queue")) return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) });
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });

  await page.goto("/workspace?session=w20-md-1");
  const codeBlocks = page.locator("pre code");
  await expect(codeBlocks).toHaveCount(2);
  await expect(codeBlocks.nth(0)).toContainText("const plain = 123;");
  expect(await codeBlocks.nth(0).locator(".token").count()).toBe(0);
  await expect(codeBlocks.nth(1)).toContainText("const typed = 456;");
  expect(await codeBlocks.nth(1).locator(".token").count()).toBeGreaterThan(0);
});

test("SSE session.updated burst coalesces directory invalidations", async ({
  page,
}) => {
  await setupControlledSSE(page);
  let dirRequests = 0;

  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/v1/auth/me") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          authenticated: true,
          needs_setup: false,
          user: { id: "u-admin", username: "admin", display_name: "Admin", role: "admin" },
        }),
      });
    }
    if (url.pathname === "/api/v1/nodes") {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ nodes: [] }) });
    }
    if (url.pathname === "/api/v1/sessions") {
      dirRequests += 1;
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [], has_more: false }) });
    }
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });

  await page.goto("/workspace");
  await expect.poll(() => dirRequests).toBeGreaterThanOrEqual(1);
  const before = dirRequests;

  await page.evaluate(() => {
    const sse = (window as unknown as { __sse?: EventTarget }).__sse;
    for (let i = 0; i < 10; i += 1) {
      sse?.dispatchEvent(
        new MessageEvent("session.updated", {
          data: JSON.stringify({ id: `burst-${i}`, status: "idle" }),
        })
      );
    }
  });
  await page.waitForTimeout(500);
  const delta = dirRequests - before;
  expect(delta).toBeLessThanOrEqual(2);
});
