import type { SessionSummary } from "../../api/types";
import type { DiffLine } from "../ui/DiffViewer";
import type { DisplayBlock } from "./SessionTranscriptList";

function formatValueForFence(val: unknown): string {
  if (typeof val === "string") return val;
  try {
    return JSON.stringify(val, null, 2);
  } catch {
    return String(val);
  }
}

function formatDiffLines(lines: DiffLine[]): string {
  return lines
    .map((line) => {
      const prefix =
        line.type === "add" ? "+" : line.type === "remove" ? "-" : " ";
      return `${prefix}${line.content}`;
    })
    .join("\n");
}

function formatFence(content: string, lang = ""): string {
  const ticks = content.includes("```") ? "````" : "```";
  return `${ticks}${lang}\n${content}\n${ticks}`;
}

export function buildTranscriptExportFilename(
  session: Pick<SessionSummary, "id" | "title" | "engine">
): string {
  const rawTitle = (session.title || "").trim();
  const sanitized = rawTitle
    .replace(/[\x00-\x1f\x7f<>:"/\\|?*]+/g, "")
    .replace(/\s+/g, "-")
    .replace(/^[-.]+|[-.]+$/g, "")
    .slice(0, 60)
    .replace(/^[-.]+|[-.]+$/g, "");
  const base =
    sanitized || `session-${(session.id || session.engine || "transcript").slice(0, 12)}`;
  return `${base}.md`;
}

export function formatSessionTranscriptMarkdown(
  session: Pick<
    SessionSummary,
    | "id"
    | "title"
    | "engine"
    | "project"
    | "status"
    | "model"
    | "effort"
    | "mode"
    | "native_id"
    | "updated_at"
  >,
  blocks: DisplayBlock[],
  opts?: { nodeName?: string; exportedAt?: string }
): string {
  const heading = (session.title || session.engine || session.id).trim();
  const exportedAt = opts?.exportedAt ?? new Date().toISOString();

  const meta: string[] = [
    `- Session ID: \`${session.id}\``,
    `- Engine: \`${session.engine}\``,
  ];
  if (opts?.nodeName) meta.push(`- Node: ${opts.nodeName}`);
  if (session.project) meta.push(`- Project: \`${session.project}\``);
  if (session.model) meta.push(`- Model: \`${session.model}\``);
  if (session.effort) meta.push(`- Effort: \`${session.effort}\``);
  if (session.mode) meta.push(`- Mode: \`${session.mode}\``);
  meta.push(`- Status: \`${session.status}\``);
  if (session.native_id) meta.push(`- Native ID: \`${session.native_id}\``);
  meta.push(`- Exported At: \`${exportedAt}\``);

  const sections: string[] = [`# ${heading}`, "", ...meta];

  if (blocks.length === 0) {
    sections.push("", "_No transcript messages._");
    return `${sections.join("\n")}\n`;
  }

  for (const block of blocks) {
    sections.push("");
    switch (block.kind) {
      case "user": {
        const suffix = block.emittedAt ? ` (${block.emittedAt})` : "";
        sections.push(`## User${suffix}`, "", block.text);
        break;
      }
      case "steer": {
        const modePart = block.mode ? ` · ${block.mode}` : "";
        sections.push(`## User (Steer${modePart})`, "", block.text);
        break;
      }
      case "assistant": {
        sections.push("## Assistant", "", block.text);
        break;
      }
      case "thinking": {
        const dur =
          block.durationSeconds !== undefined
            ? ` (${block.durationSeconds}s)`
            : "";
        sections.push(
          `<details>`,
          `<summary>Reasoning${dur}</summary>`,
          "",
          block.text,
          "",
          `</details>`
        );
        break;
      }
      case "plan": {
        sections.push(`### Plan${block.title ? `: ${block.title}` : ""}`, "");
        for (const item of block.items) {
          const st = (item.status || "").toLowerCase();
          const checked = st === "completed" || st === "done";
          const statusSuffix =
            st && st !== "pending" && !checked ? ` (${item.status})` : "";
          sections.push(`- [${checked ? "x" : " "}] ${item.label}${statusSuffix}`);
        }
        break;
      }
      case "tool": {
        sections.push(`### Tool: ${block.name} (${block.status})`);
        if (block.args !== undefined && block.args !== "") {
          sections.push("", formatFence(formatValueForFence(block.args), "json"));
        }
        if (block.output !== undefined && block.output !== "") {
          const outText = formatValueForFence(block.output);
          sections.push("", formatFence(outText));
        }
        if (block.error) {
          sections.push("", formatFence(block.error));
        }
        break;
      }
      case "approval": {
        const desc = block.description ? ` — ${block.description}` : "";
        sections.push(
          `> **Approval** \`${block.toolName}\` (risk: ${block.risk}, status: ${block.status})${desc}`
        );
        break;
      }
      case "subagent": {
        const role = block.role ? ` (${block.role})` : "";
        const summary = block.summary ? `: ${block.summary}` : "";
        sections.push(
          `> **Subagent** \`${block.name}\`${role} [${block.status}]${summary}`
        );
        break;
      }
      case "diff": {
        sections.push(`### Diff${block.filename ? `: ${block.filename}` : ""}`);
        if (block.files && block.files.length > 0) {
          const body = block.files
            .map((file) => {
              const header = `--- ${file.filename}\n+++ ${file.filename}`;
              return `${header}\n${formatDiffLines(file.lines)}`;
            })
            .join("\n");
          sections.push("", formatFence(body, "diff"));
        } else if (block.lines && block.lines.length > 0) {
          sections.push("", formatFence(formatDiffLines(block.lines), "diff"));
        }
        break;
      }
      case "usage": {
        const cost =
          block.costUsd !== undefined ? `$${block.costUsd.toFixed(4)}` : "-";
        sections.push(
          `_Usage: in=${block.tokensIn ?? "-"}, out=${block.tokensOut ?? "-"}, cost=${cost}_`
        );
        break;
      }
      case "status": {
        sections.push(
          `> **${block.isError ? "Error" : "Status"}:** ${block.text}`
        );
        break;
      }
    }
  }

  return `${sections.join("\n")}\n`;
}
