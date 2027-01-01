import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs/promises";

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

const samplePatch = [
  "diff --git a/hello.txt b/hello.txt",
  "index 1111111..2222222 100644",
  "--- a/hello.txt",
  "+++ b/hello.txt",
  "@@ -1 +1,2 @@",
  " hello",
  "+world",
].join("\n");

test("downloads .patch file from DiffReviewDrawer for active turn", async ({
  page,
}) => {
  const assertNoErrors = attachErrorGuards(page);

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
              id: "w17-node-1",
              name: "Wave17 Node",
              status: "online",
              last_seen_at: "2027-01-02T00:00:00Z",
              telemetry: { os: "linux", arch: "amd64", hostname: "w17", engines: { codex: true } },
            },
          ],
        }),
      });
      return;
    }
    const session = {
      id: "w17-sess-1",
      node_id: "w17-node-1",
      source: "native_agent",
      engine: "codex",
      project: "agent-fleet",
      title: "Wave 17 Diff Export",
      status: "idle",
      capabilities: { send: true, queue: true, steer: true, stop: true, approve: true, diff_review: true, read_only: false },
      updated_at: "2027-01-02T00:00:00Z",
    };
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [session], total: 1, has_more: false }) });
      return;
    }
    if (url.pathname === "/api/v1/sessions/w17-sess-1") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ session }) });
      return;
    }
    if (url.pathname === "/api/v1/sessions/w17-sess-1/turns") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          turns: [
            {
              id: "turn-w17-1",
              session_id: "w17-sess-1",
              turn_index: 2,
              status: "completed",
              summary: "Add world line",
              diff_patch: samplePatch,
              diff_stat: [{ path: "hello.txt", additions: 1, deletions: 0 }],
              tokens_in: 100,
              tokens_out: 40,
              cost_usd: 0.01,
              capture_state: "complete",
              created_at: "2027-01-02T00:00:00Z",
            },
          ],
        }),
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

  await page.goto("/?session=w17-sess-1");
  await page.getByRole("button", { name: "Diff & 评审" }).first().click();

  const drawer = page.getByRole("complementary", { name: "Diff 与代码评审" });
  await expect(drawer).toBeVisible();
  await expect(drawer.getByRole("button", { name: "复制补丁内容" })).toBeVisible();

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    drawer.getByRole("button", { name: "下载补丁文件" }).click(),
  ]);

  expect(download.suggestedFilename()).toBe("session-w17-sess-1-turn-2.patch");
  const path = await download.path();
  expect(path).toBeTruthy();
  const content = await fs.readFile(path!, "utf8");
  expect(content).toContain("diff --git a/hello.txt b/hello.txt");
  expect(content).toContain("+world\n");

  assertNoErrors();
});
