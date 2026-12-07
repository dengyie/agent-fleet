import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const port = process.env.FLEET_E2E_PORT || "18799";
const webDir = path.resolve(__dirname, "..");
const repoRoot = path.resolve(webDir, "..");
const distDir = path.join(webDir, "dist");
const indexHtml = path.join(distDir, "index.html");

if (!fs.existsSync(indexHtml)) {
  console.error(
    `Missing built frontend at ${indexHtml}. Run "npm run build" in web/ before running E2E tests.`
  );
  process.exit(1);
}

const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "fleet-e2e-"));
const dataDir = path.join(tempDir, "data");
fs.mkdirSync(dataDir, { recursive: true });

const binName = process.platform === "win32" ? "fleet-hub.exe" : "fleet-hub";
const binPath = path.join(tempDir, binName);
const configPath = path.join(tempDir, "config.yaml");

function cleanupTempDir() {
  try {
    fs.rmSync(tempDir, {
      recursive: true,
      force: true,
      maxRetries: 5,
      retryDelay: 100,
    });
  } catch {
    // Best-effort cleanup on exit
  }
}

try {
  console.log(`[e2e] Building fleet-hub binary to ${binPath}...`);
  execFileSync("go", ["build", "-o", binPath, "./cmd/fleet-hub"], {
    cwd: repoRoot,
    stdio: "inherit",
  });

  const configYaml = [
    `listen: "127.0.0.1:${port}"`,
    `data_dir: ${JSON.stringify(dataDir)}`,
    `web_dir: ${JSON.stringify(distDir)}`,
    `public_url: "http://127.0.0.1:${port}"`,
    `cookie_secure: false`,
    "",
  ].join("\n");

  fs.writeFileSync(configPath, configYaml, "utf8");
} catch (err) {
  cleanupTempDir();
  console.error("[e2e] Failed to prepare fleet-hub:", err);
  process.exit(1);
}

console.log(`[e2e] Starting fleet-hub on http://127.0.0.1:${port}...`);
const child = spawn(binPath, ["serve", "--config", configPath], {
  cwd: repoRoot,
  stdio: "inherit",
});

let shuttingDown = false;

child.once("exit", (code, signal) => {
  cleanupTempDir();
  if (!shuttingDown) {
    console.error(
      `[e2e] fleet-hub exited unexpectedly (code=${code}, signal=${signal})`
    );
    process.exit(code ?? 1);
  }
});

function shutdown() {
  if (shuttingDown) return;
  shuttingDown = true;
  if (!child.killed) {
    try {
      child.kill("SIGTERM");
    } catch {
      // Ignore if already dead
    }
  }
  const forceTimer = setTimeout(() => {
    try {
      child.kill("SIGKILL");
    } catch {
      // Ignore
    }
    cleanupTempDir();
    process.exit(0);
  }, 4000);
  child.once("exit", () => {
    clearTimeout(forceTimer);
    cleanupTempDir();
    process.exit(0);
  });
}

process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);

const healthUrl = `http://127.0.0.1:${port}/healthz`;
const deadline = Date.now() + 30_000;

async function waitForHealth() {
  while (Date.now() < deadline) {
    if (shuttingDown) return;
    try {
      const res = await fetch(healthUrl);
      if (res.ok) {
        const body = await res.json().catch(() => null);
        if (body && body.ok === true) {
          console.log(`[e2e] fleet-hub healthy at ${healthUrl}`);
          return;
        }
      }
    } catch {
      // Retry until ready
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  console.error(`[e2e] Timed out waiting for ${healthUrl}`);
  shutdown();
  process.exit(1);
}

await waitForHealth();
