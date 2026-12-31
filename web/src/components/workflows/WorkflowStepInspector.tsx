import React from "react";
import type { WorkflowStep } from "../../api/types";
import { formatEngine } from "../../utils/format";
import { Tag, type TagTone } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface WorkflowStepInspectorProps {
  step: WorkflowStep;
  statusTone: TagTone;
  nodeName: string;
  duration?: string;
  onClose: () => void;
}

export const WorkflowStepInspector: React.FC<WorkflowStepInspectorProps> = ({
  step,
  statusTone,
  nodeName,
  duration,
  onClose,
}) => {
  return (
    <div
      role="region"
      aria-label="步骤详情"
      className="rounded-xl border border-indigo-200 dark:border-indigo-800/70 bg-indigo-50/35 dark:bg-indigo-950/20 p-4 space-y-3"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
            {step.step_key && step.name && step.name !== step.step_key
              ? `${step.step_key} · ${step.name}`
              : step.name || step.step_key || `Step #${step.step_index + 1}`}
          </span>
          <Tag size="sm" tone={statusTone} label={step.status} />
          {step.engine && (
            <Tag size="sm" tone="sky" label={formatEngine(step.engine)} />
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="关闭步骤详情"
          className="rounded-lg p-1 text-zinc-400 hover:bg-zinc-200/70 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
        >
          <UiIcon name="x" size={14} />
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-zinc-600 dark:text-zinc-300 font-mono">
        <span>节点: {nodeName}</span>
        {step.command_id && <span>command_id: {step.command_id}</span>}
        {duration && <span>耗时: {duration}</span>}
      </div>

      {step.prompt && (
        <div className="space-y-1">
          <div className="text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
            Prompt
          </div>
          <pre className="max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-2.5 font-mono text-[11px] text-zinc-800 dark:text-zinc-200">
            {step.prompt}
          </pre>
        </div>
      )}

      {step.output !== undefined && step.output !== null && (
        <div className="space-y-1">
          <div className="text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
            Output
          </div>
          <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-2.5 font-mono text-[11px] text-zinc-800 dark:text-zinc-200">
            {typeof step.output === "string"
              ? step.output
              : JSON.stringify(step.output, null, 2)}
          </pre>
        </div>
      )}

      {step.error && (
        <div className="space-y-1">
          <div className="text-[11px] font-semibold text-rose-600 dark:text-rose-400">
            Error
          </div>
          <pre className="max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-rose-200 dark:border-rose-800/70 bg-rose-50 dark:bg-rose-950/40 p-2.5 font-mono text-[11px] text-rose-700 dark:text-rose-300">
            {step.error}
          </pre>
        </div>
      )}
    </div>
  );
};
