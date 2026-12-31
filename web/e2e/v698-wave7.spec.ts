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
  id: "w7-node-1",
  name: "Wave7 Node Alpha",
  status: "online",
  last_seen_at: "2027-01-01T00:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w7",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.8",
  },
};

const baseSession = {
  id: "w7-sess-1",
  node_id: "w7-node-1",
  source: "web",
  engine: "codex",
  project: "agent-fleet",
  file_search_available: true,
  use_worktree: true,
  title: "Wave 7 Session",
  status: "idle",
  model: "gpt-4o",
  effort: "high",
  mode: "auto",
  archived: false,
  capabilities: {
    send: true,
    queue: true,
    steer: true,
    stop: true,
    approve: true,
    diff_review: true,
    read_only: false,
  },
  updated_at: "2027-01-01T00:00:00Z",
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
          version: "v6.9.8",
          commit: "wave7",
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
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ sessions: [baseSession], has_more: false, next_cursor: "" }),
      });
      return;
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ session: baseSession }),
      });
      return;
    }
    if (url.pathname.endsWith("/events")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ events: [], has_more: false, next_cursor: "" }),
      });
      return;
    }
    if (url.pathname.endsWith("/approvals") || url.pathname.endsWith("/questions") || url.pathname.endsWith("/queue")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ approvals: [], questions: [], items: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/assistant/sessions") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/assistant/models") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ models: [] }) });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });
}

test.describe("v6.9.8 Wave 7 batch worktree cleanup & decomposition", () => {
  test("1. Batch cleanup defaults cleanup_worktree=true and reports worktree summary", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const payloads: Array<Record<string, unknown>> = [];

    await mockCommonAPI(page, (url, method, bodyText) => {
      if (url.pathname === "/api/v1/sessions/archive-batch" && method === "POST") {
        payloads.push(bodyText ? (JSON.parse(bodyText) as Record<string, unknown>) : {});
        return {
          json: {
            affected: 3,
            worktrees_cleaned: 2,
            worktrees_skipped_dirty: 1,
            worktrees_already_gone: 0,
            worktrees_failed: 0,
          },
        };
      }
      return null;
    });

    await page.goto(`/workspace?session=${baseSession.id}`);
    await page.getByRole("button", { name: "批量清理" }).click();

    const dialog = page.getByRole("dialog", { name: "批量清理空闲会话" });
    await expect(dialog).toBeVisible();
    const checkbox = dialog.getByRole("checkbox");
    await expect(checkbox).toBeChecked();

    await dialog.getByRole("button", { name: /归档 7 天前空闲会话/ }).click();
    await expect.poll(() => payloads.length).toBe(1);
    expect(payloads[0]).toEqual({
      older_than_days: 7,
      archived: true,
      cleanup_worktree: true,
    });
    await expect(
      dialog.getByText("已归档 3 个 7 天前空闲会话（清理 2 个 Worktree，跳过 1 个未提交修改）")
    ).toBeVisible();

    assertNoErrors();
  });

  test("2. Unchecking batch worktree cleanup sends cleanup_worktree=false", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const payloads: Array<Record<string, unknown>> = [];

    await mockCommonAPI(page, (url, method, bodyText) => {
      if (url.pathname === "/api/v1/sessions/archive-batch" && method === "POST") {
        payloads.push(bodyText ? (JSON.parse(bodyText) as Record<string, unknown>) : {});
        return { json: { affected: 1 } };
      }
      return null;
    });

    await page.goto(`/workspace?session=${baseSession.id}`);
    await page.getByRole("button", { name: "批量清理" }).click();

    const dialog = page.getByRole("dialog", { name: "批量清理空闲会话" });
    await dialog.getByRole("checkbox").uncheck();
    await dialog.getByRole("button", { name: /归档 14 天前空闲会话/ }).click();

    await expect.poll(() => payloads.length).toBe(1);
    expect(payloads[0]).toEqual({
      older_than_days: 14,
      archived: true,
      cleanup_worktree: false,
    });

    assertNoErrors();
  });

  test("3. Decomposed MuseTranscriptCard and SessionPendingNotice work cleanly", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page, [
      /Failed to load resource:.*500 \(Internal Server Error\)/,
    ]);
    let failEvents = true;

    await mockCommonAPI(page, (url) => {
      if (url.pathname === "/api/v1/muse/accounts") {
        return {
          json: {
            accounts: [
              {
                id: "muse-w7",
                name: "Wave7 Muse",
                provider: "muse",
                status: "active",
                auto_approve: false,
                base_url: "https://muse.ai",
                updated_at: "2027-01-01T00:00:00Z",
              },
            ],
          },
        };
      }
      if (url.pathname === "/api/v1/muse/accounts/muse-w7/sessions") {
        return {
          json: {
            sessions: [
              {
                session_id: "ms-w7",
                title: "Muse W7 Timeline",
                activity_state: "idle",
                browser: { active: false, status: "idle" },
              },
            ],
          },
        };
      }
      if (url.pathname === "/api/v1/muse/accounts/muse-w7/sessions/ms-w7/messages") {
        const beforeSeq = url.searchParams.get("before_seq");
        if (beforeSeq) {
          return {
            json: {
              messages: [
                { seq: 1, role: "user", text: "Older question" },
              ],
              has_more: false,
            },
          };
        }
        return {
          json: {
            messages: [
              {
                seq: 2,
                role: "assistant",
                text: "Latest Muse reply",
                cards: [{ title: "Deploy Check", status: "ok", summary: "Healthy" }],
              },
            ],
            has_more: true,
            before_seq: 2,
          },
        };
      }
      if (url.pathname === "/api/v1/muse/accounts/muse-w7/approvals") {
        return { json: { approvals: [] } };
      }
      if (url.pathname === `/api/v1/sessions/${baseSession.id}/events`) {
        if (failEvents) {
          return { status: 500, json: { error: "boom", message: "temp events outage" } };
        }
        return {
          json: {
            events: [
              {
                event_id: "ev-w7-1",
                session_id: baseSession.id,
                seq: 1,
                type: "assistant_message",
                payload: { text: "Recovered after retry" },
                timestamp: "2027-01-01T00:00:00Z",
                cursor: "c1",
              },
            ],
            has_more: false,
            next_cursor: "",
          },
        };
      }
      return null;
    });

    // MuseTranscriptCard renders message, card summary, and paginates older messages
    await page.goto("/muse");
    await expect(page.getByText("Latest Muse reply")).toBeVisible();
    await expect(page.getByText("Deploy Check")).toBeVisible();
    await page.getByRole("button", { name: "加载更早消息" }).click();
    await expect(page.getByText("Older question")).toBeVisible();

    // SessionPendingNotice shows history load error alert and recovers on retry
    await page.goto(`/workspace?session=${baseSession.id}`);
    const alert = page.getByRole("alert").filter({ hasText: "对话历史加载失败" });
    await expect(alert).toBeVisible();
    failEvents = false;
    await alert.getByRole("button", { name: "重新加载" }).click();
    await expect(page.getByText("Recovered after retry")).toBeVisible();

    assertNoErrors();
  });
});
