import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type {
  MemoryRecord,
  NodeRecord,
  ScheduleAction,
  ScheduleRecord,
} from "../../api/types";
import {
  formatEngine,
  formatRelativeTime,
  SELECTABLE_ENGINES,
} from "../../utils/format";
import AgentScheduleEditor, {
  type ScheduleFrequency,
} from "../ui/AgentScheduleEditor";
import { StatusIndicator } from "../ui/StatusIndicator";
import { Tag } from "../ui/Tag";

export interface AutomationSettingsTabProps {
  nodes: NodeRecord[];
  onCountChange?: (count: number) => void;
}

const SCHEDULE_FREQUENCIES: ScheduleFrequency[] = [
  { id: "hourly", label: "每小时", expression: "0 * * * *" },
  { id: "daily", label: "每天", expression: "0 9 * * *" },
  { id: "weekdays", label: "工作日", expression: "0 9 * * 1-5" },
  { id: "weekly", label: "每周一", expression: "0 9 * * 1" },
];

function deriveCron(freq: ScheduleFrequency, timeStr: string): string {
  const [hhRaw, mmRaw] = timeStr.split(":");
  const hh = Number.parseInt(hhRaw ?? "9", 10);
  const mm = Number.parseInt(mmRaw ?? "0", 10);
  const minute = Number.isNaN(mm) ? 0 : Math.min(59, Math.max(0, mm));
  const hour = Number.isNaN(hh) ? 9 : Math.min(23, Math.max(0, hh));

  switch (freq.id) {
    case "hourly":
      return `${minute} * * * *`;
    case "weekdays":
      return `${minute} ${hour} * * 1-5`;
    case "weekly":
      return `${minute} ${hour} * * 1`;
    case "daily":
    default:
      return `${minute} ${hour} * * *`;
  }
}

export const AutomationSettingsTab: React.FC<AutomationSettingsTabProps> = ({
  nodes,
  onCountChange,
}) => {
  const queryClient = useQueryClient();

  const [memoryScopeFilter, setMemoryScopeFilter] = useState("");
  const [memorySearch, setMemorySearch] = useState("");
  const [debouncedMemorySearch, setDebouncedMemorySearch] = useState("");
  const [memEditingId, setMemEditingId] = useState<string | null>(null);
  const [memScope, setMemScope] = useState("global");
  const [memScopeId, setMemScopeId] = useState("");
  const [memKey, setMemKey] = useState("");
  const [memContent, setMemContent] = useState("");
  const [memTags, setMemTags] = useState("");
  const [memError, setMemError] = useState<string | null>(null);

  useEffect(() => {
    const trimmed = memorySearch.trim();
    if (!trimmed) {
      setDebouncedMemorySearch("");
      return;
    }
    const timer = window.setTimeout(() => setDebouncedMemorySearch(trimmed), 250);
    return () => window.clearTimeout(timer);
  }, [memorySearch]);

  const memoriesQuery = useQuery({
    queryKey: ["memories", memoryScopeFilter, debouncedMemorySearch],
    queryFn: () =>
      api.listMemories({
        scope: memoryScopeFilter || undefined,
        q: debouncedMemorySearch || undefined,
      }),
  });

  const memories = useMemo<MemoryRecord[]>(
    () => memoriesQuery.data?.memories ?? [],
    [memoriesQuery.data?.memories]
  );

  const upsertMemoryMutation = useMutation({
    mutationFn: () => {
      if (!memKey.trim() || !memContent.trim()) {
        throw new Error("记忆 Key 与内容均不能为空");
      }
      const tags = memTags
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean);
      const body = {
        scope: memScope.trim() || "global",
        scope_id: memScopeId.trim() || undefined,
        key: memKey.trim(),
        content: memContent.trim(),
        tags,
      };
      if (memEditingId) {
        return api.updateMemory(memEditingId, body);
      }
      return api.upsertMemory(body);
    },
    onSuccess: () => {
      setMemError(null);
      setMemEditingId(null);
      setMemKey("");
      setMemContent("");
      setMemTags("");
      void queryClient.invalidateQueries({ queryKey: ["memories"] });
    },
    onError: (err) => {
      setMemError(err instanceof Error ? err.message : "保存记忆失败");
    },
  });

  const deleteMemoryMutation = useMutation({
    mutationFn: (id: string) => api.deleteMemory(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["memories"] });
    },
  });

  const schedulesQuery = useQuery({
    queryKey: ["schedules"],
    queryFn: api.listSchedules,
  });

  const schedules = useMemo<ScheduleRecord[]>(
    () => schedulesQuery.data?.schedules ?? [],
    [schedulesQuery.data?.schedules]
  );

  useEffect(() => {
    onCountChange?.(memories.length + schedules.length);
  }, [memories.length, schedules.length, onCountChange]);

  const [editingScheduleId, setEditingScheduleId] = useState<string | null>(null);
  const [schedName, setSchedName] = useState("");
  const [schedAction, setSchedAction] =
    useState<ScheduleAction>("assistant_prompt");
  const [schedNodeId, setSchedNodeId] = useState("");
  const [schedCron, setSchedCron] = useState("0 9 * * *");
  const [schedPrompt, setSchedPrompt] = useState("");
  const [schedWfTitle, setSchedWfTitle] = useState("");
  const [schedWfEngine, setSchedWfEngine] = useState("claude_code");
  const [schedWfProject, setSchedWfProject] = useState("");
  const [schedCmdAction, setSchedCmdAction] = useState("ping");
  const [schedCmdArgsText, setSchedCmdArgsText] = useState("{}");
  const [schedEnabled, setSchedEnabled] = useState(true);
  const [schedError, setSchedError] = useState<string | null>(null);

  const resetScheduleForm = () => {
    setEditingScheduleId(null);
    setSchedName("");
    setSchedAction("assistant_prompt");
    setSchedNodeId("");
    setSchedCron("0 9 * * *");
    setSchedPrompt("");
    setSchedWfTitle("");
    setSchedWfEngine("claude_code");
    setSchedWfProject("");
    setSchedCmdAction("ping");
    setSchedCmdArgsText("{}");
    setSchedEnabled(true);
    setSchedError(null);
  };

  const startEditSchedule = (s: ScheduleRecord) => {
    setEditingScheduleId(s.id);
    setSchedName(s.name);
    setSchedAction(s.action);
    const p = (s.payload ?? {}) as Record<string, unknown>;
    const payloadNodeId = typeof p.node_id === "string" ? p.node_id : "";
    setSchedNodeId(s.node_id || payloadNodeId);
    setSchedCron(s.cron_expr);
    setSchedPrompt(typeof p.prompt === "string" ? p.prompt : "");
    setSchedWfTitle(typeof p.title === "string" ? p.title : "");
    setSchedWfEngine(
      typeof p.engine === "string" && p.engine ? p.engine : "claude_code"
    );
    setSchedWfProject(typeof p.project === "string" ? p.project : "");
    setSchedCmdAction(typeof p.action === "string" && p.action ? p.action : "ping");
    if (p.args && typeof p.args === "object") {
      try {
        setSchedCmdArgsText(JSON.stringify(p.args, null, 2));
      } catch {
        setSchedCmdArgsText("{}");
      }
    } else {
      setSchedCmdArgsText("{}");
    }
    setSchedEnabled(s.enabled);
    setSchedError(null);
  };

  const saveScheduleMutation = useMutation({
    mutationFn: async (
      cronOverride?: string
    ): Promise<{ ok?: boolean; schedule?: ScheduleRecord }> => {
      const cleanName = schedName.trim();
      const cleanCron = (cronOverride ?? schedCron).trim();
      if (!cleanName) throw new Error("请输入定时任务名称");
      if (!cleanCron) throw new Error("请输入 Cron 表达式");

      let payload: Record<string, unknown>;
      if (schedAction === "assistant_prompt") {
        if (!schedPrompt.trim()) {
          throw new Error("请输入主助手 Prompt");
        }
        payload = { prompt: schedPrompt.trim() };
      } else if (schedAction === "workflow") {
        if (!schedPrompt.trim()) {
          throw new Error("请输入工作流任务 Prompt");
        }
        payload = {
          title: schedWfTitle.trim() || cleanName,
          node_id: schedNodeId || undefined,
          engine: schedWfEngine.trim() || "claude_code",
          project: schedWfProject.trim(),
          prompt: schedPrompt.trim(),
        };
      } else {
        if (!schedNodeId) {
          throw new Error("node_command 任务必须选择目标节点");
        }
        const cmdAction = schedCmdAction.trim();
        if (!cmdAction) {
          throw new Error("请输入节点指令 action（如 ping / echo / agy.refresh_quota）");
        }
        let parsedArgs: unknown = {};
        const rawArgs = schedCmdArgsText.trim();
        if (rawArgs) {
          try {
            parsedArgs = JSON.parse(rawArgs);
          } catch {
            throw new Error("节点指令 Args 必须是合法 JSON 对象");
          }
          if (!parsedArgs || typeof parsedArgs !== "object" || Array.isArray(parsedArgs)) {
            throw new Error("节点指令 Args 必须是 JSON 对象，例如 {}");
          }
        }
        payload = {
          action: cmdAction,
          args: parsedArgs,
        };
      }

      if (editingScheduleId) {
        return api.updateSchedule(editingScheduleId, {
          name: cleanName,
          cron_expr: cleanCron,
          action: schedAction,
          node_id: schedNodeId || undefined,
          payload,
          enabled: schedEnabled,
        });
      }

      return api.createSchedule({
        name: cleanName,
        cron_expr: cleanCron,
        action: schedAction,
        node_id: schedNodeId || undefined,
        payload,
        enabled: schedEnabled,
      });
    },
    onSuccess: () => {
      setSchedError(null);
      resetScheduleForm();
      void queryClient.invalidateQueries({ queryKey: ["schedules"] });
    },
    onError: (err) => {
      setSchedError(err instanceof Error ? err.message : "保存定时任务失败");
    },
  });

  const toggleScheduleMutation = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      api.updateSchedule(id, { enabled }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["schedules"] });
    },
  });

  const deleteScheduleMutation = useMutation({
    mutationFn: (id: string) => api.deleteSchedule(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["schedules"] });
    },
  });

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
      <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-4">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
              持久化记忆管理 ({memories.length})
            </h2>
            <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
              支持 global / session / project / node 分域键控存储
            </p>
          </div>
        </div>

        {memoriesQuery.isError && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300"
          >
            <span>
              加载记忆失败：
              {memoriesQuery.error instanceof Error
                ? memoriesQuery.error.message
                : "未知错误"}
            </span>
            <button
              type="button"
              onClick={() => void memoriesQuery.refetch()}
              className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-0.5 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
            >
              重试
            </button>
          </div>
        )}

        <div className="grid grid-cols-3 gap-2">
          <select
            value={memoryScopeFilter}
            onChange={(e) => setMemoryScopeFilter(e.target.value)}
            aria-label="按作用域筛选记忆"
            className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-800 dark:text-zinc-100 focus:outline-none"
          >
            <option value="">全部作用域</option>
            <option value="global">global</option>
            <option value="session">session</option>
            <option value="project">project</option>
            <option value="node">node</option>
          </select>
          <input
            type="text"
            value={memorySearch}
            onChange={(e) => setMemorySearch(e.target.value)}
            placeholder="搜索 key / 内容 / 标签..."
            className="col-span-2 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          />
        </div>

        {memError && (
          <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-[11px] text-rose-700 dark:text-rose-300">
            {memError}
          </div>
        )}

        <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 p-3 space-y-2">
          <div className="grid grid-cols-3 gap-2">
            <select
              value={memScope}
              onChange={(e) => setMemScope(e.target.value)}
              className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-xs text-zinc-800 dark:text-zinc-100"
            >
              <option value="global">global</option>
              <option value="project">project</option>
              <option value="node">node</option>
              <option value="session">session</option>
            </select>
            <input
              type="text"
              value={memScopeId}
              onChange={(e) => setMemScopeId(e.target.value)}
              placeholder="Scope ID (可选)"
              className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-800 dark:text-zinc-100"
            />
            <input
              type="text"
              value={memKey}
              onChange={(e) => setMemKey(e.target.value)}
              placeholder="Key (必填)"
              className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-800 dark:text-zinc-100"
            />
          </div>
          <textarea
            rows={2}
            value={memContent}
            onChange={(e) => setMemContent(e.target.value)}
            placeholder="记忆内容..."
            className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-800 dark:text-zinc-100 resize-y"
          />
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={memTags}
              onChange={(e) => setMemTags(e.target.value)}
              placeholder="标签（逗号分隔，可选）"
              className="flex-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-800 dark:text-zinc-100"
            />
            {memEditingId && (
              <button
                type="button"
                onClick={() => {
                  setMemEditingId(null);
                  setMemKey("");
                  setMemContent("");
                  setMemTags("");
                  setMemError(null);
                }}
                className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1.5 text-xs text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              >
                取消编辑
              </button>
            )}
            <button
              type="button"
              disabled={upsertMemoryMutation.isPending}
              onClick={() => upsertMemoryMutation.mutate()}
              className="rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
            >
              {memEditingId ? "更新记忆" : "保存记忆"}
            </button>
          </div>
        </div>

        <div className="max-h-96 overflow-y-auto space-y-2">
          {memories.length === 0 ? (
            <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-6 text-center text-xs text-zinc-400">
              暂无匹配的记忆条目
            </div>
          ) : (
            memories.map((m) => (
              <div
                key={m.id}
                className="rounded-xl border border-zinc-200 dark:border-zinc-800 p-3 space-y-1.5"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                    <Tag size="sm" tone="indigo" label={m.scope} />
                    {m.scope_id && (
                      <span className="font-mono text-[10.5px] text-zinc-400">
                        {m.scope_id}
                      </span>
                    )}
                    <span className="font-mono text-xs font-semibold text-zinc-900 dark:text-zinc-100">
                      {m.key}
                    </span>
                  </div>
                  <div className="flex items-center gap-1 shrink-0">
                    <button
                      type="button"
                      onClick={() => {
                        setMemEditingId(m.id);
                        setMemScope(m.scope);
                        setMemScopeId(m.scope_id || "");
                        setMemKey(m.key);
                        setMemContent(m.content);
                        setMemTags((m.tags || []).join(", "));
                        setMemError(null);
                      }}
                      className="rounded px-1.5 py-0.5 text-[11px] text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/40"
                    >
                      编辑
                    </button>
                    <button
                      type="button"
                      onClick={() => deleteMemoryMutation.mutate(m.id)}
                      className="rounded px-1.5 py-0.5 text-[11px] text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40"
                    >
                      删除
                    </button>
                  </div>
                </div>
                <p className="text-xs text-zinc-700 dark:text-zinc-300 whitespace-pre-wrap">
                  {m.content}
                </p>
                {m.tags && m.tags.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {m.tags.map((t) => (
                      <Tag key={t} size="sm" label={t} />
                    ))}
                  </div>
                )}
              </div>
            ))
          )}
        </div>
      </div>

      <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
              Cron 定时任务调度 ({schedules.length})
            </h2>
            <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
              支持定时唤醒 Hub 主助手、启动工作流或向节点派发指令
            </p>
          </div>
          {editingScheduleId && (
            <button
              type="button"
              onClick={resetScheduleForm}
              className="text-[11px] text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"
            >
              新建模式
            </button>
          )}
        </div>

        {schedulesQuery.isError && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300"
          >
            <span>
              加载定时任务失败：
              {schedulesQuery.error instanceof Error
                ? schedulesQuery.error.message
                : "未知错误"}
            </span>
            <button
              type="button"
              onClick={() => void schedulesQuery.refetch()}
              className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-0.5 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
            >
              重试
            </button>
          </div>
        )}

        {schedError && (
          <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-[11px] text-rose-700 dark:text-rose-300">
            {schedError}
          </div>
        )}

        <div className="space-y-2.5 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 p-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <input
              type="text"
              value={schedName}
              onChange={(e) => setSchedName(e.target.value)}
              placeholder="定时任务名称（如：每日巡检）"
              className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100"
            />
            <select
              value={schedAction}
              onChange={(e) => setSchedAction(e.target.value)}
              className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100"
            >
              <option value="assistant_prompt">assistant_prompt (主助手对话)</option>
              <option value="workflow">workflow (快速工作流)</option>
              <option value="node_command">node_command (节点指令)</option>
            </select>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <input
              type="text"
              value={schedCron}
              onChange={(e) => setSchedCron(e.target.value)}
              placeholder="Cron 表达式 (如 0 9 * * *)"
              className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100"
            />
            <select
              value={schedNodeId}
              onChange={(e) => setSchedNodeId(e.target.value)}
              className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100"
            >
              <option value="">不限定节点</option>
              {nodes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.name}
                </option>
              ))}
            </select>
          </div>

          {schedAction === "assistant_prompt" && (
            <textarea
              rows={2}
              value={schedPrompt}
              onChange={(e) => setSchedPrompt(e.target.value)}
              placeholder="触发后发送给 Hub 主助手的 Prompt..."
              className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 resize-y"
            />
          )}

          {schedAction === "workflow" && (
            <div className="space-y-2">
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                <input
                  type="text"
                  value={schedWfTitle}
                  onChange={(e) => setSchedWfTitle(e.target.value)}
                  placeholder="任务标题 (留空取调度名)"
                  className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100"
                />
                <select
                  value={schedWfEngine}
                  onChange={(e) => setSchedWfEngine(e.target.value)}
                  className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100"
                >
                  {SELECTABLE_ENGINES.map((eng) => (
                    <option key={eng} value={eng}>
                      {formatEngine(eng)}
                    </option>
                  ))}
                </select>
                <input
                  type="text"
                  value={schedWfProject}
                  onChange={(e) => setSchedWfProject(e.target.value)}
                  placeholder="项目名/路径 (如 agent-fleet)"
                  className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                />
              </div>
              <textarea
                rows={2}
                value={schedPrompt}
                onChange={(e) => setSchedPrompt(e.target.value)}
                placeholder="工作流执行 Prompt *..."
                className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 resize-y"
              />
            </div>
          )}

          {schedAction === "node_command" && (
            <div className="space-y-2">
              <input
                type="text"
                value={schedCmdAction}
                onChange={(e) => setSchedCmdAction(e.target.value)}
                placeholder="节点指令 action (如 ping / echo / agy.refresh_quota)"
                className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100"
              />
              <textarea
                rows={2}
                value={schedCmdArgsText}
                onChange={(e) => setSchedCmdArgsText(e.target.value)}
                placeholder='指令参数 JSON，例如 {"slot": 0}'
                className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 resize-y"
              />
            </div>
          )}

          <div className="flex items-center justify-between">
            <label className="inline-flex items-center gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
              <input
                type="checkbox"
                checked={schedEnabled}
                onChange={(e) => setSchedEnabled(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
              />
              <span>启用调度</span>
            </label>

            <button
              type="button"
              disabled={saveScheduleMutation.isPending}
              onClick={() => saveScheduleMutation.mutate(undefined)}
              className="rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
            >
              {editingScheduleId ? "更新定时任务" : "创建定时任务"}
            </button>
          </div>
        </div>

        <AgentScheduleEditor
          title="可视化 Cron 频率生成器"
          description="选择运行频率与触发时间，点击 Save schedule 将同步 Cron 并保存当前定时任务。"
          frequencies={SCHEDULE_FREQUENCIES}
          timezone="UTC"
          onSave={(freq, timeStr) => {
            const derived = deriveCron(freq, timeStr);
            setSchedCron(derived);
            if (schedName.trim()) {
              saveScheduleMutation.mutate(derived);
            }
          }}
        />

        <div className="max-h-72 overflow-y-auto space-y-2">
          {schedules.length === 0 ? (
            <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-5 text-center text-xs text-zinc-400">
              暂无定时任务
            </div>
          ) : (
            schedules.map((s) => (
              <div
                key={s.id}
                className="rounded-xl border border-zinc-200 dark:border-zinc-800 p-3 flex flex-col gap-1.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 min-w-0">
                    <StatusIndicator
                      status={s.enabled ? "online" : "offline"}
                      label={s.enabled ? "启用" : "停用"}
                    />
                    <span className="truncate text-xs font-bold text-zinc-900 dark:text-zinc-100">
                      {s.name}
                    </span>
                    <code className="rounded bg-zinc-100 dark:bg-zinc-800 px-1.5 py-0.5 font-mono text-[10.5px] text-zinc-600 dark:text-zinc-300">
                      {s.cron_expr}
                    </code>
                  </div>
                  <div className="flex items-center gap-1 shrink-0">
                    <button
                      type="button"
                      onClick={() =>
                        toggleScheduleMutation.mutate({
                          id: s.id,
                          enabled: !s.enabled,
                        })
                      }
                      className="rounded px-1.5 py-0.5 text-[11px] text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                    >
                      {s.enabled ? "暂停" : "启用"}
                    </button>
                    <button
                      type="button"
                      onClick={() => startEditSchedule(s)}
                      className="rounded px-1.5 py-0.5 text-[11px] text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/40"
                    >
                      编辑
                    </button>
                    <button
                      type="button"
                      onClick={() => deleteScheduleMutation.mutate(s.id)}
                      className="rounded px-1.5 py-0.5 text-[11px] text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40"
                    >
                      删除
                    </button>
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-[10.5px] text-zinc-400">
                  <span className="font-mono">{s.action}</span>
                  {s.next_run_at && (
                    <span>· 下次运行: {formatRelativeTime(s.next_run_at)}</span>
                  )}
                  {s.last_run_at && (
                    <span>· 上次运行: {formatRelativeTime(s.last_run_at)}</span>
                  )}
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
};

export default AutomationSettingsTab;
