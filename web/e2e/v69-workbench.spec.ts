import { expect, test, type Page } from "@playwright/test";

function attachErrorGuards(page: Page) {
  const pageErrors: Error[] = [];
  const consoleErrors: string[] = [];
  const failedResponses: string[] = [];

  page.on("pageerror", (err) => {
    pageErrors.push(err);
  });
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });
  page.on("response", (res) => {
    const url = res.url();
    if (url.includes("/api/") && res.status() >= 400) {
      failedResponses.push(`${res.status()} ${new URL(url).pathname}`);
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
    expect(
      failedResponses,
      `Unexpected API error response(s): ${failedResponses.join("; ")}`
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

const baseNode = {
  id: "v69-node-1",
  name: "Workbench Node Alpha",
  status: "online",
  last_seen_at: "2026-12-16T10:00:00Z",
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
    agent_version: "v6.9.0",
  },
};

function makeSession(overrides: Record<string, unknown> = {}) {
  return {
    id: "v69-sess-1",
    node_id: "v69-node-1",
    source: "native_agent",
    engine: "codex",
    project: "agent-fleet",
    file_search_available: true,
    title: "Session Alpha",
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
    updated_at: "2026-12-16T10:00:00Z",
    ...overrides,
  };
}

async function setupWorkspaceRoutes(
  page: Page,
  sessionsRef: { list: ReturnType<typeof makeSession>[] },
  options?: {
    onFileSearch?: (sessionId: string, q: string | null) => string[];
    onRuntimePatch?: (
      sessionId: string,
      body: Record<string, unknown>
    ) => ReturnType<typeof makeSession>;
  }
) {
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
    if (path === "/api/v1/assistant/sessions") {
      return route.fulfill({ json: { sessions: [] } });
    }
    if (path === "/api/v1/sessions") {
      return route.fulfill({
        json: {
          sessions: sessionsRef.list,
          has_more: false,
          next_cursor: "",
        },
      });
    }

    const sessionMatch = /^\/api\/v1\/sessions\/([^/]+)$/.exec(path);
    if (sessionMatch) {
      const target = sessionsRef.list.find((s) => s.id === sessionMatch[1]);
      return route.fulfill({ json: { session: target ?? sessionsRef.list[0] } });
    }

    const runtimeMatch = /^\/api\/v1\/sessions\/([^/]+)\/runtime$/.exec(path);
    if (runtimeMatch && req.method() === "PATCH") {
      const body = req.postDataJSON() as Record<string, unknown>;
      const updated = options?.onRuntimePatch
        ? options.onRuntimePatch(runtimeMatch[1], body)
        : sessionsRef.list[0];
      return route.fulfill({ json: { session: updated } });
    }

    const filesMatch = /^\/api\/v1\/sessions\/([^/]+)\/files$/.exec(path);
    if (filesMatch) {
      const files = options?.onFileSearch
        ? options.onFileSearch(filesMatch[1], url.searchParams.get("q"))
        : [];
      return route.fulfill({ json: { files, truncated: false } });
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
    return route.fulfill({ json: {} });
  });
}

test.describe("v6.9 Workbench Polish E2E", () => {
  test("1. Retired work_dir contract drives terminal availability and @file autocomplete", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    const sessionWithFiles = makeSession({
      id: "v69-sess-files-on",
      title: "Session With Workspace",
      file_search_available: true,
    });
    const sessionWithoutFiles = makeSession({
      id: "v69-sess-files-off",
      title: "Session Without Workspace",
      file_search_available: false,
    });
    expect("work_dir" in sessionWithFiles).toBe(false);
    expect("work_dir" in sessionWithoutFiles).toBe(false);

    const fileQueries: Array<{ sessionId: string; q: string | null }> = [];
    await setupWorkspaceRoutes(
      page,
      { list: [sessionWithFiles, sessionWithoutFiles] },
      {
        onFileSearch: (sid, q) => {
          fileQueries.push({ sessionId: sid, q });
          return ["web/src/components/workspace/SessionPane.tsx", "web/src/api/types.ts"];
        },
      }
    );

    await page.goto(`/workspace?session=${sessionWithFiles.id}`);
    await expect(
      page.getByRole("heading", { name: "Session With Workspace" })
    ).toBeVisible();

    const terminalBtn = page.getByRole("button", { name: "终端", exact: true });
    await expect(terminalBtn).toBeVisible();
    await expect(terminalBtn).toBeEnabled();
    await expect(terminalBtn).toHaveAttribute("title", "打开交互终端");

    const composer = page.getByPlaceholder(
      "输入指令（支持 / 命令、@ 引用文件，Enter 发送）"
    );
    await composer.fill("@Session");
    const mentionList = page.getByRole("listbox", {
      name: "工作区文件提及补全",
    });
    await expect(mentionList).toBeVisible();
    await expect(
      mentionList.getByText("web/src/components/workspace/SessionPane.tsx")
    ).toBeVisible();
    await expect.poll(() => fileQueries.length).toBeGreaterThan(0);

    await mentionList
      .getByText("web/src/components/workspace/SessionPane.tsx")
      .click();
    await expect(composer).toHaveValue(
      "@web/src/components/workspace/SessionPane.tsx "
    );

    // Switch to session with file_search_available: false
    await page.getByRole("button", { name: /Session Without Workspace/ }).first().click();
    await expect(
      page.getByRole("heading", { name: "Session Without Workspace" })
    ).toBeVisible();

    await expect(terminalBtn).toBeVisible();
    await expect(terminalBtn).toBeDisabled();
    await expect(terminalBtn).toHaveAttribute(
      "title",
      "未绑定节点工作区目录，无法打开终端"
    );

    const priorCount = fileQueries.length;
    await composer.fill("@Session");
    await expect(mentionList).toHaveCount(0);
    expect(fileQueries.length).toBe(priorCount);

    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });

  test("2. Per-session composer draft persistence across switches and /clear", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    const sessionA = makeSession({ id: "v69-draft-a", title: "Draft Session A" });
    const sessionB = makeSession({ id: "v69-draft-b", title: "Draft Session B" });
    await setupWorkspaceRoutes(page, { list: [sessionA, sessionB] });

    await page.goto(`/workspace?session=${sessionA.id}`);
    await expect(page.getByRole("heading", { name: "Draft Session A" })).toBeVisible();

    const composer = page.getByPlaceholder(
      "输入指令（支持 / 命令、@ 引用文件，Enter 发送）"
    );
    await composer.fill("Unsent draft in Session A");
    await expect(page.getByText("草稿已暂存")).toBeVisible();
    expect(
      await page.evaluate(() =>
        sessionStorage.getItem("agf:draft:v1:u1:v69-draft-a")
      )
    ).toBe("Unsent draft in Session A");

    // Switch to Session B -> must start empty without leaking Session A's draft
    await page.getByRole("button", { name: /Draft Session B/ }).first().click();
    await expect(page.getByRole("heading", { name: "Draft Session B" })).toBeVisible();
    await expect(composer).toHaveValue("");
    await expect(page.getByText("草稿已暂存")).toHaveCount(0);
    expect(
      await page.evaluate(() =>
        sessionStorage.getItem("agf:draft:v1:u1:v69-draft-b")
      )
    ).toBeNull();

    await composer.fill("Separate draft in Session B");
    await expect(page.getByText("草稿已暂存")).toBeVisible();

    // Switch back to Session A -> Session A draft restored
    await page.getByRole("button", { name: /Draft Session A/ }).first().click();
    await expect(page.getByRole("heading", { name: "Draft Session A" })).toBeVisible();
    await expect(composer).toHaveValue("Unsent draft in Session A");
    await expect(page.getByText("草稿已暂存")).toBeVisible();

    // Run /clear -> clears composer, badge, and Session A storage key (while keeping B)
    await composer.fill("/clear");
    await expect(
      page.getByRole("listbox", { name: "斜杠命令菜单" })
    ).toBeVisible();
    await composer.press("Enter");
    await expect(composer).toHaveValue("");
    await expect(page.getByText("草稿已暂存")).toHaveCount(0);
    expect(
      await page.evaluate(() =>
        sessionStorage.getItem("agf:draft:v1:u1:v69-draft-a")
      )
    ).toBeNull();
    expect(
      await page.evaluate(() =>
        sessionStorage.getItem("agf:draft:v1:u1:v69-draft-b")
      )
    ).toBe("Separate draft in Session B");

    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });

  test("3. Runtime parameter /mode full-access, options parity, reset & immediate PATCH save", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    const sessionsRef = {
      list: [
        makeSession({
          id: "v69-runtime-sess",
          title: "Runtime Session",
          account_slot: 2,
          rotation_group: "default",
        }),
      ],
    };
    const runtimePatchBodies: Record<string, unknown>[] = [];

    await setupWorkspaceRoutes(page, sessionsRef, {
      onRuntimePatch: (sid, body) => {
        runtimePatchBodies.push(body);
        const updated = {
          ...sessionsRef.list[0],
          id: sid,
          ...(typeof body.model === "string" ? { model: body.model } : {}),
          ...(typeof body.effort === "string" ? { effort: body.effort } : {}),
          ...(typeof body.mode === "string" ? { mode: body.mode } : {}),
        };
        sessionsRef.list[0] = updated;
        return updated;
      },
    });

    await page.goto(`/workspace?session=${sessionsRef.list[0].id}`);
    await expect(page.getByRole("heading", { name: "Runtime Session" })).toBeVisible();

    const composer = page.getByPlaceholder(
      "输入指令（支持 / 命令、@ 引用文件，Enter 发送）"
    );
    await composer.fill("/mode");
    const slashMenu = page.getByRole("listbox", { name: "斜杠命令菜单" });
    await expect(slashMenu).toBeVisible();
    await expect(
      slashMenu.getByRole("button", { name: /\/mode full-access/ })
    ).toBeVisible();
    await slashMenu.getByRole("button", { name: /\/mode full-access/ }).click();

    await expect(composer).toHaveValue("");
    await expect(page.getByText("Mode: full-access")).toBeVisible();
    await expect(page.getByTestId("runtime-override-dot")).toBeVisible();

    // Open runtime panel and verify expanded options + reset + save
    await page.getByRole("button", { name: /运行参数/ }).click();
    const effortSelect = page.getByLabel("Effort 覆盖");
    const modeSelect = page.getByLabel("Mode 覆盖");
    await expect(effortSelect).toBeVisible();
    await expect(modeSelect).toHaveValue("full-access");

    const effortOptions = await effortSelect.locator("option").allTextContents();
    expect(effortOptions).toEqual(["默认", "low", "medium", "high", "xhigh"]);

    const modeOptions = await modeSelect.locator("option").allTextContents();
    expect(modeOptions).toEqual([
      "默认",
      "full-access",
      "auto",
      "confirm",
      "code",
      "plan",
      "ask",
    ]);

    // Verify Reset clears unsaved overrides
    await page.getByRole("button", { name: "重置" }).click();
    await expect(modeSelect).toHaveValue("");
    await expect(page.getByTestId("runtime-override-dot")).toHaveCount(0);

    // Select full-access & xhigh and persist immediately via PATCH /runtime
    await modeSelect.selectOption("full-access");
    await effortSelect.selectOption("xhigh");
    await page.getByRole("button", { name: "保存参数" }).click();

    await expect.poll(() => runtimePatchBodies.length).toBe(1);
    expect(runtimePatchBodies[0]).toEqual({
      mode: "full-access",
      effort: "xhigh",
    });
    expect("account_slot" in runtimePatchBodies[0]).toBe(false);
    expect("rotation_group" in runtimePatchBodies[0]).toBe(false);

    await expect(page.getByText("已保存运行参数")).toBeVisible();
    await expect(page.getByText("Mode: full-access")).toBeVisible();
    await expect(page.getByText("Effort: xhigh")).toBeVisible();

    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });

  test("4. Copy Native ID button copies cleanly with clipboard API and fallback", async ({
    page,
  }) => {
    const assertNoErrors = attachErrorGuards(page);
    await controlledStream(page);

    await page.addInitScript(() => {
      const win = window as unknown as { __copiedTexts?: string[] };
      win.__copiedTexts = [];
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: {
          writeText: async (text: string) => {
            win.__copiedTexts?.push(text);
          },
        },
      });
    });

    const nativeSession = makeSession({
      id: "v69-native-sess",
      source: "native_agent",
      native_id: "nat-conv-v69-8899",
      title: "Native Copy Session",
    });
    await setupWorkspaceRoutes(page, { list: [nativeSession] });

    await page.goto(`/workspace?session=${nativeSession.id}`);
    await expect(
      page.getByRole("heading", { name: "Native Copy Session" })
    ).toBeVisible();
    await expect(page.getByText("本地终端 · 可接管").last()).toBeVisible();

    const copyBtn = page.getByRole("button", { name: "复制原生会话 ID" });
    await expect(copyBtn).toBeVisible();
    await copyBtn.click();

    await expect(
      page.getByRole("button", { name: "已复制原生会话 ID" })
    ).toBeVisible();
    expect(
      await page.evaluate(
        () => (window as unknown as { __copiedTexts?: string[] }).__copiedTexts
      )
    ).toEqual(["nat-conv-v69-8899"]);

    // Verify graceful fallback when navigator.clipboard is unavailable (e.g. non-HTTPS)
    await page.evaluate(() => {
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: undefined,
      });
    });
    await expect(
      page.getByRole("button", { name: "复制原生会话 ID" })
    ).toBeVisible({ timeout: 4000 });
    await page.getByRole("button", { name: "复制原生会话 ID" }).click();
    await expect(
      page.getByRole("button", { name: "已复制原生会话 ID" })
    ).toBeVisible();

    await assertNoHorizontalOverflow(page);
    assertNoErrors();
  });
});
