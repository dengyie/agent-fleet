import { expect, test, type Page } from "@playwright/test";

const session = (id = "adapt") => ({
  id, source: "native_agent", engine: "codex", title: `Session ${id}`,
  project: "project-label", status: "idle", model: "original-model", file_search_available: true,
  capabilities: { send: true, queue: true, steer: true, stop: true, approve: true, diff_review: true, read_only: false },
  updated_at: "2026-12-10T00:00:00Z",
});
const event = (cursor: string, text: string, kind = "assistant_message", payload?: object) => ({
  cursor, event_id: "same-source-id", seq: 1, session_id: "adapt", kind,
  payload: payload ?? { text }, emitted_at: "2026-12-10T00:00:00Z",
});
const tail = (events: object[] = []) => ({ events, has_more: false, before_cursor: "before-1", live_cursor: "live-1", history_gap: false });
async function setup(page: Page) {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/api/v1/**", async route => {
    const path = new URL(route.request().url()).pathname;
    let body: object = {};
    if (path === "/api/v1/auth/me") body = { authenticated: true, user: { id: "test-user", username: "test", display_name: "Test", role: "admin" } };
    else if (path === "/api/v1/sessions") body = { sessions: [session()], has_more: false, next_cursor: "" };
    else if (path === "/api/v1/sessions/adapt") body = { session: session() };
    else if (path.endsWith("/events")) body = tail();
    else if (path.endsWith("/approvals")) body = { approvals: [] };
    else if (path.endsWith("/questions")) body = { questions: [] };
    else if (path.endsWith("/queue")) body = { items: [] };
    else if (path.endsWith("/nodes")) body = { nodes: [] };
    else if (path.endsWith("/sessions")) body = { sessions: [] };
    if (path.endsWith("/stream")) return route.fulfill({ status: 200, contentType: "text/event-stream", body: ": open\n\n" });
    return route.fulfill({ json: body });
  });
  return errors;
}

test("cursor pages retain duplicate source IDs and cold-page order; tool updates merge", async ({ page }) => {
  const errors = await setup(page);
  const requests: string[] = [];
  await page.route("**/api/v1/sessions/adapt/events**", route => {
    const url = new URL(route.request().url());
    requests.push(url.search);
    if (url.searchParams.has("before_cursor")) return route.fulfill({ json: { ...tail([event("cold-99", "Older A"), event("cold-98", "Older B")]), has_more: false } });
    if (url.searchParams.has("after_cursor")) return route.fulfill({ json: { ...tail(), next_after_cursor: "live-1" } });
    return route.fulfill({ json: { ...tail([
      event("one", "Latest A"), event("two", "Latest B"),
      event("tool-1", "", "tool_call", { call_id: "call", tool_name: "read_project", arguments: { path: "src/main.ts" }, status: "pending" }),
      event("tool-2", "", "tool_update", { call_id: "call", status: "in_progress", result: "Reading source" }),
      event("tool-3", "", "tool_result", { call_id: "call", status: "completed", result: "Read successful", truncated: true }),
      event("think-1", "Explicit provider reasoning", "reasoning_delta"),
    ]), has_more: true } });
  });
  await page.goto("/workspace?session=adapt");
  await expect(page.getByText("Latest A", { exact: true })).toBeVisible();
  await expect(page.getByText("Latest B", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "加载更早历史" }).click();
  const a = page.getByText("Older A", { exact: true });
  await expect(a).toBeVisible();
  const texts = await page.locator(".prose").allTextContents();
  expect(texts.slice(0, 4).map(t => t.trim())).toEqual(["Older A", "Older B", "Latest A", "Latest B"]);
  await expect(page.getByRole("button", { name: /read_project/ })).toHaveCount(1);
  await page.getByRole("button", { name: /read_project/ }).click();
  await expect(page.getByText("Read successful", { exact: true })).toBeVisible();
  await expect(page.getByText("src/main.ts", { exact: false })).toBeVisible();
  await expect(page.getByText(/内容已由服务端截断/)).toBeVisible();
  await page.getByRole("button", { name: "Thought process" }).click();
  await expect(page.getByText("Explicit provider reasoning")).toBeVisible();
  expect(requests.some(q => q.includes("before_cursor=before-1"))).toBe(true);
  expect(requests.every(q => !q.includes("before_seq") && !q.includes("after_seq"))).toBe(true);
  expect(errors).toEqual([]);
});

test("directory pages use cursor only, keep selection outside loaded page and recover expiry", async ({ page }) => {
  await setup(page);
  let expired = false;
  const requests: URL[] = [];
  await page.route("**/api/v1/sessions?*", route => {
    const url = new URL(route.request().url()); requests.push(url);
    if (url.searchParams.get("cursor") && expired) return route.fulfill({ status: 410, json: { error: "cursor_expired", message: "expired" } });
    return route.fulfill({ json: { sessions: [session(url.searchParams.get("cursor") ? "second" : "first")], has_more: !url.searchParams.has("cursor"), next_cursor: url.searchParams.has("cursor") ? "" : "page-2" } });
  });
  await page.goto("/workspace?session=adapt");
  await expect(page.getByRole("heading", { name: "Session adapt" })).toBeVisible();
  await page.getByRole("button", { name: "加载更多会话" }).click();
  await expect(page.getByText("Session second", { exact: true }).first()).toBeVisible();
  expect(requests.some(u => u.searchParams.get("cursor") === "page-2")).toBe(true);
  expect(requests.every(u => u.searchParams.get("pagination") === "cursor" && !u.searchParams.has("include_archived"))).toBe(true);
  await page.getByRole("button", { name: "刷新目录" }).click();
  expired = true;
  await page.getByRole("button", { name: "加载更多会话" }).click();
  await expect(page.getByRole("alert")).toContainText("目录加载失败");
  expired = false;
  await page.getByRole("button", { name: "刷新目录" }).click();
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("lost response survives reload and recovers the exact token, body and runtime parameters", async ({ page }) => {
  const errors = await setup(page);
  const bodies: Record<string, unknown>[] = [];
  await page.route("**/api/v1/sessions/adapt/messages", route => {
    bodies.push(route.request().postDataJSON());
    if (bodies.length === 1) return route.abort("failed");
    return route.fulfill({ json: { status: "dispatched", receipt_state: "failed", operation_id: "op-1", command_id: "cmd-1" } });
  });
  await page.goto("/workspace?session=adapt");
  await page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）").fill("Keep my original message");
  await page.getByTitle("Send message").click();
  await expect(page.getByRole("button", { name: "使用相同请求重试", exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText("Keep my original message", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "使用相同请求重试", exact: true }).click();
  await expect(page.getByText("执行失败", { exact: true })).toBeVisible();
  expect(bodies).toHaveLength(2);
  expect(bodies[1]).toEqual(bodies[0]);
  expect(bodies[1].model).toBe("original-model");
  await page.getByRole("button", { name: "查询原请求回执" }).click();
  await expect.poll(() => bodies.length).toBe(3);
  expect(bodies[2]).toEqual(bodies[0]);
  await page.getByRole("button", { name: "关闭恢复记录并开始新消息" }).click();
  await expect(page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）")).toBeEnabled();
  expect(errors).toEqual([]);
});

test("history expiry reanchors with an explicit gap, and file search uses the capability", async ({ page }) => {
  await setup(page);
  let tails = 0;
  await page.route("**/api/v1/sessions/adapt/events**", route => {
    const u = new URL(route.request().url());
    if (u.searchParams.has("before_cursor")) return route.fulfill({ status: 410, json: { error: "cursor_expired" } });
    if (u.searchParams.has("after_cursor")) return route.fulfill({ json: { ...tail(), next_after_cursor: "live-1" } });
    tails++;
    return route.fulfill({ json: { ...tail([event(`tail-${tails}`, `Tail ${tails}`)]), has_more: tails === 1 } });
  });
  await page.route("**/api/v1/sessions/adapt/files?*", route => route.fulfill({ json: { files: ["src/project.ts"], truncated: false } }));
  await page.goto("/workspace?session=adapt");
  await page.getByRole("button", { name: "加载更早历史" }).click();
  await expect(page.getByText("历史位置已过期，已重新加载最近历史。")).toBeVisible();
  await expect(page.getByText("Tail 2", { exact: true })).toBeVisible();
  await page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）").fill("@proj");
  await expect(page.getByText("src/project.ts", { exact: true })).toBeVisible();
});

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
      close() { this.readyState = 2; }
    }
    Object.defineProperty(window, "EventSource", { value: ControlledEventSource });
  });
}
async function emit(page: Page, name: string, data: object = {}) {
  await page.evaluate(({ name, data }) => {
    (window as unknown as { stream: EventTarget }).stream.dispatchEvent(new MessageEvent(name, { data: JSON.stringify(data) }));
  }, { name, data });
}

test("SSE reconnect recovers pending questions, approvals and queue without replayed events", async ({ page }) => {
  const errors = await setup(page);
  await controlledStream(page);
  const nativeSession = { ...session(), engine: "agy", status: "running", capabilities: { ...session().capabilities, question: true } };
  await page.route("**/api/v1/sessions?*", route => route.fulfill({ json: { sessions: [nativeSession], has_more: false, next_cursor: "" } }));
  await page.route("**/api/v1/sessions/adapt", route => route.fulfill({ json: { session: nativeSession } }));
  let pending = false;
  const reads = { questions: 0, approvals: 0, queue: 0 };
  await page.route("**/api/v1/sessions/adapt/questions", route => {
    reads.questions++;
    return route.fulfill({ json: { questions: pending ? [{
      request_id: "recovered-question", session_id: "adapt", prompt: "Recovered native permission",
      options: [{ id: "allow", label: "Allow once" }], allow_freeform: false, created_at: new Date().toISOString(),
    }] : [] } });
  });
  await page.route("**/api/v1/sessions/adapt/approvals", route => {
    reads.approvals++;
    return route.fulfill({ json: { approvals: pending ? [{
      request_id: "recovered-approval", session_id: "adapt", tool_name: "Recovered tool approval",
      created_at: new Date().toISOString(),
    }] : [] } });
  });
  await page.route("**/api/v1/sessions/adapt/queue", route => {
    reads.queue++;
    return route.fulfill({ json: { items: pending ? [{
      id: "recovered-queue", session_id: "adapt", prompt: "Recovered queued prompt", position: 1, status: "queued",
      created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
    }] : [] } });
  });
  await page.goto("/workspace?session=adapt");
  await expect.poll(() => Object.values(reads).every(count => count > 0)).toBe(true);

  // The broker ring may no longer retain the events missed during disconnect.
  // Reopening the same transport must recover authoritative REST snapshots.
  pending = true;
  await emit(page, "open");
  await expect(page.getByText("Recovered native permission", { exact: true })).toBeVisible();
  await expect(page.getByText("Recovered tool approval", { exact: true })).toBeVisible();
  await expect(page.getByText("Recovered queued prompt", { exact: true })).toBeVisible();

  // Decisions made by another operator while disconnected must also disappear.
  pending = false;
  await emit(page, "open");
  await expect(page.getByText("Recovered native permission", { exact: true })).toHaveCount(0);
  await expect(page.getByText("Recovered tool approval", { exact: true })).toHaveCount(0);
  await expect(page.getByText("Recovered queued prompt", { exact: true })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("live catchup exhausts pages, replaces cursor duplicates, and retains a concurrent cold page", async ({ page }) => {
  const errors = await setup(page);
  await controlledStream(page);
  let releaseOlder!: () => void;
  const gate = new Promise<void>(resolve => { releaseOlder = resolve; });
  let olderStarted = false;
  const after: string[] = [];
  await page.route("**/api/v1/sessions/adapt/events**", async route => {
    const u = new URL(route.request().url());
    if (u.searchParams.has("before_cursor")) {
      olderStarted = true;
      await gate;
      return route.fulfill({ json: tail([event("old", "Old history")]) });
    }
    const cursor = u.searchParams.get("after_cursor");
    if (cursor) {
      after.push(cursor);
      return route.fulfill({ json: cursor === "live-1"
        ? { ...tail([event("one", "Updated tail"), event("two", "Live page one")]), has_more: true, next_after_cursor: "live-2" }
        : { ...tail([event("three", "Live page two")]), next_after_cursor: "live-3" } });
    }
    return route.fulfill({ json: { ...tail([event("one", "Initial tail")]), has_more: true } });
  });
  await page.goto("/workspace?session=adapt");
  await expect(page.getByText("Initial tail", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "加载更早历史" }).click();
  await expect.poll(() => olderStarted).toBe(true);
  await emit(page, "session.event", { session_id: "adapt", kind: "assistant_message" });
  // Wait until the coalesced SSE invalidation has started, without relying on timing sleeps.
  await expect(page.getByRole("button", { name: "加载中..." })).toBeDisabled();
  await emit(page, "open");
  releaseOlder();
  await expect(page.getByText("Live page two", { exact: true })).toBeVisible();
  await expect(page.getByText("Old history", { exact: true })).toBeVisible();
  await expect(page.getByText("Updated tail", { exact: true })).toHaveCount(1);
  await expect(page.getByText("Initial tail", { exact: true })).toHaveCount(0);
  expect((await page.locator(".prose").allTextContents()).map(t => t.trim())).toEqual(["Old history", "Updated tail", "Live page one", "Live page two"]);
  expect(after).toContain("live-2");
  expect(errors).toEqual([]);
});

test("failed reanchor preserves visible history and reports the recovery failure", async ({ page }) => {
  const errors = await setup(page);
  let tailCalls = 0;
  await page.route("**/api/v1/sessions/adapt/events**", route => {
    const u = new URL(route.request().url());
    if (u.searchParams.has("before_cursor")) return route.fulfill({ status: 410, json: { error: "cursor_expired" } });
    tailCalls++;
    if (tailCalls > 1) return route.fulfill({ status: 503, json: { message: "Reanchor unavailable" } });
    return route.fulfill({ json: { ...tail([event("one", "Retained history")]), has_more: true } });
  });
  await page.goto("/workspace?session=adapt");
  await page.getByRole("button", { name: "加载更早历史" }).click();
  await expect(page.getByText("Reanchor unavailable", { exact: true })).toBeVisible();
  await expect(page.getByText("Retained history", { exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test("confirmed message retains live receipt, does not regress, and allows the next message", async ({ page }) => {
  const errors = await setup(page);
  await controlledStream(page);
  let accepted = false;
  let posts = 0;
  await page.route("**/api/v1/sessions/adapt/events**", route => route.fulfill({ json: tail(accepted ? [{ ...event("user-1", "First instruction", "user_message"), event_id: "session-op:op-1" }] : []) }));
  await page.route("**/api/v1/sessions/adapt/messages", route => {
    accepted = true; posts++;
    return route.fulfill({ json: { status: "dispatched", receipt_state: "dispatched", operation_id: "op-1", command_id: "cmd-1" } });
  });
  await page.route("**/api/v1/commands/cmd-1", route => route.fulfill({ json: { id: "cmd-1", status: "dispatched" } }));
  await page.goto("/workspace?session=adapt");
  const composer = page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）");
  await composer.fill("First instruction");
  await page.getByTitle("Send message").click();
  await expect(page.getByText("First instruction", { exact: true })).toHaveCount(1);
  await expect(composer).toBeEnabled();
  await expect(page.getByText("已派发 · 等待节点确认", { exact: true })).toBeVisible();
  await emit(page, "command.updated", { command_id: "cmd-1", session_id: "adapt", status: "running" });
  await expect(page.getByText("节点执行中", { exact: true })).toBeVisible();
  await emit(page, "command.updated", { command_id: "cmd-1", session_id: "adapt", status: "queued" });
  await expect(page.getByText("节点执行中", { exact: true })).toBeVisible();
  await emit(page, "command.updated", { command_id: "cmd-1", session_id: "adapt", status: "succeeded" });
  await expect(page.getByText("执行完成", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText("执行完成", { exact: true })).toBeVisible();
  await composer.fill("Next unsent draft");
  await page.getByRole("button", { name: "查询原请求回执" }).click();
  await expect.poll(() => posts).toBe(2);
  await expect(composer).toHaveValue("Next unsent draft");
  await expect(page.getByText("执行完成", { exact: true })).toBeVisible();
  expect(posts).toBe(2);
  expect(errors).toEqual([]);
});

test("a response after switching sessions never moves its recovery record to the new session", async ({ page }) => {
  const errors = await setup(page);
  await page.route("**/api/v1/sessions?*", route => route.fulfill({ json: { sessions: [session(), session("other")], has_more: false } }));
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let started = false;
  await page.route("**/api/v1/sessions/adapt/messages", async route => {
    started = true;
    await gate;
    await route.fulfill({ json: { status: "dispatched", receipt_state: "dispatched", operation_id: "slow-op", command_id: "slow-cmd" } });
  });
  await page.goto("/workspace?session=adapt");
  const composer = page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）");
  await composer.fill("Message belongs to adapt");
  await page.getByTitle("Send message").click();
  await expect.poll(() => started).toBe(true);
  await page.getByRole("button", { name: /Session other/ }).first().click();
  await expect(page.getByRole("heading", { name: "Session other" })).toBeVisible();
  release();
  await expect.poll(() => page.evaluate(() => JSON.parse(sessionStorage.getItem("agf:pending-message:test-user:adapt") || "{}").receipt?.operation_id)).toBe("slow-op");
  await expect(composer).toBeEnabled();
  await expect(page.getByText("Message belongs to adapt")).toHaveCount(0);
  expect(await page.evaluate(() => sessionStorage.getItem("agf:pending-message:test-user:other"))).toBeNull();
  expect(errors).toEqual([]);
});

test("storage failure keeps the draft and never dispatches an unrecoverable message", async ({ page }) => {
  await setup(page);
  await page.addInitScript(() => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function(key, value) {
      if (key.startsWith("agf:pending-message:")) throw new DOMException("Storage unavailable", "QuotaExceededError");
      return original.call(this, key, value);
    };
  });
  let posts = 0;
  await page.route("**/api/v1/sessions/adapt/messages", route => { posts++; return route.fulfill({ json: {} }); });
  await page.goto("/workspace?session=adapt");
  const composer = page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）");
  await composer.fill("Do not lose this draft");
  await page.getByTitle("Send message").click();
  await expect(page.getByText(/浏览器无法保存请求恢复信息/)).toBeVisible();
  await expect(composer).toHaveValue("Do not lose this draft");
  expect(posts).toBe(0);
});

test("live cursor expiry reanchors and keeps a confirmed receipt from locking the composer", async ({ page }) => {
  const errors = await setup(page);
  await controlledStream(page);
  let expired = false;
  await page.addInitScript(() => sessionStorage.setItem("agf:pending-message:test-user:adapt", JSON.stringify({
    text: "Earlier accepted instruction", token: "saved-token", options: {}, attachments: [],
    createdAt: "2026-12-10T00:00:00Z", delivery: "queued", confirmed: true,
    receipt: { status: "succeeded", receipt_state: "succeeded", operation_id: "old-op", command_id: "old-cmd" },
  })));
  await page.route("**/api/v1/sessions/adapt/events**", route => {
    const u = new URL(route.request().url());
    if (expired && u.searchParams.has("after_cursor")) return route.fulfill({ status: 410, json: { error: "cursor_expired" } });
    return route.fulfill({ json: tail([event(expired ? "recovered" : "initial", expired ? "Recovered live tail" : "Old tail")]) });
  });
  await page.goto("/workspace?session=adapt");
  await expect(page.getByText("Old tail", { exact: true })).toBeVisible();
  expired = true;
  await emit(page, "open");
  await expect(page.getByText("Recovered live tail", { exact: true })).toBeVisible();
  await expect(page.getByText(/实时位置已过期/)).toBeVisible();
  await expect(page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）")).toBeEnabled();
  await expect(page.getByText("Earlier accepted instruction", { exact: true })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("an event arriving during the initial tail read triggers immediate follow-up catchup", async ({ page }) => {
  await setup(page);
  await controlledStream(page);
  let release!: () => void;
  let started = false;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/v1/sessions/adapt/events**", async route => {
    if (new URL(route.request().url()).searchParams.has("after_cursor")) {
      return route.fulfill({ json: { ...tail([event("live", "Event during initial load")]), next_after_cursor: "live-2" } });
    }
    started = true;
    await gate;
    return route.fulfill({ json: tail([event("initial", "Initial snapshot")]) });
  });
  await page.goto("/workspace?session=adapt");
  await expect.poll(() => started).toBe(true);
  await emit(page, "session.event", { session_id: "adapt", kind: "assistant_message" });
  // Hold the response beyond the 100ms coalescing window to join the pending read.
  await page.waitForTimeout(200);
  release();
  await expect(page.getByText("Event during initial load", { exact: true })).toBeVisible({ timeout: 3000 });
  await expect(page.getByText("Initial snapshot", { exact: true })).toBeVisible();
});

test("same-session split panes share one recovery slot and keep another session independent", async ({ page }) => {
  const errors = await setup(page);
  await controlledStream(page);
  await page.route("**/api/v1/sessions?*", route => route.fulfill({ json: { sessions: [session(), session("other")], has_more: false } }));
  const bodies: Record<string, unknown>[] = [];
  await page.route("**/api/v1/sessions/adapt/messages", route => {
    bodies.push(route.request().postDataJSON());
    return route.abort("failed");
  });
  await page.goto("/workspace?session=adapt");
  await page.getByRole("button", { name: "双栏分屏", exact: true }).click();
  await page.getByRole("combobox", { name: "切换窗格会话" }).nth(1).selectOption("adapt");
  const composers = page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）");
  await composers.nth(0).fill("Original uncertain operation");
  await page.getByTitle("Send message").nth(0).click();
  await expect(page.getByRole("button", { name: "使用相同请求重试", exact: true })).toHaveCount(2);
  await expect(composers.nth(0)).toBeDisabled();
  await expect(composers.nth(1)).toBeDisabled();
  await page.getByRole("button", { name: "使用相同请求重试", exact: true }).nth(1).click();
  await expect.poll(() => bodies.length).toBe(2);
  expect(bodies[1]).toEqual(bodies[0]);
  await expect(page.getByRole("button", { name: "使用相同请求重试", exact: true })).toHaveCount(2);
  await page.getByRole("combobox", { name: "切换窗格会话" }).nth(1).selectOption("other");
  await expect(composers.nth(1)).toBeEnabled();
  await composers.nth(1).fill("Unsent other-session draft");
  expect(await page.evaluate(() => JSON.parse(sessionStorage.getItem("agf:pending-message:test-user:adapt") || "{}").text)).toBe("Original uncertain operation");
  await page.reload();
  await expect(page.getByText("Original uncertain operation", { exact: false })).toBeVisible();
  expect(bodies).toHaveLength(2);
  expect(errors).toEqual([]);
});

test("failed send transfers text and attachments to recovery; retry cannot leave a duplicate draft", async ({ page }) => {
  const errors = await setup(page);
  let accepted = false;
  const bodies: Record<string, unknown>[] = [];
  await page.route("**/api/v1/artifacts", route => route.fulfill({ json: { artifact: { id: "attachment-1", name: "instruction.txt" } } }));
  await page.route("**/api/v1/sessions/adapt/events**", route => route.fulfill({ json: tail(accepted ? [{ ...event("accepted", String(bodies[0].text), "user_message"), event_id: "session-op:retry-op" }] : []) }));
  await page.route("**/api/v1/sessions/adapt/messages", route => {
    bodies.push(route.request().postDataJSON());
    if (bodies.length === 1) return route.abort("failed");
    accepted = true;
    return route.fulfill({ json: { status: "dispatched", receipt_state: "succeeded", operation_id: "retry-op", command_id: "retry-command" } });
  });
  await page.goto("/workspace?session=adapt");
  const composer = page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）");
  await composer.fill("Execute this once");
  await page.locator('input[type="file"]').setInputFiles({ name: "instruction.txt", mimeType: "text/plain", buffer: Buffer.from("read only") });
  await expect(page.getByText("instruction.txt", { exact: true })).toBeVisible();
  await page.getByTitle("Send message").click();
  await expect(page.getByRole("button", { name: "使用相同请求重试", exact: true })).toBeVisible();
  await expect(composer).toHaveValue("");
  await expect(page.getByText("instruction.txt", { exact: true })).toHaveCount(0);
  expect(bodies[0].text).toContain("artifact:attachment-1");
  await page.getByRole("button", { name: "使用相同请求重试", exact: true }).click();
  await expect(page.getByText("执行完成", { exact: true })).toBeVisible();
  await expect(composer).toBeEnabled();
  await composer.press("Enter");
  expect(bodies).toHaveLength(2);
  expect(bodies[1]).toEqual(bodies[0]);
  await expect(page.getByTitle("Send message")).toBeDisabled();
  expect(errors).toEqual([]);
});

test("same-token recovery preserves a newer draft and attachments", async ({ page }) => {
  await setup(page);
  const bodies: Record<string, unknown>[] = [];
  await page.route("**/api/v1/artifacts", route => route.fulfill({ json: { artifact: { id: "new-file", name: "new-draft.txt" } } }));
  await page.route("**/api/v1/sessions/adapt/events**", route => route.fulfill({ json: tail(bodies.length > 1 ? [{ ...event("accepted", "Original operation", "user_message"), event_id: "session-op:old-op" }] : []) }));
  await page.route("**/api/v1/sessions/adapt/messages", route => {
    bodies.push(route.request().postDataJSON());
    return bodies.length === 1 ? route.abort("failed") : route.fulfill({ json: { status: "dispatched", receipt_state: "succeeded", operation_id: "old-op" } });
  });
  await page.goto("/workspace?session=adapt");
  const composer = page.getByPlaceholder("输入指令（支持 / 命令、@ 引用文件，Enter 发送）");
  await composer.fill("Original operation");
  await page.getByTitle("Send message").click();
  await expect(page.getByRole("button", { name: "使用相同请求重试", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "使用相同请求重试", exact: true }).click();
  await expect(page.getByText("执行完成", { exact: true })).toBeVisible();
  await expect(composer).toBeEnabled();
  await composer.fill("New draft must remain");
  await page.locator('input[type="file"]').setInputFiles({ name: "new-draft.txt", mimeType: "text/plain", buffer: Buffer.from("new content") });
  await expect(page.getByText("new-draft.txt", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "查询原请求回执" }).click();
  await expect.poll(() => bodies.length).toBe(3);
  await expect(composer).toHaveValue("New draft must remain");
  await expect(page.getByText("new-draft.txt", { exact: true })).toBeVisible();
  expect(bodies[1]).toEqual(bodies[0]);
  expect(bodies[2]).toEqual(bodies[0]);
});

test("unavailable native history reanchors on node recovery and restores older-page continuation", async ({ page }) => {
  const errors = await setup(page);
  await controlledStream(page);
  let online = false;
  let tails = 0;
  await page.route("**/api/v1/sessions/adapt/events**", route => {
    const url = new URL(route.request().url());
    if (url.searchParams.has("before_cursor")) return route.fulfill({ json: tail([event("older", "Earlier native history")]) });
    if (url.searchParams.has("after_cursor")) return route.fulfill({ json: tail() });
    tails++;
    return route.fulfill({ json: online ? { ...tail([event("native", "Recovered native history")]), cold_source: "node", has_more: true } : { ...tail(), before_cursor: "", cold_source: "unavailable", history_gap: true } });
  });
  await page.goto("/workspace?session=adapt");
  await expect(page.getByText(/历史来源不完整或暂时不可用/)).toBeVisible();
  online = true;
  await emit(page, "node.updated", { id: "owning-node", status: "online" });
  await expect(page.getByText("Recovered native history", { exact: true })).toBeVisible();
  expect(tails).toBeGreaterThanOrEqual(2);
  await page.getByRole("button", { name: "加载更早历史" }).click();
  await expect(page.getByText("Earlier native history", { exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test("manual native-history recovery keeps the gap on failure and preserves genuine source gaps", async ({ page }) => {
  await setup(page);
  let mode = "offline";
  await page.route("**/api/v1/sessions/adapt/events**", route => {
    if (mode === "error") return route.fulfill({ status: 503, json: { message: "Native history still unavailable" } });
    return route.fulfill({ json: mode === "online" ? { ...tail([event("partial", "Partial native history")]), cold_source: "node", history_gap: true } : { ...tail(), cold_source: "unavailable", history_gap: true } });
  });
  await page.goto("/workspace?session=adapt");
  await expect(page.getByRole("button", { name: "重新读取原生历史" })).toBeVisible();
  mode = "error";
  await page.getByRole("button", { name: "重新读取原生历史" }).click();
  await expect(page.getByRole("alert")).toContainText("Native history still unavailable");
  await expect(page.getByText(/历史来源不完整或暂时不可用/)).toBeVisible();
  mode = "online";
  await page.getByRole("button", { name: "重新读取原生历史" }).click();
  await expect(page.getByText("Partial native history", { exact: true })).toBeVisible();
  await expect(page.getByText(/历史来源不完整或暂时不可用/)).toBeVisible();
});
