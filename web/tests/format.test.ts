import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  calcPercent,
  createClientToken,
  formatBytes,
  formatEngine,
  formatRelativeTime,
  formatUptime,
} from "../src/utils/format.ts";

describe("formatEngine", () => {
  it("maps known engines to display labels and passes through unknown values", () => {
    assert.equal(formatEngine("claude_code"), "Claude Code");
    assert.equal(formatEngine("codex"), "Codex");
    assert.equal(formatEngine("zcode"), "ZCode");
    assert.equal(formatEngine("agy"), "AGY");
    assert.equal(formatEngine("hermes"), "Hermes");
    assert.equal(formatEngine("custom_engine"), "custom_engine");
  });
});

describe("formatBytes", () => {
  it("formats zero, negative, and scaled byte units", () => {
    assert.equal(formatBytes(undefined), "0 B");
    assert.equal(formatBytes(0), "0 B");
    assert.equal(formatBytes(-5), "0 B");
    assert.equal(formatBytes(512), "512 B");
    assert.equal(formatBytes(1536), "1.5 KB");
    assert.equal(formatBytes(10240), "10 KB");
    assert.equal(formatBytes(5 * 1024 * 1024), "5.0 MB");
    assert.equal(formatBytes(12 * 1024 * 1024 * 1024), "12 GB");
  });
});

describe("formatRelativeTime", () => {
  it("handles missing, invalid, and present timestamps", () => {
    assert.equal(formatRelativeTime(undefined), "未知");
    assert.equal(formatRelativeTime("not-a-timestamp"), "not-a-timestamp");
    assert.equal(formatRelativeTime(new Date(Date.now()).toISOString()), "刚刚");
  });

  it("formats past timestamps cleanly", () => {
    const past = (ms: number) => new Date(Date.now() - ms).toISOString();
    assert.match(formatRelativeTime(past(30_500)), /^(30|31)秒前$/);
    assert.equal(formatRelativeTime(past(5 * 60_000 + 2_000)), "5分钟前");
    assert.equal(formatRelativeTime(past(3 * 3_600_000 + 5_000)), "3小时前");
    assert.equal(formatRelativeTime(past(2 * 86_400_000 + 5_000)), "2天前");
  });

  it("formats future timestamps cleanly", () => {
    const future = (ms: number) => new Date(Date.now() + ms).toISOString();
    assert.match(formatRelativeTime(future(45_200)), /^(45|46)秒后$/);
    assert.equal(formatRelativeTime(future(10 * 60_000 + 5_000)), "10分钟后");
    assert.equal(formatRelativeTime(future(2 * 3_600_000 + 5_000)), "2小时后");
    assert.equal(formatRelativeTime(future(3 * 86_400_000 + 5_000)), "3天后");
  });
});

describe("formatUptime", () => {
  it("formats minutes, hours, and days", () => {
    assert.equal(formatUptime(undefined), "0m");
    assert.equal(formatUptime(0), "0m");
    assert.equal(formatUptime(125), "2m");
    assert.equal(formatUptime(3660), "1h 1m");
    assert.equal(formatUptime(90000), "1d 1h");
  });
});

describe("calcPercent", () => {
  it("clamps invalid, negative, and overflowing values", () => {
    assert.equal(calcPercent(undefined, 100), 0);
    assert.equal(calcPercent(10, 0), 0);
    assert.equal(calcPercent(-5, 100), 0);
    assert.equal(calcPercent(150, 100), 100);
    assert.equal(calcPercent(1, 3), 33);
    assert.equal(calcPercent(2, 3), 67);
  });
});

describe("createClientToken", () => {
  it("returns unique non-empty tokens", () => {
    const first = createClientToken();
    const second = createClientToken();
    assert.ok(first.length > 0);
    assert.ok(second.length > 0);
    assert.notEqual(first, second);
  });
});
