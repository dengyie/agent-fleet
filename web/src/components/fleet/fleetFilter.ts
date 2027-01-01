import type { NodeRecord } from "../../api/types";

export type NodeStatusFilter = "all" | "online" | "offline";

export interface NodeFilterCriteria {
  query: string;
  status: NodeStatusFilter;
}

export function filterNodes(
  nodes: NodeRecord[],
  criteria: NodeFilterCriteria
): NodeRecord[] {
  const q = criteria.query.trim().toLowerCase();
  return nodes.filter((node) => {
    if (criteria.status === "online" && node.status !== "online") return false;
    if (criteria.status === "offline" && node.status === "online") return false;
    if (!q) return true;
    const tel = node.telemetry;
    const haystack = [
      node.id,
      node.name,
      tel?.hostname ?? "",
      tel?.os ?? "",
      tel?.arch ?? "",
      tel?.agent_version ?? "",
      ...(tel?.projects ?? []),
      ...(tel?.project_roots ?? []).map((r) => r.name),
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  });
}
