// Adapted from awesome-ui llms.txt #102 ClarifyQuestionCard
import React, { useEffect, useState } from "react";
import { UiIcon } from "./UiIcon";

export interface ClarifyQuestionOption {
  id: string;
  label: string;
  description?: string;
}

export interface ClarifyQuestionCardProps {
  question: string;
  title?: string;
  header?: string;
  value?: string;
  placeholder?: string;
  index?: number;
  total?: number;
  answered?: boolean;
  stepLabel?: string;
  options?: ClarifyQuestionOption[];
  multiSelect?: boolean;
  allowFreeform?: boolean;
  busy?: boolean;
  onAnswer?: (value: string, selectedOptionIds?: string[]) => void;
  onDismiss?: () => void;
  onPrev?: () => void;
  onNext?: () => void;
}

/**
 * ClarifyQuestionCard - human-in-the-loop clarification question with option selection,
 * optional freeform input, paging, and dismiss support.
 */
export function ClarifyQuestionCard({
  question,
  title,
  header,
  value = "",
  placeholder = "输入你的回复…",
  index = 1,
  total = 1,
  answered = false,
  stepLabel = "等待人工确认",
  options,
  multiSelect = false,
  allowFreeform = true,
  busy = false,
  onAnswer,
  onDismiss,
  onPrev,
  onNext,
}: ClarifyQuestionCardProps) {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [textValue, setTextValue] = useState(value);

  useEffect(() => {
    setTextValue(value);
  }, [value, question]);

  useEffect(() => {
    setSelectedIds([]);
  }, [question, options]);

  const hasOptions = Array.isArray(options) && options.length > 0;
  const showFreeform = !hasOptions || allowFreeform;
  const headingText = header || title || question;
  const bodyText = header || title ? question : undefined;

  const toggleOption = (optId: string) => {
    if (answered || busy) return;
    if (multiSelect) {
      setSelectedIds((prev) =>
        prev.includes(optId) ? prev.filter((id) => id !== optId) : [...prev, optId]
      );
    } else {
      setSelectedIds((prev) => (prev.includes(optId) && prev.length === 1 ? [] : [optId]));
    }
  };

  const trimmedText = textValue.trim();
  const canSubmit = !answered && !busy && (selectedIds.length > 0 || trimmedText.length > 0);

  const handleSubmit = () => {
    if (!canSubmit) return;
    const selectedLabels = hasOptions
      ? options
          .filter((o) => selectedIds.includes(o.id))
          .map((o) => o.label)
          .join(", ")
      : "";
    const answerText = trimmedText || selectedLabels;
    onAnswer?.(answerText, selectedIds.length > 0 ? selectedIds : undefined);
  };

  return (
    <div
      data-clarify-card
      className="w-full rounded-xl border border-amber-300/80 dark:border-amber-700/60 bg-white dark:bg-zinc-900 p-3.5 shadow-sm"
    >
      <div className="flex items-start gap-2.5">
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-amber-50 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300">
          <UiIcon name="info" size={14} />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-bold text-zinc-900 dark:text-zinc-50 break-words">
            {headingText}
          </p>
          {bodyText ? (
            <p className="mt-0.5 text-xs text-zinc-600 dark:text-zinc-300 whitespace-pre-wrap break-words">
              {bodyText}
            </p>
          ) : null}
        </div>
        {total > 1 ? (
          <span
            data-clarify-paging
            className="flex shrink-0 items-center gap-1 text-[11px] font-medium text-amber-700 dark:text-amber-300"
          >
            <button
              type="button"
              data-clarify-prev
              aria-label="上一条问题"
              onClick={() => onPrev?.()}
              className="rounded p-0.5 transition-colors hover:bg-amber-50 dark:hover:bg-amber-950/60"
            >
              <UiIcon name="chevron-left" size={13} />
            </button>
            <span>
              {index} / {total}
            </span>
            <button
              type="button"
              data-clarify-next
              aria-label="下一条问题"
              onClick={() => onNext?.()}
              className="rounded p-0.5 transition-colors hover:bg-amber-50 dark:hover:bg-amber-950/60"
            >
              <UiIcon name="chevron-right" size={13} />
            </button>
          </span>
        ) : null}
      </div>

      {hasOptions && !answered && (
        <div className="mt-2.5 space-y-1.5" role={multiSelect ? "group" : "radiogroup"}>
          {options.map((opt) => {
            const active = selectedIds.includes(opt.id);
            return (
              <button
                key={opt.id}
                type="button"
                disabled={busy}
                aria-pressed={active}
                onClick={() => toggleOption(opt.id)}
                className={`flex w-full items-start gap-2.5 rounded-lg border px-3 py-2 text-left transition-colors disabled:opacity-50 ${
                  active
                    ? "border-indigo-500 bg-indigo-50/80 dark:bg-indigo-950/40 text-indigo-950 dark:text-indigo-100"
                    : "border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 text-zinc-800 dark:text-zinc-200 hover:border-zinc-300 dark:hover:border-zinc-700"
                }`}
              >
                <span
                  className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center border text-[10px] ${
                    multiSelect ? "rounded" : "rounded-full"
                  } ${
                    active
                      ? "border-indigo-600 bg-indigo-600 text-white"
                      : "border-zinc-300 dark:border-zinc-600 bg-white dark:bg-zinc-900"
                  }`}
                >
                  {active && <UiIcon name="check" size={10} />}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-xs font-semibold break-words">{opt.label}</span>
                  {opt.description && (
                    <span className="mt-0.5 block text-[11px] text-zinc-500 dark:text-zinc-400 break-words">
                      {opt.description}
                    </span>
                  )}
                </span>
              </button>
            );
          })}
        </div>
      )}

      {answered ? (
        <p
          data-clarify-value
          className="mt-2.5 rounded-md bg-zinc-100 px-3 py-2 text-xs text-zinc-700 dark:bg-zinc-800 dark:text-zinc-200"
        >
          {value || "—"}
        </p>
      ) : (
        showFreeform && (
          <input
            type="text"
            value={textValue}
            disabled={busy}
            placeholder={placeholder}
            data-clarify-input
            onChange={(e) => setTextValue(e.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                event.preventDefault();
                handleSubmit();
              }
            }}
            className="mt-2.5 w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 placeholder:text-zinc-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 dark:text-zinc-50 disabled:opacity-50"
          />
        )
      )}

      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
        <p
          data-clarify-step
          className="flex items-center gap-1.5 text-[11px] text-zinc-500 dark:text-zinc-400"
        >
          <UiIcon name="check" size={12} className="text-emerald-500 shrink-0" />
          <span>{stepLabel}</span>
        </p>

        {!answered && (
          <div className="flex items-center gap-2">
            {onDismiss && (
              <button
                type="button"
                disabled={busy}
                onClick={onDismiss}
                className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-50"
              >
                暂不回复 / 忽略
              </button>
            )}
            <button
              type="button"
              disabled={!canSubmit}
              onClick={handleSubmit}
              className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3 py-1 text-[11px] font-semibold text-white disabled:opacity-40 transition-colors"
            >
              {busy ? (
                <UiIcon name="loader" size={11} className="animate-spin" />
              ) : (
                <UiIcon name="send" size={11} />
              )}
              <span>提交回复</span>
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

export default ClarifyQuestionCard;
