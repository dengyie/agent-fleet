import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  buildAuditExportFilename,
  formatAuditLogsCSV,
  sanitizeCSVCell,
} from "../src/components/settings/auditExport.ts";

describe("sanitizeCSVCell", () => {
  it("neutralizes spreadsheet formula prefixes and escapes CSV metacharacters", () => {
    assert.equal(sanitizeCSVCell("=CMD()"), "'=CMD()");
    assert.equal(sanitizeCSVCell("  =SUM(1)"), "'  =SUM(1)");
    assert.equal(sanitizeCSVCell("\n=CMD()"), '"\'\n=CMD()"');
    assert.equal(sanitizeCSVCell("+1+1"), "'+1+1");
    assert.equal(sanitizeCSVCell("-1"), "'-1");
    assert.equal(sanitizeCSVCell("@SUM(A1)"), "'@SUM(A1)");
    assert.equal(sanitizeCSVCell('hello, "world"\nline2'), '"hello, ""world""\nline2"');
    assert.equal(sanitizeCSVCell("plain"), "plain");
  });
});

describe("formatAuditLogsCSV", () => {
  it("formats header and rows with formula neutralization", () => {
    const csv = formatAuditLogsCSV([
      {
        id: 7,
        created_at: "2027-01-02T00:00:00Z",
        action: "session.rename",
        actor_name: "=ADMIN",
        remote_addr: "127.0.0.1",
        target_type: "session",
        target_id: "s-7",
        detail: { title: "New, \"Title\"" },
      },
    ]);

    const lines = csv.trimEnd().split("\n");
    assert.equal(lines[0], "id,created_at,action,actor_name,remote_addr,target_type,target_id,detail");
    assert.match(lines[1], /^7,2027-01-02T00:00:00Z,session\.rename,'=ADMIN,127\.0\.0\.1,session,s-7,"\{""title"":""New, \\""Title\\""""\}"$/);
  });
});

describe("buildAuditExportFilename", () => {
  it("uses YYYY-MM-DD prefix when valid and falls back otherwise", () => {
    assert.equal(buildAuditExportFilename("2027-01-02T03:04:05Z"), "audit-logs-2027-01-02.csv");
    assert.equal(buildAuditExportFilename("invalid"), "audit-logs-export.csv");
  });
});
