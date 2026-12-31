import React from "react";
import type { PendingApproval, QuestionRequest } from "../../api/types";
import { ClarifyQuestionCard } from "../ui/ClarifyQuestionCard";
import { ToolApprovalCard } from "../ui/ToolApprovalCard";
import { UiIcon } from "../ui/UiIcon";
import { formatApprovalArgs } from "./sessionBlocks";

export interface SteerFeedbackState {
  text: string;
  tone: "emerald" | "amber" | "indigo" | "rose";
}

export interface SessionInteractionBarProps {
  sessionId: string;
  activeQuestion: QuestionRequest | null;
  safeQuestionIndex: number;
  totalQuestions: number;
  questionError: string | null;
  answerQuestionPending: boolean;
  onClearQuestionError: () => void;
  onPrevQuestion: () => void;
  onNextQuestion: () => void;
  onAnswerQuestion: (
    requestId: string,
    answerText: string,
    selectedOptionIds?: string[]
  ) => void;
  onDismissQuestion: (requestId: string) => void;
  pendingApprovals: PendingApproval[];
  approvalError: string | null;
  approvePending: boolean;
  pendingApprovalReqId: string | null;
  onClearApprovalError: () => void;
  onApprove: (requestId: string, approved: boolean) => void;
  steerFeedback: SteerFeedbackState | null;
  onClearSteerFeedback: () => void;
  composerError: string | null;
}

export const SessionInteractionBar: React.FC<SessionInteractionBarProps> = ({
  activeQuestion,
  safeQuestionIndex,
  totalQuestions,
  questionError,
  answerQuestionPending,
  onClearQuestionError,
  onPrevQuestion,
  onNextQuestion,
  onAnswerQuestion,
  onDismissQuestion,
  pendingApprovals,
  approvalError,
  approvePending,
  pendingApprovalReqId,
  onClearApprovalError,
  onApprove,
  steerFeedback,
  onClearSteerFeedback,
  composerError,
}) => {
  return (
    <>
      {(activeQuestion || questionError) && (
        <div className="mx-auto mb-2.5 max-w-4xl space-y-2">
          {questionError && (
            <div className="flex items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
              <div className="flex items-center gap-1.5 min-w-0">
                <UiIcon name="alert-triangle" size={13} className="shrink-0" />
                <span className="truncate">{questionError}</span>
              </div>
              <button
                type="button"
                onClick={onClearQuestionError}
                className="rounded p-0.5 hover:bg-rose-100 dark:hover:bg-rose-900/40"
              >
                <UiIcon name="x" size={12} />
              </button>
            </div>
          )}

          {activeQuestion && (
            <ClarifyQuestionCard
              header={activeQuestion.header || "Agent 请求澄清 / 确认"}
              question={activeQuestion.prompt}
              options={activeQuestion.options}
              multiSelect={activeQuestion.multi_select}
              allowFreeform={activeQuestion.allow_freeform !== false}
              index={safeQuestionIndex + 1}
              total={totalQuestions}
              busy={answerQuestionPending}
              stepLabel="回答后将立即注入当前 Agent 会话"
              onPrev={onPrevQuestion}
              onNext={onNextQuestion}
              onAnswer={(answerText, selectedOptionIds) =>
                onAnswerQuestion(activeQuestion.request_id, answerText, selectedOptionIds)
              }
              onDismiss={() => onDismissQuestion(activeQuestion.request_id)}
            />
          )}
        </div>
      )}

      {(pendingApprovals.length > 0 || approvalError) && (
        <div className="mx-auto mb-2.5 max-w-4xl space-y-2">
          {approvalError && (
            <div className="flex items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
              <div className="flex items-center gap-1.5 min-w-0">
                <UiIcon name="alert-triangle" size={13} className="shrink-0" />
                <span className="truncate">{approvalError}</span>
              </div>
              <button
                type="button"
                onClick={onClearApprovalError}
                className="rounded p-0.5 hover:bg-rose-100 dark:hover:bg-rose-900/40"
              >
                <UiIcon name="x" size={12} />
              </button>
            </div>
          )}

          {pendingApprovals.length > 0 && (
            <div className="max-h-72 overflow-y-auto space-y-2">
              {pendingApprovals.map((ap) => {
                const descParts = [
                  ap.risk_level === "medium" ? "[中等风险]" : "",
                  ap.command ? `命令: ${ap.command}` : "",
                  ap.summary || "",
                ].filter(Boolean);
                const isBusy =
                  approvePending && pendingApprovalReqId === ap.request_id;
                return (
                  <ToolApprovalCard
                    key={ap.request_id}
                    toolName={ap.tool_name || ap.tool || "tool"}
                    description={descParts.join(" · ") || "等待人工审批"}
                    args={formatApprovalArgs(ap)}
                    risk={ap.risk_level === "high" ? "high" : "low"}
                    status="pending"
                    approveLabel="批准"
                    rejectLabel="拒绝"
                    disabled={isBusy}
                    onApprove={() => onApprove(ap.request_id, true)}
                    onReject={() => onApprove(ap.request_id, false)}
                  />
                );
              })}
            </div>
          )}
        </div>
      )}

      {steerFeedback && (
        <div
          role="status"
          className={`mx-auto mb-2 max-w-4xl flex items-center justify-between gap-2 rounded-xl border px-3 py-1.5 text-xs ${
            steerFeedback.tone === "emerald"
              ? "border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300"
              : steerFeedback.tone === "amber"
                ? "border-amber-200 dark:border-amber-800/60 bg-amber-50 dark:bg-amber-950/30 text-amber-700 dark:text-amber-300"
                : steerFeedback.tone === "rose"
                  ? "border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
                  : "border-indigo-200 dark:border-indigo-800/60 bg-indigo-50 dark:bg-indigo-950/30 text-indigo-700 dark:text-indigo-300"
          }`}
        >
          <div className="flex items-center gap-1.5 min-w-0">
            <UiIcon name="zap" size={13} className="shrink-0" />
            <span className="truncate">{steerFeedback.text}</span>
          </div>
          <button
            type="button"
            onClick={onClearSteerFeedback}
            aria-label="关闭 Steer 提示"
            className="rounded p-0.5 hover:bg-black/5 dark:hover:bg-white/10"
          >
            <UiIcon name="x" size={12} />
          </button>
        </div>
      )}

      {composerError && (
        <div className="mx-auto mb-2 max-w-4xl flex items-center gap-1.5 text-xs text-rose-600 dark:text-rose-400">
          <UiIcon name="alert-triangle" size={13} />
          <span>{composerError}</span>
        </div>
      )}
    </>
  );
};
