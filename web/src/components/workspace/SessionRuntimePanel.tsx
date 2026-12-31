import React, { useId } from "react";
import { UiIcon } from "../ui/UiIcon";

const BASE_EFFORT_OPTIONS = ["low", "medium", "high", "xhigh"] as const;
const BASE_MODE_OPTIONS = [
  "full-access",
  "auto",
  "confirm",
  "code",
  "plan",
  "ask",
] as const;

export interface SessionRuntimePanelProps {
  sessionModel?: string;
  sessionEffort?: string;
  sessionMode?: string;
  modelOverride: string;
  effortOverride: string;
  modeOverride: string;
  hasChanges: boolean;
  isSaving: boolean;
  feedback: { text: string; isError?: boolean } | null;
  onModelChange: (val: string) => void;
  onEffortChange: (val: string) => void;
  onModeChange: (val: string) => void;
  onReset: () => void;
  onSave: (body: { model?: string; effort?: string; mode?: string }) => void;
}

export const SessionRuntimePanel: React.FC<SessionRuntimePanelProps> = ({
  sessionModel,
  sessionEffort,
  sessionMode,
  modelOverride,
  effortOverride,
  modeOverride,
  hasChanges,
  isSaving,
  feedback,
  onModelChange,
  onEffortChange,
  onModeChange,
  onReset,
  onSave,
}) => {
  const fieldBaseId = useId();
  const trimmedModel = modelOverride.trim();
  const trimmedEffort = effortOverride.trim();
  const trimmedMode = modeOverride.trim();

  const effortOptions: string[] = [...BASE_EFFORT_OPTIONS];
  if (trimmedEffort && !effortOptions.includes(trimmedEffort)) {
    effortOptions.push(trimmedEffort);
  }
  const modeOptions: string[] = [...BASE_MODE_OPTIONS];
  if (sessionMode?.trim() && !modeOptions.includes(sessionMode.trim())) {
    modeOptions.push(sessionMode.trim());
  }
  if (trimmedMode && !modeOptions.includes(trimmedMode)) {
    modeOptions.push(trimmedMode);
  }

  return (
    <div className="mx-auto mb-2 max-w-4xl rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/80 dark:bg-zinc-950/60 p-2.5 text-xs space-y-2">
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
        <div>
          <label
            htmlFor={`${fieldBaseId}-model`}
            className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1"
          >
            Model 覆盖
          </label>
          <input
            id={`${fieldBaseId}-model`}
            type="text"
            value={modelOverride}
            onChange={(e) => onModelChange(e.target.value)}
            placeholder="默认模型"
            className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 font-mono text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          />
        </div>
        <div>
          <label
            htmlFor={`${fieldBaseId}-effort`}
            className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1"
          >
            Effort 覆盖
          </label>
          <select
            id={`${fieldBaseId}-effort`}
            value={effortOverride}
            onChange={(e) => onEffortChange(e.target.value)}
            className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          >
            <option value="">默认</option>
            {effortOptions.map((opt) => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label
            htmlFor={`${fieldBaseId}-mode`}
            className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1"
          >
            Mode 覆盖
          </label>
          <select
            id={`${fieldBaseId}-mode`}
            value={modeOverride}
            onChange={(e) => onModeChange(e.target.value)}
            className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          >
            <option value="">默认</option>
            {modeOptions.map((opt) => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 pt-1.5 border-t border-zinc-200/70 dark:border-zinc-800/70">
        <div className="min-h-[18px] flex items-center gap-1.5 text-[11px]">
          {feedback && (
            <span
              role={feedback.isError ? "alert" : "status"}
              className={`inline-flex items-center gap-1 ${
                feedback.isError
                  ? "text-rose-600 dark:text-rose-400"
                  : "text-emerald-600 dark:text-emerald-400"
              }`}
            >
              <UiIcon
                name={feedback.isError ? "alert-triangle" : "check-circle"}
                size={12}
              />
              <span>{feedback.text}</span>
            </span>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={!hasChanges || isSaving}
            onClick={onReset}
            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-45 disabled:pointer-events-none"
          >
            <UiIcon name="refresh" size={11} />
            <span>重置</span>
          </button>
          <button
            type="button"
            disabled={!hasChanges || isSaving}
            onClick={() => {
              const body: { model?: string; effort?: string; mode?: string } = {};
              if (trimmedModel !== (sessionModel ?? "").trim()) {
                body.model = trimmedModel;
              }
              if (trimmedEffort !== (sessionEffort ?? "").trim()) {
                body.effort = trimmedEffort;
              }
              if (trimmedMode !== (sessionMode ?? "").trim()) {
                body.mode = trimmedMode;
              }
              onSave(body);
            }}
            className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors disabled:opacity-45 disabled:pointer-events-none"
          >
            {isSaving ? (
              <UiIcon name="loader" size={11} className="animate-spin" />
            ) : (
              <UiIcon name="check" size={11} />
            )}
            <span>保存参数</span>
          </button>
        </div>
      </div>
    </div>
  );
};
