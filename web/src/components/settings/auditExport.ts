import type { AuditLogEntry } from "../../api/types";

export function sanitizeCSVCell(raw: string): string {
  const value = /^[ \t\r\n]*[=+\-@\t\r]/.test(raw) ? `'${raw}` : raw;
  if (/[",\n\r]/.test(value)) {
    return `"${value.replace(/"/g, '""')}"`;
  }
  return value;
}

export function formatAuditLogsCSV(entries: AuditLogEntry[]): string {
  const header = "id,created_at,action,actor_name,remote_addr,target_type,target_id,detail";
  const rows = entries.map((entry) => {
    let detailStr = "{}";
    try {
      detailStr = JSON.stringify(entry.detail ?? {});
    } catch {
      detailStr = "{}";
    }
    return [
      String(entry.id),
      entry.created_at || "",
      entry.action || "",
      entry.actor_name || "",
      entry.remote_addr || "",
      entry.target_type || "",
      entry.target_id || "",
      detailStr,
    ]
      .map(sanitizeCSVCell)
      .join(",");
  });
  return `${[header, ...rows].join("\n")}\n`;
}

export function buildAuditExportFilename(exportedAt?: string): string {
  const iso = (exportedAt || new Date().toISOString()).slice(0, 10);
  const datePart = /^\d{4}-\d{2}-\d{2}$/.test(iso) ? iso : "export";
  return `audit-logs-${datePart}.csv`;
}
