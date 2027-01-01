import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  buildUsageExportFilename,
  formatUsageBucketsCSV,
  sanitizeUsageCSVCell,
} from "../src/components/settings/usageExport.ts";

describe("sanitizeUsageCSVCell", () => {
  it("neutralizes leading formula triggers and quotes CSV metacharacters", () => {
    assert.equal(sanitizeUsageCSVCell("=SUM(A1)"), "'=SUM(A1)");
    assert.equal(sanitizeUsageCSVCell("  +cmd"), "'  +cmd");
    assert.equal(sanitizeUsageCSVCell("-1"), "'-1");
    assert.equal(sanitizeUsageCSVCell("@evil"), "'@evil");
    assert.equal(sanitizeUsageCSVCell('a,"b"'), '"a,""b"""');
    assert.equal(sanitizeUsageCSVCell("gpt-4o"), "gpt-4o");
  });
});

describe("formatUsageBucketsCSV", () => {
  it("formats header, raw numeric columns, total_tokens, and formula-safe keys", () => {
    const csv = formatUsageBucketsCSV(
      [
        {
          key: "=HYPERLINK(1)",
          requests: 12,
          tokens_in: 1000,
          tokens_out: 250,
          cost_usd: 0.1234567,
        },
        {
          key: "",
          requests: 3,
          tokens_in: 10,
          tokens_out: 5,
          cost_usd: 0,
        },
      ],
      "by_provider"
    );
    const lines = csv.split("\r\n");
    assert.equal(
      lines[0],
      "dimension,key,requests,tokens_in,tokens_out,total_tokens,cost_usd"
    );
    assert.equal(lines[1], "by_provider,'=HYPERLINK(1),12,1000,250,1250,0.123457");
    assert.equal(lines[2], "by_provider,(hub / local),3,10,5,15,0.000000");
  });

  it("emits only header when buckets are empty", () => {
    assert.equal(
      formatUsageBucketsCSV([], "by_model"),
      "dimension,key,requests,tokens_in,tokens_out,total_tokens,cost_usd"
    );
  });
});

describe("buildUsageExportFilename", () => {
  it("builds deterministic filename with dimension, days, and ISO date", () => {
    assert.equal(
      buildUsageExportFilename(30, "by_provider", new Date("2027-01-02T03:04:05Z")),
      "usage-by_provider-30d-2027-01-02.csv"
    );
    assert.equal(
      buildUsageExportFilename(7, "by/model!", new Date("invalid")),
      "usage-bymodel-7d-export.csv"
    );
  });
});
