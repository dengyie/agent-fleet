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

async function assertNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(
    () =>
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth
  );
  expect(overflow).toBeLessThanOrEqual(1);
}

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

async function emitSSE(page: Page, name: string, data: object = {}) {
  await page.evaluate(
    ({ name, data }) => {
      (window as unknown as { stream: EventTarget }).stream.dispatchEvent(
        new MessageEvent(name, { data: JSON.stringify(data) })
      );
    },
    { name, data }
  );
}

const baseSession = {
  id: "v68-sess-1",
  node_id: "v68-node-1",
  source: "web",
  engine: "codex",
  project: "agent-fleet",
  work_dir: "agent-fleet",
  file_search_available: true,
  title: "v6.8 Parity Session",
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
  updated_at: "2026-12-12T10:00:00Z",
};

const baseNode = {
  id: "v68-node-1",
  name: "Parity Node Alpha",
  status: "online",
  last_seen_at: "2026-12-12T10:00:00Z",
  telemetry: {
    os: "linux",
    arch: "amd64",
    hostname: "alpha-01",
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
        account_hint: "slot1@example.test",
        auth_method: "oauth-personal",
        has_api_key: false,
        proxy_configured: false,
        last_checked_at: "2026-12-12T10:00:00Z",
      },
    ],
    agent_version: "v6.8.0",
  },
};

test.describe("v6.8 Parity E2E", () => {
  test("1. DiffReviewDrawer Checkpoint Revert & Git Workbench Commit/Push", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    const revertTurnBodies: Record<string, unknown>[] = [];
    const commitBodies: Record<string, unknown>[] = [];
    const pushBodies: Record<string, unknown>[] = [];
    const revertRefBodies: Record<string, unknown>[] = [];

    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      const path = url.pathname;

      if (path === "/api/v1/auth/me") {
        return route.fulfill({
          json: {
            authenticated: true,
            user: {
              id: "u1",
              username: "admin",
              display_name: "Admin",
              role: "admin",
            },
          },
        });
      }
      if (path === "/api/v1/nodes") {
        return route.fulfill({ json: { nodes: [baseNode] } });
      }
      if (path === "/api/v1/sessions") {
        return route.fulfill({
          json: { sessions: [baseSession], has_more: false, next_cursor: "" },
        });
      }
      if (path === `/api/v1/sessions/${baseSession.id}`) {
        return route.fulfill({ json: { session: baseSession } });
      }
      if (path.endsWith("/events")) {
        return route.fulfill({ json: { events: [], has_more: false } });
      }
      if (path.endsWith("/approvals")) {
        return route.fulfill({ json: { approvals: [] } });
      }
      if (path.endsWith("/questions")) {
        return route.fulfill({ json: { questions: [] } });
      }
      if (path.endsWith("/queue")) {
        return route.fulfill({ json: { items: [] } });
      }
      if (path.endsWith("/comments")) {
        return route.fulfill({ json: { comments: [] } });
      }
      if (path === `/api/v1/sessions/${baseSession.id}/turns`) {
        return route.fulfill({
          json: {
            turns: [
              {
                id: "turn-ckpt-1",
                session_id: baseSession.id,
                turn_index: 1,
                status: "succeeded",
                summary: "Implement v6.8 feature",
                tokens_in: 500,
                tokens_out: 200,
                cost_usd: 0.01,
                capture_state: "complete",
                checkpoint_ref: "refs/agf/checkpoints/turn-1",
                checkpoint_tree: "abc1234",
                checkpoint_state: "saved",
                created_at: "2026-12-12T10:00:00Z",
              },
            ],
          },
        });
      }
      if (
        path ===
        `/api/v1/sessions/${baseSession.id}/turns/turn-ckpt-1/revert`
      ) {
        revertTurnBodies.push(req.postDataJSON() as Record<string, unknown>);
        return route.fulfill({
          json: {
            reverted_to_ref: "refs/agf/checkpoints/turn-1",
            safety_backup_ref: "refs/agf/safety-backups/backup-20261212",
            restored_count: 3,
          },
        });
      }
      if (path === `/api/v1/sessions/${baseSession.id}/git/status`) {
        return route.fulfill({
          json: {
            is_git_repo: true,
            branch: "main",
            head_sha: "1234567890abcdef",
            detached: false,
            ahead: 1,
            behind: 0,
            staged: [{ path: "src/app.ts", status: "M" }],
            unstaged: [{ path: "README.md", status: "M" }],
            untracked: ["notes.txt"],
            branches: ["main", "feat/v68"],
            remote_names: ["origin"],
            safety_backups: [
              {
                ref: "refs/agf/safety-backups/backup-20261212",
                short_commit: "1234567",
                created_at: "2026-12-12T10:00:00Z",
              },
            ],
            recent_commits: [
              {
                sha: "1234567890abcdef",
                short_sha: "1234567",
                subject: "feat: parity baseline",
                author: "Admin",
                committed_at: "2026-12-12T09:50:00Z",
              },
            ],
          },
        });
      }
      if (path === `/api/v1/sessions/${baseSession.id}/git/commit`) {
        commitBodies.push(req.postDataJSON() as Record<string, unknown>);
        return route.fulfill({
          json: {
            commit_sha: "fedcba0987654321",
            short_sha: "fedcba0",
            branch: "main",
            message: String(commitBodies[0].message || ""),
          },
        });
      }
      if (path === `/api/v1/sessions/${baseSession.id}/git/push`) {
        pushBodies.push(req.postDataJSON() as Record<string, unknown>);
        return route.fulfill({
          json: {
            remote: "origin",
            branch: "main",
            output: "Everything up-to-date",
          },
        });
      }
      if (path === `/api/v1/sessions/${baseSession.id}/git/revert-ref`) {
        revertRefBodies.push(req.postDataJSON() as Record<string, unknown>);
        return route.fulfill({
          json: {
            reverted_to_ref: "refs/agf/safety-backups/backup-20261212",
            safety_backup_ref: "refs/agf/safety-backups/backup-20261212-2",
            restored_count: 2,
          },
        });
      }
      return route.fulfill({ json: {} });
    });

    await page.goto(`/workspace?session=${baseSession.id}`);
    await page.getByRole("button", { name: "Diff & 评审" }).first().click();

    const drawer = page.getByRole("complementary", { name: "Diff 与代码评审" });
    await expect(drawer).toBeVisible();
    await expect(
      drawer.getByText("Checkpoint: refs/agf/checkpoints/turn-1")
    ).toBeVisible();

    await drawer.getByRole("button", { name: "回滚到此轮" }).click();
    const revertDialog = page.getByRole("dialog", {
      name: "确认回滚到此轮 Checkpoint",
    });
    await expect(revertDialog).toBeVisible();
    await expect(revertDialog).toContainText("安全备份引用");
    await revertDialog.getByRole("button", { name: "确认回滚" }).click();

    await expect.poll(() => revertTurnBodies.length).toBe(1);
    expect(revertTurnBodies[0]).toEqual({ confirm_revert: true });
    await expect(
      drawer.getByText(/refs\/agf\/safety-backups\/backup-20261212/)
    ).toBeVisible();

    // Switch to Git Workbench tab
    await drawer.getByRole("tab", { name: "Git 工作台" }).click();
    await expect(drawer.getByText("main", { exact: true }).first()).toBeVisible();
    await expect(drawer.getByText("1234567", { exact: true }).first()).toBeVisible();
    await expect(drawer.getByText("[staged] src/app.ts")).toBeVisible();

    // Commit
    await drawer.getByPlaceholder("输入 Commit Message...").fill("chore: save work");
    await drawer.getByRole("button", { name: "提交 Commit" }).click();
    await expect.poll(() => commitBodies.length).toBe(1);
    expect(commitBodies[0]).toEqual({ message: "chore: save work" });
    await expect(drawer.getByText(/已提交 fedcba0 至 main/)).toBeVisible();

    // Push gated by ConfirmDialog
    await drawer.getByRole("button", { name: "推送 Push" }).click();
    const pushDialog = page.getByRole("dialog", { name: "确认推送到远程仓库" });
    await expect(pushDialog).toBeVisible();
    await expect(pushDialog).toContainText("origin/main");
    await pushDialog.getByRole("button", { name: "确认推送" }).click();

    await expect.poll(() => pushBodies.length).toBe(1);
    expect(pushBodies[0]).toMatchObject({
      remote: "origin",
      branch: "main",
      expected_branch: "main",
      confirm_push: true,
    });

    // Safety backup restore gated by ConfirmDialog
    await drawer.getByRole("button", { name: "恢复此备份" }).first().click();
    const backupDialog = page.getByRole("dialog", {
      name: "确认恢复安全备份快照",
    });
    await expect(backupDialog).toBeVisible();
    await backupDialog.getByRole("button", { name: "确认恢复" }).click();
    await expect.poll(() => revertRefBodies.length).toBe(1);
    expect(revertRefBodies[0]).toEqual({
      target_ref: "refs/agf/safety-backups/backup-20261212",
      confirm_revert: true,
    });

    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });

  test("2. AGYControlMatrix Policy Bar & Slot Auth/Proxy Modal (write-only API key)", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    const policyPayloads: Record<string, unknown>[] = [];
    const slotConfigPayloads: Record<string, unknown>[] = [];
    let currentNode = structuredClone(baseNode);

    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      const path = url.pathname;

      if (path === "/api/v1/auth/me") {
        return route.fulfill({
          json: {
            authenticated: true,
            user: {
              id: "u1",
              username: "admin",
              display_name: "Admin",
              role: "admin",
            },
          },
        });
      }
      if (path === "/api/v1/sessions") {
        return route.fulfill({
          json: { sessions: [], has_more: false, next_cursor: "" },
        });
      }
      if (path === "/api/v1/assistant/sessions") {
        return route.fulfill({ json: { sessions: [] } });
      }
      if (path === "/api/v1/system/info") {
        return route.fulfill({
          json: {
            version: "v6.8.0",
            commit: "test",
            cache_stats: { event_count: 0, session_count: 0, db_bytes: 0 },
            cache_policy: {
              retention_days: 30,
              max_events_per_session: 5000,
              max_bytes: 1073741824,
            },
          },
        });
      }
      if (path === "/api/v1/nodes") {
        return route.fulfill({ json: { nodes: [currentNode] } });
      }
      if (path === `/api/v1/nodes/${baseNode.id}/agy/policy`) {
        const body = req.postDataJSON() as Record<string, unknown>;
        policyPayloads.push(body);
        currentNode.telemetry.agy_policy = {
          ...currentNode.telemetry.agy_policy,
          auto_quota_probe: Boolean(body.auto_quota_probe),
          max_concurrent_active_slots: Number(body.max_concurrent_active_slots),
        };
        return route.fulfill({
          json: { command_id: "cmd-pol-1", status: "dispatched" },
        });
      }
      if (path === `/api/v1/nodes/${baseNode.id}/agy/slot-config`) {
        const body = req.postDataJSON() as Record<string, unknown>;
        slotConfigPayloads.push(body);
        currentNode.telemetry.agy_slots[0] = {
          ...currentNode.telemetry.agy_slots[0],
          auth_method: String(body.auth_method || "gemini-api-key"),
          has_api_key: Boolean(body.api_key) && !body.clear_api_key,
          proxy_configured: Boolean(body.proxy_url) && !body.clear_proxy,
          proxy_redacted: body.proxy_url ? "http://127.0.0.1:7890" : "",
        } as (typeof currentNode.telemetry.agy_slots)[0];
        return route.fulfill({
          json: { command_id: "cmd-slot-1", status: "dispatched" },
        });
      }
      return route.fulfill({ json: {} });
    });

    await page.goto("/settings?tab=agy");
    await expect(page.getByText("防风控与探测策略")).toBeVisible();

    const autoProbeSwitch = page.getByRole("switch", {
      name: "后台自动探测额度",
    });
    await expect(autoProbeSwitch).toHaveAttribute("aria-checked", "false");
    await autoProbeSwitch.click();
    await expect(autoProbeSwitch).toHaveAttribute("aria-checked", "true");

    await page.getByLabel("同时活跃槽位上限").fill("4");
    await page.getByRole("button", { name: "保存策略" }).click();

    await expect.poll(() => policyPayloads.length).toBe(1);
    expect(policyPayloads[0]).toEqual({
      auto_quota_probe: true,
      max_concurrent_active_slots: 4,
    });

    // Open Slot #1 Auth & Proxy modal
    await page.getByRole("button", { name: "认证与代理" }).first().click();
    const modal = page.getByRole("dialog", {
      name: "AGY 槽位认证与代理配置",
    });
    await expect(modal).toBeVisible();

    await modal.getByLabel("认证方式").selectOption("gemini-api-key");
    const secretKey = "AIzaSy-secret-never-echo-key";
    await modal
      .getByPlaceholder("输入 Gemini / Platform API Key")
      .fill(secretKey);
    await modal
      .getByPlaceholder("http://127.0.0.1:7890")
      .fill("http://127.0.0.1:7890");
    await modal.getByRole("button", { name: "保存配置" }).click();

    await expect.poll(() => slotConfigPayloads.length).toBe(1);
    expect(slotConfigPayloads[0]).toMatchObject({
      slot: 1,
      auth_method: "gemini-api-key",
      api_key: secretKey,
      proxy_url: "http://127.0.0.1:7890",
    });

    await expect(modal).toBeHidden();
    await expect(page.getByText("API Key 已配置")).toBeVisible();
    await expect(page.getByText("gemini-api-key")).toBeVisible();
    await expect(page.getByText("http://127.0.0.1:7890")).toBeVisible();
    // Raw API key must NEVER appear in the DOM
    await expect(page.getByText(secretKey)).toHaveCount(0);

    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });

  test("3. SettingsPage Usage Tab renders truthful Multi-Engine Quota Board (light & dark)", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    await page.route("**/api/v1/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/v1/auth/me") {
        return route.fulfill({
          json: {
            authenticated: true,
            user: {
              id: "u1",
              username: "admin",
              display_name: "Admin",
              role: "admin",
            },
          },
        });
      }
      if (path === "/api/v1/sessions") {
        return route.fulfill({
          json: { sessions: [], has_more: false, next_cursor: "" },
        });
      }
      if (path === "/api/v1/assistant/sessions") {
        return route.fulfill({ json: { sessions: [] } });
      }
      if (path === "/api/v1/nodes") {
        return route.fulfill({ json: { nodes: [] } });
      }
      if (path === "/api/v1/system/info") {
        return route.fulfill({
          json: {
            version: "v6.8.0",
            commit: "test",
            cache_stats: { event_count: 0, session_count: 0, db_bytes: 0 },
            cache_policy: {
              retention_days: 30,
              max_events_per_session: 5000,
              max_bytes: 1073741824,
            },
          },
        });
      }
      if (path === "/api/v1/usage/summary") {
        return route.fulfill({
          json: {
            summary: {
              days: 30,
              total_requests: 42,
              total_tokens_in: 12000,
              total_tokens_out: 4500,
              total_cost_usd: 1.25,
              by_date: [],
              by_node: [],
              by_provider: [],
              by_model: [],
            },
            node_engine_quotas: [
              {
                node_id: "v68-node-1",
                node_name: "Parity Node Alpha",
                status: "online",
                engine_quotas: {
                  agy: {
                    engine: "agy",
                    source: "agy_usage_cli",
                    status: "ok",
                    account_hint: "slot1@example.test",
                    primary_window: {
                      label: "5h Window",
                      remaining_pct: 82,
                      used_pct: 18,
                    },
                    secondary_window: {
                      label: "Weekly Window",
                      remaining_pct: 64,
                      used_pct: 36,
                    },
                    updated_at: "2026-12-12T10:00:00Z",
                  },
                  codex: {
                    engine: "codex",
                    source: "codex_local_jsonl",
                    status: "ok",
                    primary_window: {
                      label: "Codex 5h Rate Limit",
                      remaining_pct: 55,
                      used_pct: 45,
                    },
                    tokens_24h: 18500,
                    tokens_7d: 94200,
                    requests_24h: 14,
                    requests_7d: 71,
                    updated_at: "2026-12-12T10:00:00Z",
                  },
                  claude_code: {
                    engine: "claude_code",
                    source: "claude_local_jsonl",
                    status: "ok",
                    tokens_24h: 22000,
                    tokens_7d: 140000,
                    requests_24h: 19,
                    requests_7d: 105,
                    cost_7d_usd: 4.56,
                    updated_at: "2026-12-12T10:00:00Z",
                  },
                },
              },
            ],
          },
        });
      }
      return route.fulfill({ json: {} });
    });

    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/settings?tab=usage");

    const board = page.getByRole("region", {
      name: "多引擎本地限额与用量概览",
    });
    await expect(board).toBeVisible();
    await expect(board.getByText("agy_usage_cli")).toBeVisible();
    await expect(board.getByText("codex_local_jsonl")).toBeVisible();
    await expect(board.getByText("claude_local_jsonl")).toBeVisible();

    await expect(board.getByText("剩余 82%")).toBeVisible();
    await expect(board.getByText("剩余 64%")).toBeVisible();
    await expect(board.getByText("剩余 55%")).toBeVisible();
    // Codex secondary window was null -> truthful label
    await expect(board.getByText("暂未观测")).toBeVisible();
    // Claude Code truthful counters & cost
    await expect(board.getByText("140.0K")).toBeVisible();
    await expect(board.getByText("$4.56")).toBeVisible();

    await assertNoHorizontalOverflow(page);

    // Verify dark mode renders cleanly without errors or overflow
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(board).toBeVisible();
    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });

  test("4. SessionPane lazy xterm terminal chunk isolation, open, SSE output, input & close", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    const loadedScripts: string[] = [];
    page.on("response", (res) => {
      const url = res.url();
      if (url.endsWith(".js") || url.includes("/assets/")) {
        loadedScripts.push(url);
      }
    });

    let authenticated = false;
    const inputPayloads: Record<string, unknown>[] = [];
    let closedTerminalId: string | null = null;

    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      const path = url.pathname;

      if (path === "/api/v1/auth/me") {
        return route.fulfill({
          json: authenticated
            ? {
                authenticated: true,
                user: {
                  id: "u1",
                  username: "admin",
                  display_name: "Admin",
                  role: "admin",
                },
              }
            : { authenticated: false, needs_setup: false },
        });
      }
      if (path === "/api/v1/nodes") {
        return route.fulfill({ json: { nodes: [baseNode] } });
      }
      if (path === "/api/v1/sessions") {
        return route.fulfill({
          json: { sessions: [baseSession], has_more: false, next_cursor: "" },
        });
      }
      if (path === `/api/v1/sessions/${baseSession.id}`) {
        return route.fulfill({ json: { session: baseSession } });
      }
      if (path.endsWith("/events")) {
        return route.fulfill({ json: { events: [], has_more: false } });
      }
      if (path.endsWith("/approvals")) {
        return route.fulfill({ json: { approvals: [] } });
      }
      if (path.endsWith("/questions")) {
        return route.fulfill({ json: { questions: [] } });
      }
      if (path.endsWith("/queue")) {
        return route.fulfill({ json: { items: [] } });
      }
      if (path === `/api/v1/sessions/${baseSession.id}/terminals`) {
        if (req.method() === "POST") {
          return route.fulfill({
            json: {
              terminal_id: "term-v68-1",
              node_id: baseNode.id,
              session_id: baseSession.id,
              cwd_label: "agent-fleet",
              cols: 80,
              rows: 24,
              shell: "bash",
              pty_mode: "pty",
            },
          });
        }
        return route.fulfill({ json: { terminals: [] } });
      }
      if (path === "/api/v1/terminals/term-v68-1/snapshot") {
        return route.fulfill({
          json: {
            terminal_id: "term-v68-1",
            session_id: baseSession.id,
            data_b64: "",
            seq: 0,
            cols: 80,
            rows: 24,
            running: true,
          },
        });
      }
      if (path === "/api/v1/terminals/term-v68-1/input") {
        inputPayloads.push(req.postDataJSON() as Record<string, unknown>);
        return route.fulfill({ json: { ok: true } });
      }
      if (path === "/api/v1/terminals/term-v68-1/resize") {
        return route.fulfill({ json: { ok: true, cols: 80, rows: 24 } });
      }
      if (path === "/api/v1/terminals/term-v68-1" && req.method() === "DELETE") {
        closedTerminalId = "term-v68-1";
        return route.fulfill({ json: { ok: true } });
      }
      return route.fulfill({ json: {} });
    });

    // 1. Visit unauthenticated login view -> xterm chunk must NOT be loaded
    await page.goto("/login");
    await expect(
      page.getByRole("heading", { name: "登录 Agent Fleet" })
    ).toBeVisible();
    expect(loadedScripts.some((u) => u.includes("xterm"))).toBe(false);

    // 2. Authenticate and visit workspace -> xterm chunk still NOT loaded before clicking 终端
    authenticated = true;
    await page.goto(`/workspace?session=${baseSession.id}`);
    const termBtn = page.getByRole("button", { name: "终端", exact: true });
    await expect(termBtn).toBeVisible();
    expect(loadedScripts.some((u) => u.includes("xterm"))).toBe(false);

    // 3. Click 终端 -> lazy loads SessionTerminalPane + xterm chunk
    await termBtn.click();
    const termSection = page.getByRole("region", { name: "交互式终端" });
    await expect(termSection).toBeVisible();
    await expect(termSection.getByText("bash")).toBeVisible();
    await expect(termSection.getByText("已连接")).toBeVisible();
    expect(loadedScripts.some((u) => u.includes("xterm"))).toBe(true);

    // 4. Emit mocked SSE terminal.output & verify rendered in xterm or fallback
    const outputB64 = Buffer.from("hello-pty-output\r\n", "utf8").toString(
      "base64"
    );
    await emitSSE(page, "terminal.output", {
      terminal_id: "term-v68-1",
      session_id: baseSession.id,
      node_id: baseNode.id,
      seq: 1,
      data_b64: outputB64,
    });

    await expect(termSection).toContainText("hello-pty-output");

    // 5. Type keyboard input -> triggers POST /api/v1/terminals/term-v68-1/input
    const helperTextarea = termSection.locator(".xterm-helper-textarea");
    if ((await helperTextarea.count()) > 0) {
      await termSection.getByTestId("session-terminal-container").click();
      await page.keyboard.type("ls");
    } else {
      await termSection
        .getByPlaceholder("输入命令并回车发送...")
        .fill("ls");
      await termSection.getByRole("button", { name: "发送" }).click();
    }

    await expect
      .poll(() =>
        inputPayloads
          .map((p) =>
            p.data_b64
              ? Buffer.from(String(p.data_b64), "base64").toString("utf8")
              : String(p.data || "")
          )
          .join("")
      )
      .toContain("ls");

    // 6. Close terminal -> DELETE /api/v1/terminals/term-v68-1
    await termSection.getByRole("button", { name: "关闭终端" }).click();
    await expect.poll(() => closedTerminalId).toBe("term-v68-1");
    await expect(termSection).toBeHidden();

    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });

  test("5. NewSessionModal shows AGY full-access default mode options when engine is agy", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    await page.route("**/api/v1/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/v1/auth/me") {
        return route.fulfill({
          json: {
            authenticated: true,
            user: {
              id: "u1",
              username: "admin",
              display_name: "Admin",
              role: "admin",
            },
          },
        });
      }
      if (path === "/api/v1/nodes") {
        return route.fulfill({ json: { nodes: [baseNode] } });
      }
      if (path === "/api/v1/sessions") {
        return route.fulfill({
          json: { sessions: [baseSession], has_more: false, next_cursor: "" },
        });
      }
      if (path === `/api/v1/sessions/${baseSession.id}`) {
        return route.fulfill({ json: { session: baseSession } });
      }
      if (
        path.endsWith("/events") ||
        path.endsWith("/approvals") ||
        path.endsWith("/questions") ||
        path.endsWith("/queue") ||
        path.endsWith("/comments")
      ) {
        return route.fulfill({
          json: {
            events: [],
            approvals: [],
            questions: [],
            items: [],
            comments: [],
            has_more: false,
          },
        });
      }
      return route.fulfill({ json: {} });
    });

    await page.goto(`/workspace?session=${baseSession.id}`);
    await page.getByRole("button", { name: "新建对话" }).first().click();

    const dialog = page.getByRole("dialog", { name: "新建对话" });
    await expect(dialog).toBeVisible();

    await dialog.getByRole("button", { name: /Antigravity|AGY/i }).click();

    const modeSelect = dialog
      .locator("label", { hasText: "Mode（运行模式）" })
      .locator("..")
      .locator("select");
    await expect(modeSelect).toBeVisible();
    await expect(modeSelect).toHaveValue("");

    const optionTexts = await modeSelect.locator("option").allTextContents();
    expect(optionTexts).toContain("默认（完全权限 full-access）");
    expect(optionTexts).toContain("full-access（完全权限）");
    expect(optionTexts).toContain("approval-required（工具需人工审批）");

    await modeSelect.selectOption("approval-required");
    await expect(modeSelect).toHaveValue("approval-required");

    // Switching back to a non-AGY engine resets runMode to "" and restores standard options.
    await dialog.getByRole("button", { name: /Codex/i }).click();
    await expect(modeSelect).toHaveValue("");
    const nonAgyOptions = await modeSelect.locator("option").allTextContents();
    expect(nonAgyOptions).toEqual(["默认", "code", "plan", "ask", "auto"]);

    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });

  test("6. AGYControlMatrix quarantine badges, appeal link, and Slot 0 explicit refresh payload", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    const refreshPayloads: Record<string, unknown>[] = [];
    const nodeWithQuarantineSlots = structuredClone(baseNode);
    nodeWithQuarantineSlots.telemetry.agy_slots = [
      {
        slot: 0,
        logged_in: true,
        account_hint: "slot0@example.test",
        auth_method: "oauth-personal",
        has_api_key: false,
        proxy_configured: false,
        quota: {
          status: "ok",
          tier_name: "Pro",
          gemini_5h: { pct: 88 },
        },
        last_checked_at: "2026-12-13T10:00:00Z",
      },
      {
        slot: 1,
        logged_in: true,
        account_hint: "tos@example.test",
        auth_method: "oauth-personal",
        has_api_key: false,
        proxy_configured: false,
        quota: {
          status: "ineligible",
          message:
            "Antigravity service is disabled on this Google account (Terms of Service). Submit an appeal or switch slots.",
        },
        last_checked_at: "2026-12-13T10:00:00Z",
      },
      {
        slot: 2,
        logged_in: true,
        account_hint: "verify@example.test",
        auth_method: "oauth-personal",
        has_api_key: false,
        proxy_configured: false,
        quota: {
          status: "ineligible",
          message: "Verify your Google account, then retry this turn.",
        },
        last_checked_at: "2026-12-13T10:00:00Z",
      },
      {
        slot: 3,
        logged_in: true,
        account_hint: "restricted@example.test",
        auth_method: "oauth-personal",
        has_api_key: false,
        proxy_configured: false,
        quota: {
          status: "ineligible",
          message: "Account not eligible",
        },
        last_checked_at: "2026-12-13T10:00:00Z",
      },
    ] as unknown as typeof baseNode.telemetry.agy_slots;

    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;

      if (path === "/api/v1/auth/me") {
        return route.fulfill({
          json: {
            authenticated: true,
            user: {
              id: "u1",
              username: "admin",
              display_name: "Admin",
              role: "admin",
            },
          },
        });
      }
      if (path === "/api/v1/sessions") {
        return route.fulfill({
          json: { sessions: [], has_more: false, next_cursor: "" },
        });
      }
      if (path === "/api/v1/assistant/sessions") {
        return route.fulfill({ json: { sessions: [] } });
      }
      if (path === "/api/v1/system/info") {
        return route.fulfill({
          json: {
            version: "v6.8.7",
            commit: "test",
            cache_stats: { event_count: 0, session_count: 0, db_bytes: 0 },
            cache_policy: {
              retention_days: 30,
              max_events_per_session: 5000,
              max_bytes: 1073741824,
            },
          },
        });
      }
      if (path === "/api/v1/nodes") {
        return route.fulfill({ json: { nodes: [nodeWithQuarantineSlots] } });
      }
      if (path === `/api/v1/nodes/${baseNode.id}/agy/refresh-quota`) {
        refreshPayloads.push(req.postDataJSON() as Record<string, unknown>);
        return route.fulfill({
          json: { command_id: "cmd-refresh-1", status: "dispatched" },
        });
      }
      return route.fulfill({ json: {} });
    });

    await page.goto("/settings?tab=agy");

    const refreshAllBtn = page.getByRole("button", { name: "刷新全部额度" });
    await expect(refreshAllBtn).toHaveAttribute(
      "title",
      "刷新该节点健康账号额度（自动跳过已熔断/封禁槽位）"
    );

    await expect(page.getByText("ToS 封禁")).toBeVisible();
    const appealLink = page.getByRole("link", { name: "前往申诉" });
    await expect(appealLink).toBeVisible();
    await expect(appealLink).toHaveAttribute(
      "href",
      "https://antigravity.google.com/appeal"
    );
    await expect(appealLink).toHaveAttribute(
      "title",
      "Google ToS 申诉审核通常需 48–72 小时，通过后请登出重登"
    );

    await expect(page.getByText("需身份验证")).toBeVisible();
    await expect(page.getByText("验证后点刷新")).toBeVisible();
    await expect(page.getByText("账号受限")).toBeVisible();

    // Clicking Slot #0 refresh must send explicit { slot: 0 } rather than {}.
    await page.locator('button[title="刷新 Slot #0 额度"]').click();
    await expect.poll(() => refreshPayloads.length).toBe(1);
    expect(refreshPayloads[0]).toEqual({ slot: 0 });

    // Clicking Refresh All must omit slot ({}).
    await refreshAllBtn.click();
    await expect.poll(() => refreshPayloads.length).toBe(2);
    expect(refreshPayloads[1]).toEqual({});

    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });
});
