import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { chromium, defineConfig } from "@playwright/test";

const port = process.env.FLEET_E2E_PORT || "18799";
const baseURL = `http://127.0.0.1:${port}`;

function resolveChromiumExecutablePath(): string | undefined {
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) {
    return process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
  }
  try {
    const defaultExec = chromium.executablePath();
    if (defaultExec && fs.existsSync(defaultExec)) {
      return undefined;
    }
  } catch {
    // Fall through to Windows/custom cache discovery if default lookup fails.
  }

  // On Linux/CI (!process.env.LOCALAPPDATA), rely on Playwright's own downloaded Chromium.
  if (!process.env.LOCALAPPDATA && !process.env.PLAYWRIGHT_BROWSERS_PATH) {
    return undefined;
  }

  const cacheRoots = [
    process.env.PLAYWRIGHT_BROWSERS_PATH,
    process.platform === "win32" && process.env.LOCALAPPDATA
      ? path.join(process.env.LOCALAPPDATA, "ms-playwright")
      : undefined,
    path.join(os.homedir(), ".cache", "ms-playwright"),
    path.join(os.homedir(), "Library", "Caches", "ms-playwright"),
  ].filter((p): p is string => Boolean(p));

  const candidates =
    process.platform === "win32"
      ? [
          ["chromium_headless_shell-", "chrome-headless-shell-win64", "chrome-headless-shell.exe"],
          ["chromium-", "chrome-win64", "chrome.exe"],
        ]
      : process.platform === "darwin"
        ? [
            ["chromium_headless_shell-", "chrome-headless-shell-mac-arm64", "chrome-headless-shell"],
            ["chromium-", "chrome-mac", "Chromium.app", "Contents", "MacOS", "Chromium"],
          ]
        : [
            ["chromium_headless_shell-", "chrome-headless-shell-linux64", "chrome-headless-shell"],
            ["chromium-", "chrome-linux", "chrome"],
          ];

  for (const root of cacheRoots) {
    if (!fs.existsSync(root)) continue;
    const entries = fs.readdirSync(root).sort().reverse();
    for (const [prefix, ...rest] of candidates) {
      for (const dir of entries) {
        if (!dir.startsWith(prefix)) continue;
        const fullPath = path.join(root, dir, ...rest);
        if (fs.existsSync(fullPath)) {
          return fullPath;
        }
      }
    }
  }
  return undefined;
}

const resolvedExecutablePath = resolveChromiumExecutablePath();

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 30_000,
  use: {
    baseURL,
    headless: true,
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: {
        browserName: "chromium",
        ...(resolvedExecutablePath
          ? { launchOptions: { executablePath: resolvedExecutablePath } }
          : {}),
      },
    },
  ],
  webServer: {
    command: "node e2e/hub-server.mjs",
    url: `${baseURL}/healthz`,
    timeout: 120_000,
    reuseExistingServer: false,
  },
});
