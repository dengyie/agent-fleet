import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { AGYSlotSummary } from "../src/api/types.ts";
import {
  clampQuotaPct,
  formatResetCountdown,
  getAvailableRotationGroups,
  getSlotQuotaSummary,
  getSlotStatus,
  isHealthyAGYSlot,
  isTOSDisabledSlot,
  isValidationRequiredSlot,
  quotaBarColorClass,
  quotaTextColorClass,
  quotaTone,
} from "../src/components/agy/agyUtils.ts";

function makeSlot(overrides: Partial<AGYSlotSummary> = {}): AGYSlotSummary {
  return {
    slot: 1,
    logged_in: true,
    last_checked_at: "",
    ...overrides,
  };
}

describe("quota percentage helpers", () => {
  it("clamps missing, NaN, negative, and overflowing values", () => {
    assert.equal(clampQuotaPct(undefined), 0);
    assert.equal(clampQuotaPct(Number.NaN), 0);
    assert.equal(clampQuotaPct(-10), 0);
    assert.equal(clampQuotaPct(140), 100);
    assert.equal(clampQuotaPct(49.6), 50);
  });

  it("maps thresholds at 19, 20, 49, 50, and 100", () => {
    assert.equal(quotaBarColorClass(19), "bg-rose-500");
    assert.equal(quotaBarColorClass(20), "bg-amber-500");
    assert.equal(quotaBarColorClass(49), "bg-amber-500");
    assert.equal(quotaBarColorClass(50), "bg-emerald-500");
    assert.equal(quotaBarColorClass(100), "bg-emerald-500");

    assert.match(quotaTextColorClass(19), /rose/);
    assert.match(quotaTextColorClass(20), /amber/);
    assert.match(quotaTextColorClass(49), /amber/);
    assert.match(quotaTextColorClass(50), /emerald/);
    assert.match(quotaTextColorClass(100), /emerald/);

    assert.equal(quotaTone(19), "rose");
    assert.equal(quotaTone(20), "amber");
    assert.equal(quotaTone(49), "amber");
    assert.equal(quotaTone(50), "emerald");
    assert.equal(quotaTone(100), "emerald");
  });
});

describe("formatResetCountdown", () => {
  it("handles empty, invalid, past, and future timestamps", () => {
    assert.equal(formatResetCountdown(undefined), null);
    assert.equal(formatResetCountdown("   "), null);
    assert.equal(formatResetCountdown("not-a-date"), "not-a-date");
    assert.equal(formatResetCountdown(new Date(Date.now() - 5_000).toISOString()), "即将重置");

    assert.match(
      formatResetCountdown(new Date(Date.now() + 5 * 60_000 + 30_000).toISOString()) ?? "",
      /^5m$/
    );
    assert.match(
      formatResetCountdown(new Date(Date.now() + (2 * 60 + 15) * 60_000 + 30_000).toISOString()) ?? "",
      /^2h 15m$/
    );
    assert.match(
      formatResetCountdown(new Date(Date.now() + (3 * 24 * 60 + 4 * 60) * 60_000 + 30_000).toISOString()) ?? "",
      /^3d 4h$/
    );
  });
});

describe("slot status helpers", () => {
  it("classifies logged_out, healthy, ToS, validation, region, auth, and error states", () => {
    assert.equal(getSlotStatus(undefined).label, "未登录");
    assert.equal(getSlotStatus(makeSlot({ logged_in: false })).label, "未登录");
    assert.equal(isHealthyAGYSlot(makeSlot({ logged_in: false })), false);

    const healthy = makeSlot({ quota: { status: "ok" } });
    assert.equal(isHealthyAGYSlot(healthy), true);
    assert.equal(getSlotStatus(healthy).label, "已登录");

    const tos = makeSlot({
      quota: { status: "ineligible", message: "Disabled due to Terms of Service violation" },
    });
    assert.equal(isTOSDisabledSlot(tos), true);
    assert.equal(isHealthyAGYSlot(tos), false);
    assert.equal(getSlotStatus(tos).label, "ToS 封禁");
    assert.equal(getSlotStatus(tos).tone, "rose");

    const val = makeSlot({
      quota: { status: "ineligible", message: "Please verify your Google account to continue" },
    });
    assert.equal(isValidationRequiredSlot(val), true);
    assert.equal(isHealthyAGYSlot(val), false);
    assert.equal(getSlotStatus(val).label, "需身份验证");
    assert.equal(getSlotStatus(val).tone, "amber");

    const ineligibleGeneric = makeSlot({
      quota: { status: "ineligible", message: "generic restriction" },
    });
    assert.equal(getSlotStatus(ineligibleGeneric).label, "账号受限");

    const region = makeSlot({ quota: { status: "unsupported_region" } });
    assert.equal(getSlotStatus(region).label, "地区受限");

    assert.equal(getSlotStatus(makeSlot({ quota: { status: "auth_failed" } })).label, "授权失效");
    assert.equal(getSlotStatus(makeSlot({ quota: { status: "unauthorized" } })).label, "授权失效");
    assert.equal(getSlotStatus(makeSlot({ quota: { status: "error" } })).label, "异常");
  });
});

describe("getSlotQuotaSummary and getAvailableRotationGroups", () => {
  it("computes minPct ignoring missing buckets", () => {
    assert.deepEqual(getSlotQuotaSummary(undefined), {
      gemini5h: null,
      geminiWeekly: null,
      claude5h: null,
      claudeWeekly: null,
      minPct: null,
    });

    assert.deepEqual(
      getSlotQuotaSummary(
        makeSlot({
          quota: {
            status: "ok",
            gemini_5h: { pct: 80 },
            claude_weekly: { pct: 35.2 },
          },
        })
      ),
      {
        gemini5h: 80,
        geminiWeekly: null,
        claude5h: null,
        claudeWeekly: 35,
        minPct: 35,
      }
    );
  });

  it("skips slot 0, puts default first, and uses only healthy slots for counts and bestMinPct", () => {
    const groups = getAvailableRotationGroups([
      makeSlot({ slot: 0, rotation_group: "default", quota: { status: "ok", gemini_5h: { pct: 100 } } }),
      makeSlot({ slot: 1, rotation_group: "Pro", quota: { status: "ok", gemini_5h: { pct: 60 } } }),
      makeSlot({
        slot: 2,
        rotation_group: "Pro",
        quota: { status: "error", gemini_5h: { pct: 99 } },
      }),
      makeSlot({ slot: 3, rotation_group: "default", quota: { status: "ok", gemini_5h: { pct: 40 } } }),
      makeSlot({ slot: 4, rotation_group: "default", quota: { status: "ok", gemini_5h: { pct: 85 } } }),
    ]);

    assert.equal(groups.length, 2);
    assert.deepEqual(groups[0], {
      group: "default",
      totalCount: 2,
      loggedInCount: 2,
      bestMinPct: 85,
    });
    assert.deepEqual(groups[1], {
      group: "Pro",
      totalCount: 2,
      loggedInCount: 1,
      bestMinPct: 60,
    });
  });
});
