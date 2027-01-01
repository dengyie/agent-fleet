import type { UsageBucket } from "../../api/types";

export function sanitizeUsageCSVCell(value: unknown): string {
  const raw = value === null || value === undefined ? "" : String(value);
  const needsFormulaGuard = /^[ \t\r\n]*[=+\-@\t\r]/.test(raw);
  const guarded = needsFormulaGuard ? `'${raw}` : raw;
  if (/[",\r\n]/.test(guarded)) {
    return `"${guarded.replace(/"/g, '""')}"`;
  }
  return guarded;
}

export function formatUsageBucketsCSV(
  buckets: UsageBucket[],
  dimensionLabel: string
): string {
  const header = "dimension,key,requests,tokens_in,tokens_out,total_tokens,cost_usd";
  const rows = buckets.map((b) => {
    const key = b.key || "(hub / local)";
    const tokensIn = Number.isFinite(b.tokens_in) ? b.tokens_in : 0;
    const tokensOut = Number.isFinite(b.tokens_out) ? b.tokens_out : 0;
    const totalTokens = tokensIn + tokensOut;
    const requests = Number.isFinite(b.requests) ? b.requests : 0;
    const cost = Number.isFinite(b.cost_usd) ? b.cost_usd : 0;
    return [
      sanitizeUsageCSVCell(dimensionLabel),
      sanitizeUsageCSVCell(key),
      String(requests),
      String(tokensIn),
      String(tokensOut),
      String(totalTokens),
      cost.toFixed(6),
    ].join(",");
  });
  return [header, ...rows].join("\r\n");
}

export function buildUsageExportFilename(
  days: number,
  dim: string,
  now: Date = new Date()
): string {
  const safeDim = dim.replace(/[^a-zA-Z0-9_-]/g, "") || "usage";
  const safeDays = Number.isFinite(days) && days > 0 ? Math.floor(days) : 30;
  const iso = Number.isNaN(now.getTime()) ? "" : now.toISOString().slice(0, 10);
  const datePart = /^\d{4}-\d{2}-\d{2}$/.test(iso) ? iso : "export";
  return `usage-${safeDim}-${safeDays}d-${datePart}.csv`;
}
