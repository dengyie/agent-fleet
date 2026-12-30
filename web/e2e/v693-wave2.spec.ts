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
  id: "w2-node-1",
  name: "Wave2 Node Alpha",
  status: "online",
  last_seen_at: "2026-12-30T08:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-w2",
    cpu_cores: 8,
    mem_total_bytes: 16e9,
    mem_used_bytes: 4e9,
    disk_total_bytes: 100e9,
    disk_used_bytes: 20e9,
    engines: { agy: true, codex: true, claude_code: true },
    projects: ["agent-fleet"],
    terminal_broker_enabled: true,
    agy_policy: {
      auto_quota_probe: false,
      quota_probe_interval_minutes: 30,
      quota_probe_jitter_seconds: 15,
      max_concurrent_active_slots: 2,
    },
    agy_slots: [
      {
        slot: 1,
        logged_in: true,
        account_hint: "healthy@example.test",
        auth_method: "oauth-personal",
        quota: {
          status: "ok",
          tier_name: "Pro",
          gemini_5h: { remaining_fraction: 0.8 },
        },
      },
      {
        slot: 2,
        logged_in: true,
        account_hint: "blocked@example.test",
        auth_method: "oauth-personal",
        quota: {
          status: "ineligible",
          message: "validation_required",
        },
      },
    ],
    agent_version: "v6.9.3",
  },
};

const baseNode2 = {
  ...baseNode,
  id: "w2-node-2",
  name: "Wave2 Node Beta",
  telemetry: {
    ...baseNode.telemetry,
    hostname: "beta-w2",
    agy_slots: [],
  },
};

const baseSession = {
  id: "w2-sess-1",
  node_id: "w2-node-1",
  source: "web",
  engine: "codex",
  project: "agent-fleet",
  file_search_available: true,
  title: "Wave 2 Session",
  status: "idle",
  capabilities: {
    send: true,
    queue: true,
    steer: true,
    stop: true,
    approve: true,
    diff_review: true,
    read_only: false,
  },
  updated_at: "2026-12-30T08:00:00Z",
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
  extraHandler?: (url: URL, method: string, bodyText: string | null) => { status?: number; json: unknown } | null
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
        body: JSON.stringify({ version: "v6.9.3", commit: "abc", build_date: "2026-12-30" }),
      });
      return;
    }
    if (url.pathname === "/api/v1/nodes") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ nodes: [baseNode, baseNode2] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ sessions: [baseSession] }),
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
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/events`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ events: [] }),
      });
      return;
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/turns`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ turns: [] }),
      });
      return;
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/approvals`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ approvals: [] }),
      });
      return;
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/questions`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ questions: [] }),
      });
      return;
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/comments`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ comments: [] }),
      });
      return;
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/queue`) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/assistant/sessions") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ sessions: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/settings/models") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ models: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/memories") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ memories: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/schedules") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ schedules: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/mcp/connectors") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ connectors: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/api-keys") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ api_keys: [] }),
      });
      return;
    }
    if (url.pathname === "/api/v1/settings/notifications") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          notifications: {
            telegram_bot_token: "",
            telegram_chat_id: "",
            webhook_url: "",
            notify_on_incident: true,
            notify_on_resolve: true,
            notify_on_node_offline: true,
          },
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/settings/komari") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ komari: { enabled: false, base_url: "", api_token: "" } }),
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

test("terminal pane maximize/restore and resize handle preserve active terminal", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  await mockCommonAPI(page, (url) => {
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/terminals`) {
      return {
        json: {
          terminals: [
            {
              terminal_id: "term-w2-1",
              session_id: baseSession.id,
              cwd_label: "agent-fleet-w2",
              shell: "/bin/bash",
              cols: 80,
              rows: 24,
              status: "running",
            },
          ],
        },
      };
    }
    if (url.pathname === "/api/v1/terminals/term-w2-1/snapshot") {
      return {
        json: {
          terminal_id: "term-w2-1",
          seq: 1,
          data_b64: Buffer.from("wave2-shell$ ").toString("base64"),
          cols: 80,
          rows: 24,
          status: "running",
        },
      };
    }
    return null;
  });

  await page.goto(`/workspace?session=${baseSession.id}`);
  await page.getByRole("button", { name: "终端" }).click();

  const handle = page.getByRole("separator", { name: "调整终端高度" });
  await expect(handle).toBeVisible();
  await expect(page.getByText("agent-fleet-w2")).toBeVisible();

  await page.getByRole("button", { name: "展开" }).click();
  await expect(page.getByRole("button", { name: "还原" })).toBeVisible();
  await expect(page.getByText("agent-fleet-w2")).toBeVisible();

  await page.getByRole("button", { name: "还原" }).click();
  await expect(page.getByRole("button", { name: "展开" })).toBeVisible();

  const box = await handle.boundingBox();
  expect(box).not.toBeNull();
  if (box) {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2, box.y - 80);
    await page.mouse.up();
  }
  await expect(page.getByText("agent-fleet-w2")).toBeVisible();
  assertClean();
});

test("diff line click pre-fills review comment and git selective commit sends subset", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  let commitPayload: { message?: string; files?: string[] } | null = null;

  await mockCommonAPI(page, (url, method, bodyText) => {
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/turns`) {
      return {
        json: {
          turns: [
            {
              id: "turn-w2-1",
              session_id: baseSession.id,
              turn_index: 1,
              prompt: "update files",
              status: "completed",
              diff_patch:
                "diff --git a/src/alpha.ts b/src/alpha.ts\n--- a/src/alpha.ts\n+++ b/src/alpha.ts\n@@ -1,2 +1,2 @@\n const header = 0;\n-const a = 1;\n+const a = 2;\n",
              diff_stat: [{ path: "src/alpha.ts", additions: 1, deletions: 1 }],
              created_at: "2026-12-30T08:00:00Z",
            },
          ],
        },
      };
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/git/status`) {
      return {
        json: {
          is_git_repo: true,
          branch: "main",
          head_sha: "abcdef1234567890",
          branches: ["main"],
          remote_names: ["origin"],
          staged: [],
          unstaged: [
            { path: "src/alpha.ts", status: "M" },
            { path: "src/beta.ts", status: "M" },
          ],
          untracked: [],
          safety_backups: [],
          recent_commits: [],
        },
      };
    }
    if (url.pathname === `/api/v1/sessions/${baseSession.id}/git/commit` && method === "POST") {
      commitPayload = bodyText ? JSON.parse(bodyText) : null;
      return {
        json: {
          sha: "1234567890abcdef",
          short_sha: "1234567",
          branch: "main",
          message: commitPayload?.message ?? "",
        },
      };
    }
    return null;
  });

  await page.goto(`/workspace?session=${baseSession.id}`);
  await page.getByRole("button", { name: /Diff/i }).first().click();

  // Click an added diff line (row 3 in DiffViewer since parseUnifiedDiff keeps the @@ line as context row 1).
  await page.getByText("const a = 2;").click();
  await expect(page.getByLabel("批注文件路径")).toHaveValue("src/alpha.ts");
  await expect(page.getByLabel("批注行号")).toHaveValue("3");

  // Switch to Git tab and select only src/alpha.ts.
  await page.getByRole("tab", { name: "Git 工作台" }).click();
  await page.locator("label", { hasText: "src/alpha.ts" }).locator('input[type="checkbox"]').check();
  await page.getByLabel("Commit Message").fill("feat: selective alpha");
  await page.getByRole("button", { name: "提交 Commit" }).click();

  await expect.poll(() => commitPayload).not.toBeNull();
  expect(commitPayload).toEqual({
    message: "feat: selective alpha",
    files: ["src/alpha.ts"],
  });
  assertClean();
});

test("workflows DAG step inspector, session link, rename cascade and cycle block", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  const job = {
    id: "wf-w2-1",
    title: "Wave2 DAG Job",
    kind: "dag",
    status: "succeeded",
    execution_state: "succeeded",
    validation_state: "passed",
    acceptance_state: "pending",
    node_id: baseNode.id,
    session_id: baseSession.id,
    created_at: "2026-12-30T08:00:00Z",
    updated_at: "2026-12-30T08:01:00Z",
  };
  const steps = [
    {
      id: "st-1",
      job_id: job.id,
      step_index: 0,
      step_key: "plan",
      name: "Plan Step",
      status: "succeeded",
      node_id: baseNode.id,
      engine: "claude_code",
      prompt: "Create implementation plan",
      output: { summary: "Plan ready" },
      started_at: "2026-12-30T08:00:00Z",
      finished_at: "2026-12-30T08:00:10Z",
    },
    {
      id: "st-2",
      job_id: job.id,
      step_index: 1,
      step_key: "build",
      name: "Build Step",
      status: "succeeded",
      node_id: baseNode.id,
      engine: "codex",
      prompt: "Run build",
      depends_on: ["plan"],
      started_at: "2026-12-30T08:00:10Z",
      finished_at: "2026-12-30T08:00:30Z",
    },
  ];

  await mockCommonAPI(page, (url) => {
    if (url.pathname === "/api/v1/workflows") {
      return { json: { jobs: [job] } };
    }
    if (url.pathname === `/api/v1/workflows/${job.id}`) {
      return { json: { job, steps, artifacts: [] } };
    }
    if (url.pathname === `/api/v1/workflows/${job.id}/logs`) {
      return { json: { logs: [] } };
    }
    if (url.pathname === "/api/v1/artifacts") {
      return { json: { artifacts: [] } };
    }
    return null;
  });

  await page.goto("/workflows");
  await expect(page.getByRole("link", { name: "前往关联会话" })).toHaveAttribute(
    "href",
    `/workspace?session=${encodeURIComponent(baseSession.id)}`
  );

  // Clicking a DAG step opens the Step Inspector region.
  await page.getByRole("button", { name: /plan · Plan Step/i }).click();
  const inspector = page.getByRole("region", { name: "步骤详情" });
  await expect(inspector).toBeVisible();
  await expect(inspector).toContainText("Create implementation plan");
  await expect(inspector).toContainText("Plan ready");

  // Open CreateWorkflowModal -> DAG tab -> rename step_key -> check cascade -> introduce cycle.
  await page.getByRole("button", { name: "新建" }).first().click();
  await page.getByRole("tab", { name: /自定义 DAG/i }).click();
  const dialog = page.getByRole("dialog", { name: "新建协作流" });
  await dialog.getByPlaceholder("例如：实现用户权限中间件并补全测试").fill("Cycle Check Job");

  const keyInputs = dialog.locator('input[placeholder="如 build / review / test"]');
  await keyInputs.nth(0).fill("design");
  // Downstream chip should now reflect cascaded key "design".
  await expect(dialog.getByRole("button", { name: "design", exact: true })).toHaveAttribute("aria-pressed", "true");

  // Make step 1 depend on step 2 (implement) -> cycle design <-> implement.
  await dialog.getByRole("button", { name: "implement", exact: true }).first().click();
  const promptAreas = dialog.locator('textarea[placeholder*="输入该步骤执行的具体任务说明"]');
  await promptAreas.nth(0).fill("step one");
  await promptAreas.nth(1).fill("step two");

  await dialog.getByRole("button", { name: "创建并启动" }).click();
  await expect(dialog).toContainText("DAG 步骤依赖存在环路，请检查 depends_on 配置");
  assertClean();
});

test("command palette searches backend transcripts and shows settings tab shortcuts", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  let searchCalledWith: string | null = null;

  await mockCommonAPI(page, (url) => {
    if (url.pathname === "/api/v1/sessions/search") {
      searchCalledWith = url.searchParams.get("q");
      return {
        json: {
          events: [
            {
              event_id: "ev-fts-1",
              session_id: "fts-sess-99",
              seq: 1,
              kind: "assistant_message",
              payload: { text: "Matched unique keyword xyzzy inside transcript" },
              emitted_at: "2026-12-30T08:00:00Z",
            },
          ],
          sessions: [
            {
              ...baseSession,
              id: "fts-sess-99",
              title: "FTS Matched Session",
            },
          ],
        },
      };
    }
    return null;
  });

  await page.goto("/fleet");
  await expect(page.getByText("Wave2 Node Alpha").first()).toBeVisible();
  await page.keyboard.press("Control+k");

  const dialog = page.getByRole("dialog", { name: "Command palette" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText("设置 · 模型源")).toBeVisible();

  await dialog.locator("input").fill("xyzzy");
  await expect.poll(() => searchCalledWith).toBe("xyzzy");
  await expect(dialog.getByText("全文检索结果")).toBeVisible();
  await expect(dialog.getByText("FTS Matched Session")).toBeVisible();
  assertClean();
});

test("AGY filters and logout/upgrade confirm dialogs guard mutations", async ({ page }) => {
  const assertClean = attachErrorGuards(page);
  let logoutCalls = 0;
  let upgradeCalls = 0;

  await mockCommonAPI(page, (url, method) => {
    if (url.pathname === `/api/v1/nodes/${baseNode.id}/agy/logout` && method === "POST") {
      logoutCalls += 1;
      return { json: { ok: true, command_id: "cmd-logout-1" } };
    }
    if (url.pathname === `/api/v1/nodes/${baseNode.id}/upgrade` && method === "POST") {
      upgradeCalls += 1;
      return {
        json: {
          ok: true,
          command_id: "cmd-upg-1",
          dispatched: true,
          target: "v6.9.3",
          manifest_url: "https://example.test/manifest.json",
        },
      };
    }
    return null;
  });

  // Check Fleet ?node= highlight and upgrade ConfirmDialog.
  await page.goto(`/fleet?node=${baseNode2.id}`);
  const highlightedCard = page.locator(`[data-node-id="${baseNode2.id}"]`);
  await expect(highlightedCard).toBeVisible();
  await expect(highlightedCard).toHaveClass(/ring-2/);

  const node1Card = page.locator(`[data-node-id="${baseNode.id}"]`);
  await node1Card.getByRole("button", { name: "升级 agf" }).click();
  expect(upgradeCalls).toBe(0);
  const upgDialog = page.getByRole("dialog", { name: `确认升级节点 ${baseNode.name}` });
  await expect(upgDialog).toBeVisible();
  await upgDialog.getByRole("button", { name: "确认升级" }).click();
  await expect.poll(() => upgradeCalls).toBe(1);

  // Check AGY slot filter and logout ConfirmDialog.
  await page.goto("/settings?tab=agy");
  await expect(page.getByText("healthy@example.test")).toBeVisible();
  await expect(page.getByText("blocked@example.test")).toBeVisible();

  await page.getByRole("group", { name: "槽位状态筛选" }).getByRole("button", { name: "异常" }).click();
  await expect(page.getByText("healthy@example.test")).toBeHidden();
  await expect(page.getByText("blocked@example.test")).toBeVisible();

  await page.getByRole("button", { name: "登出" }).first().click();
  expect(logoutCalls).toBe(0);
  const logoutDialog = page.getByRole("dialog", { name: /确认登出 Slot #2/i });
  await expect(logoutDialog).toBeVisible();
  await logoutDialog.getByRole("button", { name: "确认登出" }).click();
  await expect.poll(() => logoutCalls).toBe(1);
  assertClean();
});
