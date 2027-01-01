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

test("exports formula-safe CSV from UsageSettingsTab after switching dimension", async ({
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
    if (url.pathname === "/api/v1/usage/summary") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          summary: {
            days: 30,
            total_requests: 15,
            total_tokens_in: 1200,
            total_tokens_out: 300,
            total_cost_usd: 0.45,
            by_model: [
              { key: "gpt-4o", requests: 15, tokens_in: 1200, tokens_out: 300, cost_usd: 0.45 },
            ],
            by_provider: [
              { key: "=SUM(1,2)", requests: 10, tokens_in: 1000, tokens_out: 200, cost_usd: 0.35 },
              { key: "anthropic", requests: 5, tokens_in: 200, tokens_out: 100, cost_usd: 0.1 },
            ],
            by_node: [],
            by_date: [],
          },
          node_engine_quotas: [],
        }),
      });
      return;
    }
    if (url.pathname === "/api/v1/nodes") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ nodes: [] }) });
      return;
    }
    if (url.pathname === "/api/v1/sessions") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [], total: 0, has_more: false }) });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({}) });
  });

  await page.goto("/settings?tab=usage");
  await expect(page.getByRole("button", { name: "按服务商" })).toBeVisible();
  await page.getByRole("button", { name: "按服务商" }).click();

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "导出用量报表 CSV" }).click(),
  ]);

  expect(download.suggestedFilename()).toMatch(/^usage-by_provider-30d-\d{4}-\d{2}-\d{2}\.csv$/);
  const path = await download.path();
  expect(path).toBeTruthy();
  const content = await fs.readFile(path!, "utf8");
  expect(content).toContain("dimension,key,requests,tokens_in,tokens_out,total_tokens,cost_usd");
  expect(content).toContain(`by_provider,"'=SUM(1,2)",10,1000,200,1200,0.350000`);
  expect(content).toContain("by_provider,anthropic,5,200,100,300,0.100000");

  assertNoErrors();
});
