import React from "react";
import { api } from "../../api/client";
import type { MuseAccount, MuseApproval, MuseBrowserInfo } from "../../api/types";
import ApprovalCard from "../ui/ApprovalCard";
import { UiIcon } from "../ui/UiIcon";

export interface MuseRightPanelProps {
  selectedAccount: MuseAccount;
  selectedAccountId: string;
  browserInfo?: MuseBrowserInfo;
  screenshotTs: number;
  screenshotError: boolean;
  onRefreshScreenshot: () => void;
  onScreenshotError: () => void;
  approvals: MuseApproval[];
  pendingApprovalsCount: number;
  approvalsFetching: boolean;
  onRefreshApprovals: () => void;
  onDecideApproval: (approvalId: string, approved: boolean) => void;
}

export const MuseRightPanel: React.FC<MuseRightPanelProps> = ({
  selectedAccount,
  selectedAccountId,
  browserInfo,
  screenshotTs,
  screenshotError,
  onRefreshScreenshot,
  onScreenshotError,
  approvals,
  pendingApprovalsCount,
  approvalsFetching,
  onRefreshApprovals,
  onDecideApproval,
}) => {
  return (
    <div className="xl:col-span-5 space-y-5">
      {/* Cloud Browser Card */}
      <section className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <UiIcon name="globe" size={15} className="shrink-0 text-sky-500" />
            <div className="min-w-0">
              <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                Cloud Browser 实时画面
              </h3>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400 truncate">
                {browserInfo?.display_status ||
                  browserInfo?.status ||
                  (browserInfo?.active ? "运行中" : "空闲")}
                {browserInfo?.url ? ` · ${browserInfo.url}` : ""}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onRefreshScreenshot}
            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
          >
            <UiIcon name="refresh" size={12} />
            <span>刷新截图</span>
          </button>
        </div>

        {browserInfo?.title && (
          <div className="rounded-lg bg-zinc-50 dark:bg-zinc-950/60 px-2.5 py-1.5 text-[11px] text-zinc-600 dark:text-zinc-300 truncate">
            页面标题: {browserInfo.title}
          </div>
        )}

        <div className="overflow-hidden rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-100 dark:bg-zinc-950 flex items-center justify-center min-h-[200px]">
          {screenshotError || !browserInfo?.active ? (
            <div className="p-6 text-center space-y-1.5">
              <UiIcon name="image" size={22} className="mx-auto text-zinc-400" />
              <p className="text-xs text-zinc-500 dark:text-zinc-400">
                暂无可用浏览器截图
              </p>
              <p className="text-[11px] text-zinc-400">
                当 Muse 会话启动 Cloud Browser 后，点击右上角刷新即可预览
              </p>
            </div>
          ) : (
            <img
              src={api.museScreenshotUrl(selectedAccountId, screenshotTs)}
              alt="Muse Cloud Browser Screenshot"
              onError={onScreenshotError}
              className="w-full max-h-72 object-contain"
            />
          )}
        </div>
      </section>

      {/* Pending Approvals */}
      <section className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
              待审批请求 ({pendingApprovalsCount})
            </h3>
            {approvalsFetching && (
              <UiIcon name="loader" size={12} className="animate-spin text-zinc-400" />
            )}
          </div>
          <button
            type="button"
            onClick={onRefreshApprovals}
            className="text-[11px] text-indigo-600 dark:text-indigo-400 hover:underline"
          >
            刷新列表
          </button>
        </div>

        {approvals.length === 0 ? (
          <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-6 text-center text-xs text-zinc-400">
            当前没有待审批的工具调用请求
          </div>
        ) : (
          <div className="space-y-3">
            {approvals.map((ap) => {
              const rawStatus = (ap.status || "pending").toLowerCase();
              const decision: "approved" | "rejected" | "pending" =
                rawStatus === "approved" || rawStatus === "allow_once"
                  ? "approved"
                  : rawStatus === "denied" || rawStatus === "rejected"
                    ? "rejected"
                    : "pending";
              const noteParts = [
                ap.tool_name ? `Tool: ${ap.tool_name}` : "",
                ap.session_id ? `Session: ${ap.session_id}` : "",
                ap.description || "",
              ].filter(Boolean);

              return (
                <div key={ap.approval_id} className="space-y-1.5">
                  <ApprovalCard
                    title={ap.title || ap.tool_name || ap.approval_id}
                    approvers={[
                      {
                        initials: selectedAccount.name.slice(0, 2).toUpperCase(),
                        tone: "indigo",
                      },
                    ]}
                    approvedCount={decision === "approved" ? 1 : 0}
                    decision={decision}
                    note={noteParts.join(" · ") || undefined}
                    onApprove={
                      decision === "pending"
                        ? () => onDecideApproval(ap.approval_id, true)
                        : undefined
                    }
                    onReject={
                      decision === "pending"
                        ? () => onDecideApproval(ap.approval_id, false)
                        : undefined
                    }
                  />
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
};
