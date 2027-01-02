import React from "react";
import { AgentTaskChecklist, type AgentTaskItem } from "../ui/AgentTaskChecklist";
import { DiffViewer, type DiffFile, type DiffLine } from "../ui/DiffViewer";
import { EmptyState } from "../ui/EmptyState";
import { StreamMarkdown } from "../ui/StreamMarkdown";
import { Tag } from "../ui/Tag";
import { ThinkingBlock } from "../ui/ThinkingBlock";
import { ToolApprovalCard, type ToolApprovalStatus } from "../ui/ToolApprovalCard";
import { ToolCallBadge } from "../ui/ToolCallBadge";
import { UiIcon } from "../ui/UiIcon";

export type DisplayBlock =
  | { kind: "user"; key: string; text: string; emittedAt: string; delivery?: "sending" | "queued" | "failed" }
  | { kind: "steer"; key: string; text: string; mode?: string; emittedAt: string }
  | { kind: "assistant"; key: string; text: string; isDeltaStream: boolean; emittedAt: string }
  | { kind: "thinking"; key: string; text: string; durationSeconds?: number }
  | { kind: "plan"; key: string; title?: string; items: AgentTaskItem[] }
  | { kind: "subagent"; key: string; name: string; role?: string; status: string; summary?: string }
  | { kind: "usage"; key: string; tokensIn?: number; tokensOut?: number; costUsd?: number }
  | {
      kind: "tool";
      key: string;
      name: string;
      status: "running" | "success" | "error";
      args?: Record<string, unknown> | string;
      output?: unknown;
      error?: string;
      truncated?: boolean;
    }
  | {
      kind: "approval";
      key: string;
      requestId: string;
      toolName: string;
      description?: string;
      args?: Record<string, unknown> | string;
      risk: "low" | "high";
      status: ToolApprovalStatus;
    }
  | { kind: "diff"; key: string; filename?: string; lines?: DiffLine[]; files?: DiffFile[] }
  | { kind: "status"; key: string; text: string; isError: boolean };

export interface SessionTranscriptListProps {
  displayBlocks: DisplayBlock[];
  isRunning: boolean;
  waitingApproval: boolean;
  hasPendingApprovalBlock: boolean;
  approvalOverrides: Record<string, ToolApprovalStatus>;
  onApprovalDecision: (blockKey: string, requestId: string, decision: "approved" | "rejected") => void;
}

export const SessionTranscriptList: React.FC<SessionTranscriptListProps> = React.memo(
  ({
    displayBlocks,
    isRunning,
    waitingApproval,
    hasPendingApprovalBlock,
    approvalOverrides,
    onApprovalDecision,
  }) => {
    if (displayBlocks.length === 0) {
      return (
        <EmptyState
          icon="sparkles"
          title="对话已就绪"
          description="在下方输入指令，消息将通过签名命令通道派发至目标节点。"
        />
      );
    }

    return (
      <>
        {displayBlocks.map((block, idx) => {
          const isLast = idx === displayBlocks.length - 1;

          if (block.kind === "user") {
            return (
              <div key={block.key} className="flex justify-end">
                <div
                  className={`max-w-[82%] rounded-2xl rounded-tr-sm px-4 py-2.5 text-sm shadow-sm whitespace-pre-wrap break-words ${
                    block.delivery === "failed"
                      ? "border border-rose-300 bg-rose-50 text-rose-900 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-100"
                      : "bg-[var(--fleet-accent)] text-white"
                  }`}
                >
                  {block.text}
                  {block.delivery && (
                    <div className="mt-1.5 flex items-center justify-between gap-4 text-[10px] opacity-80" aria-live="polite">
                      <span>
                        {block.delivery === "sending"
                          ? "正在发送到节点…"
                          : block.delivery === "queued"
                            ? "已接收 · 等待节点反馈"
                            : "发送结果待确认 · 原消息已保留"}
                      </span>
                    </div>
                  )}
                </div>
              </div>
            );
          }

          if (block.kind === "steer") {
            return (
              <div key={block.key} className="flex justify-end">
                <div className="max-w-[82%] rounded-2xl rounded-tr-sm border border-indigo-200 dark:border-indigo-800/70 bg-indigo-50/80 dark:bg-indigo-950/40 px-4 py-2.5 text-sm text-indigo-950 dark:text-indigo-100 shadow-sm space-y-1">
                  <div className="flex items-center gap-1.5">
                    <UiIcon name="zap" size={12} className="text-indigo-600 dark:text-indigo-400" />
                    <Tag
                      size="sm"
                      tone="indigo"
                      label={
                        block.mode === "live_stdin"
                          ? "Steer · live_stdin"
                          : block.mode
                            ? `Steer · ${block.mode}`
                            : "Steer 插话引导"
                      }
                    />
                  </div>
                  <div className="whitespace-pre-wrap break-words">{block.text}</div>
                </div>
              </div>
            );
          }

          if (block.kind === "plan") {
            return (
              <AgentTaskChecklist
                key={block.key}
                title={block.title || "执行计划"}
                items={block.items}
              />
            );
          }

          if (block.kind === "subagent") {
            const subTone =
              block.status === "completed" || block.status === "done" || block.status === "succeeded"
                ? "emerald"
                : block.status === "failed" || block.status === "error"
                  ? "rose"
                  : block.status === "running" || block.status === "active"
                    ? "indigo"
                    : "neutral";
            return (
              <div
                key={block.key}
                className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-900/70 px-3.5 py-2.5 text-xs space-y-1"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <UiIcon name="users" size={13} className="text-indigo-500 shrink-0" />
                  <span className="font-semibold text-zinc-800 dark:text-zinc-200">
                    {block.name}
                  </span>
                  {block.role && <Tag size="sm" tone="sky" label={block.role} />}
                  <Tag size="sm" tone={subTone} label={block.status} />
                </div>
                {block.summary && (
                  <p className="text-[11.5px] text-zinc-600 dark:text-zinc-300 whitespace-pre-wrap break-words">
                    {block.summary}
                  </p>
                )}
              </div>
            );
          }

          if (block.kind === "usage") {
            return (
              <div
                key={block.key}
                className="flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-500 dark:text-zinc-400"
              >
                <UiIcon name="trending-up" size={12} className="text-emerald-500 shrink-0" />
                <span>本轮用量</span>
                {typeof block.tokensIn === "number" && (
                  <Tag size="sm" tone="neutral" label={`In ${block.tokensIn}`} />
                )}
                {typeof block.tokensOut === "number" && (
                  <Tag size="sm" tone="neutral" label={`Out ${block.tokensOut}`} />
                )}
                {typeof block.costUsd === "number" && block.costUsd > 0 && (
                  <Tag size="sm" tone="emerald" label={`$${block.costUsd.toFixed(4)}`} />
                )}
              </div>
            );
          }

          if (block.kind === "assistant") {
            return (
              <div
                key={block.key}
                style={
                  isLast
                    ? undefined
                    : { contentVisibility: "auto", containIntrinsicSize: "auto 120px" }
                }
                className="rounded-2xl border border-zinc-100 dark:border-zinc-800/80 bg-zinc-50/50 dark:bg-zinc-950/30 px-4 py-3"
              >
                <StreamMarkdown
                  content={block.text}
                  isStreaming={isLast && isRunning && block.isDeltaStream}
                />
              </div>
            );
          }

          if (block.kind === "thinking") {
            return (
              <ThinkingBlock
                key={block.key}
                content={block.text}
                isThinking={isLast && isRunning}
                durationSeconds={block.durationSeconds}
              />
            );
          }

          if (block.kind === "tool") {
            return (
              <ToolCallBadge
                key={block.key}
                name={block.name}
                status={block.status}
                args={block.args}
                output={block.output}
                error={block.error}
                truncated={block.truncated}
              />
            );
          }

          if (block.kind === "approval") {
            const effectiveStatus = approvalOverrides[block.key] ?? block.status;
            return (
              <ToolApprovalCard
                key={block.key}
                toolName={block.toolName}
                description={block.description}
                args={block.args}
                risk={block.risk}
                status={effectiveStatus}
                onApprove={() => onApprovalDecision(block.key, block.requestId, "approved")}
                onReject={() => onApprovalDecision(block.key, block.requestId, "rejected")}
              />
            );
          }

          if (block.kind === "diff") {
            return (
              <div
                key={block.key}
                style={
                  isLast
                    ? undefined
                    : { contentVisibility: "auto", containIntrinsicSize: "auto 180px" }
                }
              >
                <DiffViewer
                  filename={block.filename}
                  lines={block.lines}
                  files={block.files}
                />
              </div>
            );
          }

          return (
            <div
              key={block.key}
              className={`flex items-start gap-2 rounded-xl border px-3.5 py-2 text-xs ${
                block.isError
                  ? "border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
                  : "border-zinc-200/80 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900/60 text-zinc-500 dark:text-zinc-400"
              }`}
            >
              <UiIcon
                name={block.isError ? "alert-triangle" : "info"}
                size={14}
                className="shrink-0 mt-0.5"
              />
              <span className="whitespace-pre-wrap break-words">{block.text}</span>
            </div>
          );
        })}

        {waitingApproval && !hasPendingApprovalBlock && (
          <ToolApprovalCard
            toolName="待人工审批的操作"
            description="当前会话处于 waiting_approval 状态，请确认是否批准继续执行。"
            risk="high"
            status={approvalOverrides["__session_pending__"] ?? "pending"}
            onApprove={() => onApprovalDecision("__session_pending__", "latest", "approved")}
            onReject={() => onApprovalDecision("__session_pending__", "latest", "rejected")}
          />
        )}
      </>
    );
  }
);

SessionTranscriptList.displayName = "SessionTranscriptList";
