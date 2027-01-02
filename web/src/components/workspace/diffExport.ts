export function buildDiffPatchFilename(
  sessionId: string,
  turnIndex?: number
): string {
  const safeId =
    sessionId
      .trim()
      .replace(/[^a-zA-Z0-9_-]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 48) || "session";
  const hasTurn =
    typeof turnIndex === "number" && Number.isFinite(turnIndex) && turnIndex > 0;
  return hasTurn
    ? `session-${safeId}-turn-${Math.floor(turnIndex)}.patch`
    : `session-${safeId}.patch`;
}

export function normalizeDiffPatchContent(patch?: string | null): string {
  if (!patch) return "";
  const trimmed = patch.trimEnd();
  if (!trimmed) return "";
  return `${trimmed}\n`;
}
