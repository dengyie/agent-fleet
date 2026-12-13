import type { AGYQuotaBucket, AGYSlotSummary } from "../../api/types";
import type { TagTone } from "../ui/Tag";

export const AGY_SLOT_NUMBERS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10] as const;
export const AGY_ALL_SLOTS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10] as const;

export const PRESET_ROTATION_GROUPS = ["default", "Pro", "Free"] as const;

export function clampQuotaPct(pct?: number): number {
  if (typeof pct !== "number" || Number.isNaN(pct)) return 0;
  return Math.min(100, Math.max(0, Math.round(pct)));
}

export function quotaBarColorClass(pct: number): string {
  if (pct >= 50) return "bg-emerald-500";
  if (pct >= 20) return "bg-amber-500";
  return "bg-rose-500";
}

export function quotaTextColorClass(pct: number): string {
  if (pct >= 50) return "text-emerald-600 dark:text-emerald-400";
  if (pct >= 20) return "text-amber-600 dark:text-amber-400";
  return "text-rose-600 dark:text-rose-400";
}

export function quotaTone(pct: number): TagTone {
  if (pct >= 50) return "emerald";
  if (pct >= 20) return "amber";
  return "rose";
}

export function formatResetCountdown(resetTime?: string): string | null {
  if (!resetTime) return null;
  const trimmed = resetTime.trim();
  if (!trimmed) return null;

  const ts = Date.parse(trimmed);
  if (Number.isNaN(ts)) {
    return trimmed;
  }

  const diffMs = ts - Date.now();
  if (diffMs <= 0) return "即将重置";

  const totalMins = Math.floor(diffMs / 60000);
  const days = Math.floor(totalMins / (60 * 24));
  const hours = Math.floor((totalMins % (60 * 24)) / 60);
  const mins = totalMins % 60;

  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${mins}m`;
  return `${Math.max(1, mins)}m`;
}

export interface SlotStatusInfo {
  kind: "logged_in" | "ineligible" | "error" | "logged_out";
  tone: "emerald" | "amber" | "rose" | "neutral";
  label: string;
  dotClass: string;
  textClass: string;
}

export function isHealthyAGYSlot(slot?: AGYSlotSummary): boolean {
  if (!slot?.logged_in) return false;
  const st = slot.quota?.status?.toLowerCase() ?? "";
  return (
    st !== "ineligible" &&
    st !== "unsupported_region" &&
    st !== "auth_failed" &&
    st !== "unauthorized" &&
    st !== "error"
  );
}

export function isTOSDisabledSlot(slot?: AGYSlotSummary): boolean {
  if ((slot?.quota?.status?.trim().toLowerCase() ?? "") !== "ineligible") {
    return false;
  }
  const msg = (slot?.quota?.message ?? "").toLowerCase();
  return (
    msg.includes("terms of service") ||
    msg.includes("tos_disabled") ||
    msg.includes("submit an appeal") ||
    msg.includes("account_suspended") ||
    msg.includes("account_disabled") ||
    msg.includes("disabled in this account")
  );
}

export function isValidationRequiredSlot(slot?: AGYSlotSummary): boolean {
  if ((slot?.quota?.status?.trim().toLowerCase() ?? "") !== "ineligible") {
    return false;
  }
  const msg = (slot?.quota?.message ?? "").toLowerCase();
  return (
    msg.includes("validation_required") ||
    msg.includes("verify your google account") ||
    msg.includes("verify your account")
  );
}

export function getSlotStatus(slot?: AGYSlotSummary): SlotStatusInfo {
  if (!slot || !slot.logged_in) {
    return {
      kind: "logged_out",
      tone: "neutral",
      label: "未登录",
      dotClass: "bg-zinc-300 dark:bg-zinc-600",
      textClass: "text-zinc-400 dark:text-zinc-500",
    };
  }

  const quotaStatus = slot.quota?.status?.trim().toLowerCase() ?? "";
  if (quotaStatus === "ineligible") {
    if (isTOSDisabledSlot(slot)) {
      return {
        kind: "ineligible",
        tone: "rose",
        label: "ToS 封禁",
        dotClass: "bg-rose-500",
        textClass: "text-rose-600 dark:text-rose-400",
      };
    }
    if (isValidationRequiredSlot(slot)) {
      return {
        kind: "ineligible",
        tone: "amber",
        label: "需身份验证",
        dotClass: "bg-amber-500",
        textClass: "text-amber-600 dark:text-amber-400",
      };
    }
    return {
      kind: "ineligible",
      tone: "amber",
      label: "账号受限",
      dotClass: "bg-amber-500",
      textClass: "text-amber-600 dark:text-amber-400",
    };
  }
  if (quotaStatus === "unsupported_region") {
    return {
      kind: "ineligible",
      tone: "amber",
      label: "地区受限",
      dotClass: "bg-amber-500",
      textClass: "text-amber-600 dark:text-amber-400",
    };
  }
  if (quotaStatus === "auth_failed" || quotaStatus === "unauthorized") {
    return {
      kind: "error",
      tone: "rose",
      label: "授权失效",
      dotClass: "bg-rose-500",
      textClass: "text-rose-600 dark:text-rose-400",
    };
  }
  if (quotaStatus === "error") {
    return {
      kind: "error",
      tone: "rose",
      label: "异常",
      dotClass: "bg-rose-500",
      textClass: "text-rose-600 dark:text-rose-400",
    };
  }

  return {
    kind: "logged_in",
    tone: "emerald",
    label: "已登录",
    dotClass: "bg-emerald-500",
    textClass: "text-emerald-600 dark:text-emerald-400",
  };
}

export function getBucketPct(bucket?: AGYQuotaBucket): number | null {
  if (!bucket || typeof bucket.pct !== "number" || Number.isNaN(bucket.pct)) {
    return null;
  }
  return clampQuotaPct(bucket.pct);
}

export function getSlotQuotaSummary(slot?: AGYSlotSummary): {
  gemini5h: number | null;
  geminiWeekly: number | null;
  claude5h: number | null;
  claudeWeekly: number | null;
  minPct: number | null;
} {
  const q = slot?.quota;
  const gemini5h = getBucketPct(q?.gemini_5h);
  const geminiWeekly = getBucketPct(q?.gemini_weekly);
  const claude5h = getBucketPct(q?.claude_5h);
  const claudeWeekly = getBucketPct(q?.claude_weekly);

  const present = [gemini5h, geminiWeekly, claude5h, claudeWeekly].filter(
    (v): v is number => v !== null
  );
  const minPct = present.length > 0 ? Math.min(...present) : null;

  return {
    gemini5h,
    geminiWeekly,
    claude5h,
    claudeWeekly,
    minPct,
  };
}

export interface RotationGroupOption {
  group: string;
  totalCount: number;
  loggedInCount: number;
  bestMinPct: number | null;
}

export function getAvailableRotationGroups(
  slots?: AGYSlotSummary[]
): RotationGroupOption[] {
  const map = new Map<string, RotationGroupOption>();
  for (const s of slots ?? []) {
    if (s.slot === 0) continue;
    const g = s.rotation_group?.trim();
    if (!g) continue;
    const existing = map.get(g) ?? {
      group: g,
      totalCount: 0,
      loggedInCount: 0,
      bestMinPct: null,
    };
    existing.totalCount += 1;
    if (isHealthyAGYSlot(s)) {
      existing.loggedInCount += 1;
      const { minPct } = getSlotQuotaSummary(s);
      if (minPct !== null) {
        existing.bestMinPct =
          existing.bestMinPct === null ? minPct : Math.max(existing.bestMinPct, minPct);
      }
    }
    map.set(g, existing);
  }
  const defaultOption = map.get("default");
  if (!defaultOption) {
    return Array.from(map.values());
  }
  const rest: RotationGroupOption[] = [];
  for (const [key, val] of map.entries()) {
    if (key !== "default") {
      rest.push(val);
    }
  }
  return [defaultOption, ...rest];
}
