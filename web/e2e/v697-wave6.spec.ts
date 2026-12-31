import { expect, test, type Page } from "@playwright/test";

function attachErrorGuards(page: Page) {
  const pageErrors: Error[] = [];
  const consoleErrors: string[] = [];

  page.on("pageerror", (err) => {
    pageErrors.push(err);
  });
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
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
  id: "w6-node-1",
  name: "Wave6 Node Alpha",
  status: "online",
  last_seen_at: "2026-12-31T08:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w6",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agent_version: "v6.9.7",
    agy_slots: [
      {
        slot: 1,
        status: "logged_in",
        logged_in: true,
        rotation_group: "default",
        auth_method: "oauth-personal",
        has_api_key: false,
        account_hint: "slot1@example.com",
        quota: {
          status: "ok",
          gemini_5h: { pct: 80 },
          gemini_weekly: { pct: 60 },
        },
      },
    ],
    agy_policy: {
      auto_quota_probe: false,
      quota_probe_interval_minutes: 30,
      quota_probe_jitter_seconds: 15,
      max_concurrent_active_slots: 2,
    },
  },
};

const worktreeSession = {
  id: "w6-sess-wt",
  node_id: "w6-node-1",
  source: "web",
  engine: "codex",
  project: "agent-fleet",
  file_search_available: true,
  use_worktree: true,
  title: "Wave 6 Worktree Session",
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
    question: true,
    diff_review: true,
    read_only: false,
  },
  updated_at: "2026-12-31T08:00:00Z",
};

const plainSession = {
  ...worktreeSession,
  id: "w6-sess-plain",
  title: "Wave 6 Plain Session",
  use_worktree: false,
};

const allSessions = [worktreeSession, plainSession];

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
          version: "v6.9.7",
          commit: "wave6",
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
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ sessions: allSessions, has_more: false, next_cursor: "" }),
      });
      return;
    }
    const detailMatch = url.pathname.match(/^\/api\/v1\/sessions\/([^/]+)$/);
    if (detailMatch && method === "GET") {
      const found = allSessions.find((s) => s.id === detailMatch[1]);
      if (found) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ session: found }),
        });
        return;
      }
    }
    if (url.pathname.endsWith("/events")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ events: [], has_more: false, next_cursor: "" }),
      });
      return;
    }
    if (url.pathname.endsWith("/approvals") && url.pathname.startsWith("/api/v1/sessions/")) {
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
    if (url.pathname === "/api/v1/assistant/sessions") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/assistant/models") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ models: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/provider-accounts") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ accounts: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/memories") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ memories: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/schedules") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ schedules: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/mcp/connectors") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ connectors: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/settings/notifications") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          telegram_bot_token: "",
          telegram_chat_id: "",
          webhook_url: "",
          notify_on_incident: true,
          notify_on_resolve: true,
          notify_on_node_offline: true,
          notify_on_approval: true,
          notify_on_workflow: true,
        }),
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

test.describe("v6.9.7 Wave 6 archive workflow & decomposition", () => {
  test("1. Archiving a worktree session opens ArchiveSessionModal and cleans up worktree", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const archiveBodies: Array<Record<string, unknown>> = [];

    await mockCommonAPI(page, (url, method, bodyText) => {
      if (url.pathname === `/api/v1/sessions/${worktreeSession.id}/archive` && method === "POST") {
        archiveBodies.push(bodyText ? (JSON.parse(bodyText) as Record<string, unknown>) : {});
        return {
          json: {
            session: { ...worktreeSession, archived: true },
            worktree_cleanup: { removed: true, branch_deleted: true },
          },
        };
      }
      return null;
    });

    await page.goto(`/workspace?session=${worktreeSession.id}`);
    const wtItem = page.locator("li, button, div").filter({ hasText: worktreeSession.title });
    await expect(page.getByText("worktree", { exact: true }).first()).toBeVisible();
    await expect(wtItem.first()).toBeVisible();

    await page.getByRole("button", { name: "归档", exact: true }).first().click();

    const modal = page.getByRole("dialog", { name: "归档会话并清理 Worktree" });
    await expect(modal).toBeVisible();
    const checkbox = modal.getByRole("checkbox");
    await expect(checkbox).toBeChecked();

    await modal.getByRole("button", { name: "确认归档" }).click();

    await expect.poll(() => archiveBodies.length).toBe(1);
    expect(archiveBodies[0]).toEqual({ archived: true, cleanup_worktree: true });
    await expect(modal).toHaveCount(0);
    await expect(page.getByRole("status").filter({ hasText: "已归档会话并清理托管 Worktree" })).toBeVisible();

    assertNoErrors();
  });

  test("2. Archiving a dirty worktree session transitions to two-step force cleanup", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const archiveBodies: Array<Record<string, unknown>> = [];
    const cleanupBodies: Array<Record<string, unknown>> = [];

    await mockCommonAPI(page, (url, method, bodyText) => {
      if (url.pathname === `/api/v1/sessions/${worktreeSession.id}/archive` && method === "POST") {
        archiveBodies.push(bodyText ? (JSON.parse(bodyText) as Record<string, unknown>) : {});
        return {
          json: {
            session: { ...worktreeSession, archived: true },
            worktree_cleanup: {
              removed: false,
              dirty: true,
              message: "uncommitted edits in main.go",
            },
          },
        };
      }
      if (url.pathname === `/api/v1/sessions/${worktreeSession.id}/worktree/cleanup` && method === "POST") {
        cleanupBodies.push(bodyText ? (JSON.parse(bodyText) as Record<string, unknown>) : {});
        return {
          json: {
            worktree_cleanup: { removed: true, branch_deleted: true },
          },
        };
      }
      return null;
    });

    await page.goto(`/workspace?session=${worktreeSession.id}`);
    await page.getByRole("button", { name: "归档", exact: true }).first().click();

    const firstModal = page.getByRole("dialog", { name: "归档会话并清理 Worktree" });
    await expect(firstModal).toBeVisible();
    await firstModal.getByRole("button", { name: "确认归档" }).click();

    await expect.poll(() => archiveBodies.length).toBe(1);
    const dirtyModal = page.getByRole("dialog", {
      name: "会话已归档，但 Worktree 存在未提交修改",
    });
    await expect(dirtyModal).toBeVisible();
    await expect(dirtyModal).toContainText("uncommitted edits in main.go");

    await dirtyModal.getByRole("button", { name: "强制清理（丢弃修改）" }).click();

    await expect.poll(() => cleanupBodies.length).toBe(1);
    expect(cleanupBodies[0]).toEqual({ force: true });
    await expect(dirtyModal).toHaveCount(0);
    await expect(page.getByRole("status").filter({ hasText: "已归档会话并强制清理托管 Worktree" })).toBeVisible();

    assertNoErrors();
  });

  test("3. Archiving a non-worktree session skips modal and sends archived=true directly", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const archiveBodies: Array<Record<string, unknown>> = [];

    await mockCommonAPI(page, (url, method, bodyText) => {
      if (url.pathname === `/api/v1/sessions/${plainSession.id}/archive` && method === "POST") {
        archiveBodies.push(bodyText ? (JSON.parse(bodyText) as Record<string, unknown>) : {});
        return {
          json: {
            session: { ...plainSession, archived: true },
          },
        };
      }
      return null;
    });

    await page.goto(`/workspace?session=${plainSession.id}`);
    await expect(page.getByRole("heading", { name: plainSession.title })).toBeVisible();
    await page.getByRole("button", { name: "归档", exact: true }).nth(1).click();

    await expect.poll(() => archiveBodies.length).toBe(1);
    expect(archiveBodies[0]).toEqual({ archived: true });
    await expect(page.getByRole("dialog", { name: "归档会话并清理 Worktree" })).toHaveCount(0);

    assertNoErrors();
  });

  test("4. Decomposed AGYSlotRow, SessionInteractionBar, and WorkflowArtifactsSection work cleanly", async ({ page }) => {
    const assertNoErrors = attachErrorGuards(page);
    const approveBodies: Array<Record<string, unknown>> = [];

    const wfJob = {
      id: "wf-w6-1",
      title: "Wave 6 Artifacts Job",
      kind: "custom_dag",
      status: "succeeded",
      execution_state: "succeeded",
      validation_state: "passed",
      acceptance_state: "accepted",
      created_at: "2026-12-31T08:00:00Z",
      updated_at: "2026-12-31T08:01:00Z",
    };
    const wfSteps = [
      {
        id: "st-w6-1",
        job_id: wfJob.id,
        step_index: 0,
        step_key: "build",
        name: "Build Step",
        status: "succeeded",
        node_id: baseNode.id,
        engine: "codex",
        output: {
          changed_files: [
            { path: "report.md", additions: 12, deletions: 0, status: "added" },
          ],
        },
        started_at: "2026-12-31T08:00:00Z",
        finished_at: "2026-12-31T08:00:09Z",
      },
    ];
    const wfArtifacts = [
      {
        id: "art-w6-1",
        job_id: wfJob.id,
        name: "report.md",
        mime_type: "text/markdown",
        size_bytes: 256,
        sha256: "abc123",
        created_at: "2026-12-31T08:00:09Z",
      },
    ];

    await mockCommonAPI(page, (url, method, bodyText) => {
      if (url.pathname === `/api/v1/sessions/${worktreeSession.id}/approvals` && method === "GET") {
        return {
          json: {
            approvals: [
              {
                request_id: "ap-w6-1",
                session_id: worktreeSession.id,
                tool_name: "bash",
                command: "echo safe",
                risk_level: "low",
                summary: "Wave 6 test approval",
              },
            ],
          },
        };
      }
      if (url.pathname === `/api/v1/sessions/${worktreeSession.id}/questions` && method === "GET") {
        return {
          json: {
            questions: [
              {
                request_id: "q-w6-1",
                session_id: worktreeSession.id,
                header: "确认发布范围",
                prompt: "请选择需要验证的目标？",
                options: [
                  { id: "opt-a", label: "前端" },
                  { id: "opt-b", label: "全栈" },
                ],
              },
            ],
          },
        };
      }
      if (url.pathname === `/api/v1/sessions/${worktreeSession.id}/approve` && method === "POST") {
        approveBodies.push(bodyText ? (JSON.parse(bodyText) as Record<string, unknown>) : {});
        return { json: { ok: true } };
      }
      if (url.pathname === "/api/v1/workflows") {
        return { json: { jobs: [wfJob] } };
      }
      if (url.pathname === `/api/v1/workflows/${wfJob.id}`) {
        return { json: { job: wfJob, steps: wfSteps, artifacts: wfArtifacts } };
      }
      if (url.pathname === `/api/v1/workflows/${wfJob.id}/logs`) {
        return { json: { logs: [] } };
      }
      if (url.pathname === "/api/v1/artifacts") {
        return { json: { artifacts: wfArtifacts } };
      }
      if (url.pathname === "/api/v1/artifacts/art-w6-1/preview") {
        return {
          json: {
            artifact: wfArtifacts[0],
            content: "# Wave 6 Report",
            truncated: false,
          },
        };
      }
      return null;
    });

    // AGYSlotRow renders Slot #1 controls and quota bars
    await page.goto("/settings?tab=agy");
    await expect(page.getByText("slot1@example.com")).toBeVisible();
    await expect(page.getByLabel("轮换分组").first()).toHaveValue("default");
    await expect(page.getByRole("button", { name: "认证与代理" }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "网页授权登录" }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "刷新" }).first()).toBeVisible();

    // SessionInteractionBar renders ClarifyQuestionCard and ToolApprovalCard
    await page.goto(`/workspace?session=${worktreeSession.id}`);
    await expect(page.getByText("请选择需要验证的目标？")).toBeVisible();
    await expect(page.getByText("Wave 6 test approval")).toBeVisible();
    await page.getByRole("button", { name: "批准" }).click();
    await expect.poll(() => approveBodies.length).toBe(1);
    expect(approveBodies[0]).toMatchObject({
      request_id: "ap-w6-1",
      approved: true,
    });

    // WorkflowArtifactsSection renders changed file and opens ArtifactCanvas preview
    await page.goto("/workflows");
    await expect(page.getByText("工作流产物 (1)")).toBeVisible();
    await expect(page.getByText("report.md").first()).toBeVisible();
    await page.getByRole("button", { name: "预览" }).click();
    await expect(page.getByRole("heading", { name: "Wave 6 Report" })).toBeVisible();

    assertNoErrors();
  });
});
