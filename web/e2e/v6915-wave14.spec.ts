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
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ nodes: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ sessions: [], total: 0, has_more: false }),
      });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });
}

test("opens keyboard shortcuts modal via '?' and closes via Escape", async ({ page }) => {
  const assertNoErrors = attachErrorGuards(page);
  await mockBaseAPI(page);
  await page.goto("/");

  await expect(page.getByRole("button", { name: /搜索会话、节点或页面/ })).toBeVisible();
  await page.keyboard.press("?");

  const modal = page.getByRole("dialog", { name: "快捷键一览" });
  await expect(modal).toBeVisible();
  await expect(modal.getByText("打开 / 关闭命令面板")).toBeVisible();
  await expect(modal.getByText("全局导航")).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(modal).toBeHidden();
  assertNoErrors();
});

test("ignores '?' inside inputs and opens shortcuts modal from CommandPalette", async ({ page }) => {
  const assertNoErrors = attachErrorGuards(page);
  await mockBaseAPI(page);
  await page.goto("/");

  const searchInput = page.getByPlaceholder("FTS5 全文检索会话...");
  await expect(searchInput).toBeVisible();
  await searchInput.click();
  await searchInput.type("?");
  await expect(page.getByRole("dialog", { name: "快捷键一览" })).toBeHidden();

  await page.keyboard.press("Control+k");
  const palette = page.getByRole("dialog", { name: "Command palette" });
  await expect(palette).toBeVisible();
  await palette.getByRole("option", { name: /快捷键帮助/ }).click();

  await expect(page.getByRole("dialog", { name: "快捷键一览" })).toBeVisible();
  await page.getByRole("button", { name: "关闭快捷键一览" }).click();
  await expect(page.getByRole("dialog", { name: "快捷键一览" })).toBeHidden();
  assertNoErrors();
});
