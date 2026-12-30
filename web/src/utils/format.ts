import type { Engine } from "../api/types";

export const ENGINE_LABELS: Record<string, string> = {
  claude_code: "Claude Code",
  codex: "Codex",
  zcode: "ZCode",
  agy: "AGY",
  hermes: "Hermes",
  pi: "Pi",
  generic: "Generic",
};

export const SELECTABLE_ENGINES: Engine[] = [
  "claude_code",
  "codex",
  "zcode",
  "agy",
  "hermes",
];

export function formatEngine(engine: string): string {
  return ENGINE_LABELS[engine] || engine;
}

export function formatBytes(bytes?: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val >= 10 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

export function formatRelativeTime(iso?: string): string {
  if (!iso) return "未知";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso;
  const rawDiffSec = Math.floor((Date.now() - ts) / 1000);
  if (rawDiffSec < -10) {
    const absSec = Math.abs(rawDiffSec);
    if (absSec < 60) return `${absSec}秒后`;
    const diffMin = Math.floor(absSec / 60);
    if (diffMin < 60) return `${diffMin}分钟后`;
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) return `${diffHr}小时后`;
    const diffDay = Math.floor(diffHr / 24);
    return `${diffDay}天后`;
  }
  const diffSec = Math.max(0, rawDiffSec);
  if (diffSec < 10) return "刚刚";
  if (diffSec < 60) return `${diffSec}秒前`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}分钟前`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}小时前`;
  const diffDay = Math.floor(diffHr / 24);
  return `${diffDay}天前`;
}

export function formatUptime(seconds?: number): string {
  if (!seconds || seconds <= 0) return "0m";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${mins}m`;
  return `${mins}m`;
}

export function calcPercent(used?: number, total?: number): number {
  if (!used || !total || total <= 0) return 0;
  return Math.min(100, Math.max(0, Math.round((used / total) * 100)));
}

export function createClientToken(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `tok_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}
