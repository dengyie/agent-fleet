import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { NodeRecord } from "../src/api/types.ts";
import { filterNodes } from "../src/components/fleet/fleetFilter.ts";

const sampleNodes: NodeRecord[] = [
  {
    id: "node-alpha",
    name: "Alpha Buildbox",
    status: "online",
    last_seen_at: "2027-01-02T00:00:00Z",
    telemetry: {
      os: "linux",
      arch: "amd64",
      hostname: "alpha-host",
      cpu_cores: 8,
      mem_total_bytes: 16e9,
      mem_used_bytes: 4e9,
      disk_total_bytes: 100e9,
      disk_used_bytes: 20e9,
      engines: { codex: true },
      projects: ["agent-fleet"],
      agent_version: "v6.9.16",
    },
  },
  {
    id: "node-beta",
    name: "Beta Windows",
    status: "offline",
    last_seen_at: "2027-01-01T00:00:00Z",
    telemetry: {
      os: "windows",
      arch: "amd64",
      hostname: "win-box",
      cpu_cores: 4,
      mem_total_bytes: 8e9,
      mem_used_bytes: 2e9,
      disk_total_bytes: 100e9,
      disk_used_bytes: 10e9,
      engines: { agy: true },
      projects: ["docs-site"],
      agent_version: "v6.9.16",
    },
  },
];

describe("filterNodes", () => {
  it("filters by status and keyword across name, hostname, os, and projects", () => {
    assert.equal(filterNodes(sampleNodes, { query: "", status: "all" }).length, 2);
    assert.deepEqual(
      filterNodes(sampleNodes, { query: "", status: "online" }).map((n) => n.id),
      ["node-alpha"]
    );
    assert.deepEqual(
      filterNodes(sampleNodes, { query: "", status: "offline" }).map((n) => n.id),
      ["node-beta"]
    );
    assert.deepEqual(
      filterNodes(sampleNodes, { query: "win-box", status: "all" }).map((n) => n.id),
      ["node-beta"]
    );
    assert.deepEqual(
      filterNodes(sampleNodes, { query: "agent-fleet", status: "online" }).map((n) => n.id),
      ["node-alpha"]
    );
    assert.equal(filterNodes(sampleNodes, { query: "agent-fleet", status: "offline" }).length, 0);
  });
});
