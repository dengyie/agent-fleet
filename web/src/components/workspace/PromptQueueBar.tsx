import React, { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { PromptQueueItem, SessionStatus } from "../../api/types";
import { Tag, type TagTone } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface PromptQueueBarProps {
  sessionId: string;
  sessionStatus: SessionStatus;
  readOnly?: boolean;
  focusAddSignal?: number;
}

const STATUS_META: Record<string, { label: string; tone: TagTone }> = {
  queued: { label: "排队中", tone: "indigo" },
  paused: { label: "已暂停", tone: "amber" },
  dispatched: { label: "已派发", tone: "emerald" },
  done: { label: "已完成", tone: "neutral" },
  cancelled: { label: "已取消", tone: "rose" },
};

export const PromptQueueBar: React.FC<PromptQueueBarProps> = ({
  sessionId,
  sessionStatus,
  readOnly = false,
  focusAddSignal = 0,
}) => {
  const queryClient = useQueryClient();
  const addInputRef = useRef<HTMLInputElement>(null);
  const [expanded, setExpanded] = useState(true);
  const [showAddInput, setShowAddInput] = useState(false);
  const [newPrompt, setNewPrompt] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const [queueError, setQueueError] = useState<string | null>(null);

  useEffect(() => {
    if (focusAddSignal <= 0 || readOnly) return;
    setExpanded(true);
    setShowAddInput(true);
    requestAnimationFrame(() => {
      addInputRef.current?.focus();
    });
  }, [focusAddSignal, readOnly]);

  const queueQuery = useQuery({
    queryKey: ["session-queue", sessionId],
    queryFn: () => api.listQueue(sessionId),
    enabled: Boolean(sessionId),
  });

  const items = useMemo(() => {
    const raw = queueQuery.data?.items ?? [];
    return [...raw].sort((a, b) => a.position - b.position);
  }, [queueQuery.data?.items]);

  const activeItems = useMemo(
    () => items.filter((i) => i.status === "queued" || i.status === "paused" || i.status === "dispatched"),
    [items]
  );

  const invalidateQueue = () => {
    void queryClient.invalidateQueries({ queryKey: ["session-queue", sessionId] });
    void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
  };

  const enqueueMutation = useMutation({
    mutationFn: (prompt: string) => api.enqueuePrompt(sessionId, prompt),
    onSuccess: () => {
      setNewPrompt("");
      setShowAddInput(false);
      setQueueError(null);
      setExpanded(true);
      invalidateQueue();
    },
    onError: (err) => {
      setQueueError(err instanceof Error ? err.message : "加入队列失败");
    },
  });

  const updateMutation = useMutation({
    mutationFn: ({
      itemId,
      patch,
    }: {
      itemId: string;
      patch: { status?: string; prompt?: string; position?: number };
    }) => api.updateQueueItem(sessionId, itemId, patch),
    onSuccess: () => {
      setEditingId(null);
      setQueueError(null);
      invalidateQueue();
    },
    onError: (err) => {
      setQueueError(err instanceof Error ? err.message : "更新队列项失败");
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (itemId: string) => api.deleteQueueItem(sessionId, itemId),
    onSuccess: () => {
      setQueueError(null);
      invalidateQueue();
    },
    onError: (err) => {
      setQueueError(err instanceof Error ? err.message : "删除队列项失败");
    },
  });

  const handleMove = (item: PromptQueueItem, direction: -1 | 1) => {
    const movable = items.filter((i) => i.status === "queued" || i.status === "paused");
    const idx = movable.findIndex((i) => i.id === item.id);
    const swapIdx = idx + direction;
    if (idx < 0 || swapIdx < 0 || swapIdx >= movable.length) return;
    const neighbor = movable[swapIdx];
    const targetPos =
      neighbor.position !== item.position
        ? neighbor.position
        : Math.max(1, item.position + direction);
    const neighborPos = neighbor.position !== item.position ? item.position : Math.max(1, neighbor.position - direction);
    updateMutation.mutate({ itemId: item.id, patch: { position: targetPos } });
    updateMutation.mutate({ itemId: neighbor.id, patch: { position: neighborPos } });
  };

  const showBar =
    items.length > 0 || sessionStatus === "running" || showAddInput;
  if (!showBar) return null;

  return (
    <div className="mx-auto mb-2 w-full max-w-4xl rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/80 dark:bg-zinc-950/70 text-xs">
      <div className="flex items-center justify-between gap-2 px-3 py-1.5">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex items-center gap-1.5 font-medium text-zinc-700 dark:text-zinc-300 hover:text-zinc-900 dark:hover:text-zinc-100"
        >
          <UiIcon
            name={expanded ? "chevron-down" : "chevron-right"}
            size={13}
            className="text-zinc-400"
          />
          <UiIcon name="layers" size={13} className="text-indigo-500" />
          <span>Prompt Queue</span>
          <span className="rounded-full bg-zinc-200/80 dark:bg-zinc-800 px-1.5 py-0.5 font-mono text-[10px] text-zinc-600 dark:text-zinc-300">
            {activeItems.length}/{items.length}
          </span>
          {sessionStatus === "running" && (
            <span className="hidden sm:inline text-[11px] text-amber-600 dark:text-amber-400">
              · 任务运行中，发送或添加指令将自动排队
            </span>
          )}
        </button>

        {!readOnly && (
          <button
            type="button"
            onClick={() => {
              setShowAddInput((v) => !v);
              setExpanded(true);
            }}
            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-0.5 text-[11px] font-medium text-zinc-700 dark:text-zinc-300 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-400 transition-colors"
          >
            <UiIcon name="plus" size={11} />
            <span>加入队列</span>
          </button>
        )}
      </div>

      {queueError && (
        <div className="mx-3 mb-1.5 flex items-center gap-1.5 text-[11px] text-rose-600 dark:text-rose-400">
          <UiIcon name="alert-triangle" size={12} />
          <span>{queueError}</span>
        </div>
      )}

      {showAddInput && !readOnly && (
        <div className="flex items-center gap-2 border-t border-zinc-200/70 dark:border-zinc-800 px-3 py-2">
          <input
            ref={addInputRef}
            type="text"
            value={newPrompt}
            onChange={(e) => setNewPrompt(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && newPrompt.trim()) {
                enqueueMutation.mutate(newPrompt.trim());
              }
            }}
            placeholder="输入要排队的后续指令..."
            className="flex-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-xs text-zinc-800 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          />
          <button
            type="button"
            disabled={!newPrompt.trim() || enqueueMutation.isPending}
            onClick={() => enqueueMutation.mutate(newPrompt.trim())}
            className="rounded-lg bg-indigo-600 hover:bg-indigo-500 px-2.5 py-1 text-[11px] font-medium text-white disabled:opacity-50"
          >
            入队
          </button>
        </div>
      )}

      {expanded && items.length > 0 && (
        <ul className="max-h-40 overflow-y-auto divide-y divide-zinc-200/60 dark:divide-zinc-800/80 border-t border-zinc-200/70 dark:border-zinc-800">
          {items.map((item, idx) => {
            const meta = STATUS_META[item.status] ?? {
              label: item.status,
              tone: "neutral" as TagTone,
            };
            const isEditing = editingId === item.id;
            const isPaused = item.status === "paused";
            const canMutate = !readOnly && (item.status === "queued" || item.status === "paused");

            return (
              <li
                key={item.id}
                className="flex items-center gap-2 px-3 py-1.5 hover:bg-zinc-100/70 dark:hover:bg-zinc-900/60"
              >
                <span className="font-mono text-[10px] text-zinc-400 w-5 shrink-0">
                  #{idx + 1}
                </span>
                <Tag label={meta.label} tone={meta.tone} size="sm" className="shrink-0" />

                {isEditing ? (
                  <div className="flex flex-1 items-center gap-1.5 min-w-0">
                    <input
                      type="text"
                      value={editDraft}
                      onChange={(e) => setEditDraft(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && editDraft.trim()) {
                          updateMutation.mutate({
                            itemId: item.id,
                            patch: { prompt: editDraft.trim() },
                          });
                        }
                        if (e.key === "Escape") setEditingId(null);
                      }}
                      className="flex-1 rounded border border-indigo-400 bg-white dark:bg-zinc-900 px-2 py-0.5 text-xs text-zinc-800 dark:text-zinc-100 focus:outline-none"
                    />
                    <button
                      type="button"
                      disabled={!editDraft.trim() || updateMutation.isPending}
                      onClick={() =>
                        updateMutation.mutate({
                          itemId: item.id,
                          patch: { prompt: editDraft.trim() },
                        })
                      }
                      className="rounded bg-indigo-600 px-2 py-0.5 text-[10px] font-medium text-white hover:bg-indigo-500"
                    >
                      保存
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditingId(null)}
                      className="rounded px-1.5 py-0.5 text-[10px] text-zinc-500 hover:bg-zinc-200 dark:hover:bg-zinc-800"
                    >
                      取消
                    </button>
                  </div>
                ) : (
                  <span
                    className={`flex-1 min-w-0 truncate ${
                      isPaused
                        ? "text-zinc-400 line-through"
                        : "text-zinc-700 dark:text-zinc-200"
                    }`}
                    title={item.prompt}
                  >
                    {item.prompt}
                  </span>
                )}

                {!isEditing && !readOnly && (
                  <div className="flex items-center gap-1 shrink-0">
                    {canMutate && (
                      <>
                        <button
                          type="button"
                          title={isPaused ? "恢复排队" : "暂停"}
                          onClick={() =>
                            updateMutation.mutate({
                              itemId: item.id,
                              patch: { status: isPaused ? "queued" : "paused" },
                            })
                          }
                          className="rounded p-1 text-zinc-400 hover:bg-zinc-200/70 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
                        >
                          <UiIcon name={isPaused ? "zap" : "clock"} size={12} />
                        </button>
                        <button
                          type="button"
                          title="上移"
                          disabled={idx === 0 || updateMutation.isPending}
                          onClick={() => handleMove(item, -1)}
                          className="rounded p-1 text-zinc-400 hover:bg-zinc-200/70 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200 disabled:opacity-30"
                        >
                          <UiIcon name="arrow-up" size={12} />
                        </button>
                        <button
                          type="button"
                          title="下移"
                          disabled={idx === items.length - 1 || updateMutation.isPending}
                          onClick={() => handleMove(item, 1)}
                          className="rounded p-1 text-zinc-400 hover:bg-zinc-200/70 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200 disabled:opacity-30"
                        >
                          <UiIcon name="arrow-down" size={12} />
                        </button>
                        <button
                          type="button"
                          title="编辑"
                          onClick={() => {
                            setEditingId(item.id);
                            setEditDraft(item.prompt);
                          }}
                          className="rounded p-1 text-zinc-400 hover:bg-zinc-200/70 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
                        >
                          <UiIcon name="code" size={12} />
                        </button>
                      </>
                    )}
                    <button
                      type="button"
                      title="删除"
                      onClick={() => deleteMutation.mutate(item.id)}
                      className="rounded p-1 text-zinc-400 hover:bg-rose-50 dark:hover:bg-rose-950/40 hover:text-rose-600 dark:hover:text-rose-400"
                    >
                      <UiIcon name="trash" size={12} />
                    </button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
};

export default PromptQueueBar;
