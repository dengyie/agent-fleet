import type { Engine, SessionSummary } from "../../api/types";

export interface SessionCloneDraft {
  node_id: string;
  engine: Engine;
  project: string;
  use_worktree: boolean;
  agy_mode: "slot" | "group";
  account_slot?: number;
  rotation_group: string;
  model: string;
  effort: string;
  mode: string;
  title: string;
}

export function buildSessionCloneDraft(
  session: Pick<
    SessionSummary,
    | "node_id"
    | "engine"
    | "project"
    | "use_worktree"
    | "account_slot"
    | "rotation_group"
    | "model"
    | "effort"
    | "mode"
    | "title"
  >
): SessionCloneDraft {
  const rawTitle = (session.title || "").trim();
  const baseTitle = rawTitle.endsWith(" (副本)")
    ? rawTitle.slice(0, -" (副本)".length).trim()
    : rawTitle;
  const title = baseTitle ? `${baseTitle} (副本)` : "";
  const rotationGroup = (session.rotation_group || "").trim();
  const accountSlot =
    typeof session.account_slot === "number" && session.account_slot > 0
      ? session.account_slot
      : undefined;

  return {
    node_id: session.node_id || "",
    engine: session.engine,
    project: session.project || "",
    use_worktree: Boolean(session.use_worktree),
    agy_mode: rotationGroup ? "group" : "slot",
    account_slot: accountSlot,
    rotation_group: rotationGroup,
    model: session.model || "",
    effort: session.effort || "",
    mode: session.mode || "",
    title,
  };
}
