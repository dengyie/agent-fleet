// Adapted from awesome-ui llms.txt #30 AgentTaskChecklist
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export type AgentTaskStatus = "pending" | "active" | "done" | "error" | "skipped";

export interface AgentTaskItem {
  id: string | number;
  label: string;
  status: AgentTaskStatus | string;
}

export interface AgentTaskChecklistProps {
  items: AgentTaskItem[];
  title?: string;
  onToggle?: (id: string | number) => void;
  className?: string;
}

function normalizeTaskStatus(raw?: string): AgentTaskStatus {
  switch ((raw || "pending").toLowerCase()) {
    case "done":
    case "completed":
    case "succeeded":
    case "success":
      return "done";
    case "active":
    case "in_progress":
    case "running":
      return "active";
    case "error":
    case "failed":
      return "error";
    case "skipped":
    case "cancelled":
      return "skipped";
    default:
      return "pending";
  }
}

const STATUS_ICON: Record<AgentTaskStatus, { icon: UiIconName; cls: string }> = {
  pending: { icon: "square", cls: "text-zinc-300 dark:text-zinc-600" },
  active: { icon: "loader", cls: "text-indigo-500 animate-spin" },
  done: { icon: "check-circle", cls: "text-emerald-500" },
  error: { icon: "circle-x", cls: "text-rose-500" },
  skipped: { icon: "minus", cls: "text-zinc-400 dark:text-zinc-500" },
};

export const AgentTaskChecklist: React.FC<AgentTaskChecklistProps> = React.memo(({
  items = [],
  title = "执行计划",
  onToggle,
  className = "",
}) => {
  const doneCount = items.filter((i) => normalizeTaskStatus(i.status) === "done").length;

  return (
    <div
      className={`rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 overflow-hidden ${className}`}
    >
      <div className="flex items-center gap-2 px-3.5 py-2 border-b border-zinc-100 dark:border-zinc-800 text-xs font-semibold text-zinc-800 dark:text-zinc-200">
        <UiIcon name="layers" size={14} className="text-zinc-400 shrink-0" />
        <span className="truncate">{title}</span>
        <span className="ml-auto text-[11px] font-mono font-normal text-zinc-400 shrink-0">
          {doneCount}/{items.length}
        </span>
      </div>
      <ul className="p-1.5 space-y-0.5">
        {items.map((item) => {
          const norm = normalizeTaskStatus(item.status);
          const meta = STATUS_ICON[norm] || STATUS_ICON.pending;
          const isDone = norm === "done";
          return (
            <li key={item.id}>
              <div
                role={onToggle ? "button" : undefined}
                tabIndex={onToggle ? 0 : undefined}
                onClick={onToggle ? () => onToggle(item.id) : undefined}
                onKeyDown={
                  onToggle
                    ? (e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          onToggle(item.id);
                        }
                      }
                    : undefined
                }
                className={`flex items-start gap-2.5 px-2.5 py-1.5 rounded-lg text-xs transition-colors ${
                  onToggle ? "cursor-pointer hover:bg-zinc-50 dark:hover:bg-zinc-800/60" : ""
                } ${isDone ? "text-zinc-400 dark:text-zinc-500" : "text-zinc-700 dark:text-zinc-300"}`}
              >
                <UiIcon name={meta.icon} size={14} className={`shrink-0 mt-0.5 ${meta.cls}`} />
                <span className={`flex-1 min-w-0 break-words ${isDone ? "line-through" : ""}`}>
                  {item.label}
                </span>
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
});

AgentTaskChecklist.displayName = "AgentTaskChecklist";

export default AgentTaskChecklist;
