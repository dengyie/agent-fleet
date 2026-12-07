import React, { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type {
  MemoryRecord,
  ModelProfile,
  ModelProvider,
  ScheduleAction,
  ScheduleRecord,
  UserInfo,
} from "../api/types";
import AgentScheduleEditor, {
  type ScheduleFrequency,
} from "../components/ui/AgentScheduleEditor";
import {
  SettingsPanel,
  type SettingsItem,
  type SettingsSection,
} from "../components/ui/SettingsPanel";
import { StatusIndicator } from "../components/ui/StatusIndicator";
import { Tabs } from "../components/ui/Tabs";
import { Tag } from "../components/ui/Tag";
import { UiIcon } from "../components/ui/UiIcon";
import { formatBytes, formatEngine, formatRelativeTime } from "../utils/format";

export interface SettingsPageProps {
  user: UserInfo;
}

type SettingsTabId = "models" | "automation" | "system";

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

function maskKeyPreview(key: string): string {
  if (!key) return "未配置";
  if (key.startsWith("***")) return key;
  if (key.length <= 4) return "***";
  return `***${key.slice(-4)}`;
}

export const SettingsPage: React.FC<SettingsPageProps> = ({ user }) => {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();

  const initialTab = ((): SettingsTabId => {
    const raw = searchParams.get("tab");
    if (raw === "models" || raw === "automation" || raw === "system") return raw;
    return "models";
  })();

  const [activeTab, setActiveTab] = useState<SettingsTabId>(initialTab);
  const [activeSection, setActiveSection] = useState("account");

  useEffect(() => {
    const raw = searchParams.get("tab");
    if (raw === "models" || raw === "automation" || raw === "system") {
      setActiveTab(raw);
    }
  }, [searchParams]);

  const handleTabChange = (id: string) => {
    const next = id as SettingsTabId;
    setActiveTab(next);
    setSearchParams({ tab: next }, { replace: true });
  };

  // --- Tab 1: Models state ---
  const modelsQuery = useQuery({
    queryKey: ["settings-models"],
    queryFn: api.getModels,
  });

  const models = useMemo(
    () => modelsQuery.data?.models ?? [],
    [modelsQuery.data?.models]
  );

  const [editingModelId, setEditingModelId] = useState<string | null>(null);
  const [modelName, setModelName] = useState("");
  const [modelProvider, setModelProvider] = useState<ModelProvider>("openai");
  const [modelBaseUrl, setModelBaseUrl] = useState("https://api.openai.com/v1");
  const [modelApiKey, setModelApiKey] = useState("");
  const [modelIdName, setModelIdName] = useState("gpt-4o");
  const [modelMaxTokens, setModelMaxTokens] = useState("4096");
  const [modelIsDefault, setModelIsDefault] = useState(false);
  const [modelShowKey, setModelShowKey] = useState(false);
  const [modelError, setModelError] = useState<string | null>(null);

  const saveModelsMutation = useMutation({
    mutationFn: (nextModels: ModelProfile[]) => api.saveModels(nextModels),
    onSuccess: () => {
      setModelError(null);
      resetModelForm();
      void queryClient.invalidateQueries({ queryKey: ["settings-models"] });
    },
    onError: (err) => {
      setModelError(err instanceof Error ? err.message : "保存模型配置失败");
    },
  });

  function resetModelForm() {
    setEditingModelId(null);
    setModelName("");
    setModelProvider("openai");
    setModelBaseUrl("https://api.openai.com/v1");
    setModelApiKey("");
    setModelIdName("gpt-4o");
    setModelMaxTokens("4096");
    setModelIsDefault(false);
    setModelShowKey(false);
  }

  const startEditModel = (m: ModelProfile) => {
    setEditingModelId(m.id);
    setModelName(m.name);
    setModelProvider(m.provider === "anthropic" ? "anthropic" : "openai");
    setModelBaseUrl(m.base_url);
    setModelApiKey(m.api_key);
    setModelIdName(m.model);
    setModelMaxTokens(String(m.max_tokens || 4096));
    setModelIsDefault(m.is_default);
    setModelError(null);
  };

  const handleSaveModelForm = () => {
    const cleanName = modelName.trim() || modelIdName.trim();
    const cleanModel = modelIdName.trim();
    if (!cleanModel) {
      setModelError("请输入 Model ID（例如 gpt-4o 或 claude-3-7-sonnet-latest）");
      return;
    }
    const maxTokens = Math.max(256, Number.parseInt(modelMaxTokens, 10) || 4096);
    const id =
      editingModelId ||
      `mdl_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;

    const draft: ModelProfile = {
      id,
      name: cleanName,
      provider: modelProvider,
      base_url: modelBaseUrl.trim(),
      api_key: modelApiKey.trim(),
      model: cleanModel,
      max_tokens: maxTokens,
      is_default: modelIsDefault,
    };

    const existingIdx = models.findIndex((m) => m.id === id);
    let next =
      existingIdx >= 0
        ? models.map((m) => (m.id === id ? draft : m))
        : [...models, draft];

    if (draft.is_default) {
      next = next.map((m) => ({ ...m, is_default: m.id === draft.id }));
    } else if (next.length === 1) {
      next = [{ ...next[0], is_default: true }];
    }

    saveModelsMutation.mutate(next);
  };

  const handleSetDefaultModel = (id: string) => {
    const next = models.map((m) => ({ ...m, is_default: m.id === id }));
    saveModelsMutation.mutate(next);
  };

  const handleDeleteModel = (id: string) => {
    const next = models.filter((m) => m.id !== id);
    if (next.length > 0 && !next.some((m) => m.is_default)) {
      next[0] = { ...next[0], is_default: true };
    }
    saveModelsMutation.mutate(next);
  };

  // --- Tab 2: Memories & Schedules state ---
  const [memoryScopeFilter, setMemoryScopeFilter] = useState("");
  const [memorySearch, setMemorySearch] = useState("");
  const [memScope, setMemScope] = useState("global");
  const [memScopeId, setMemScopeId] = useState("");
  const [memKey, setMemKey] = useState("");
  const [memContent, setMemContent] = useState("");
  const [memTags, setMemTags] = useState("");
  const [memError, setMemError] = useState<string | null>(null);

  const memoriesQuery = useQuery({
    queryKey: ["memories", memoryScopeFilter, memorySearch],
    queryFn: () =>
      api.listMemories({
        scope: memoryScopeFilter || undefined,
        q: memorySearch.trim() || undefined,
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
      return api.upsertMemory({
        scope: memScope.trim() || "global",
        scope_id: memScopeId.trim() || undefined,
        key: memKey.trim(),
        content: memContent.trim(),
        tags,
      });
    },
    onSuccess: () => {
      setMemError(null);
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

  const [editingScheduleId, setEditingScheduleId] = useState<string | null>(null);
  const [schedName, setSchedName] = useState("");
  const [schedAction, setSchedAction] =
    useState<ScheduleAction>("assistant_prompt");
  const [schedNodeId, setSchedNodeId] = useState("");
  const [schedCron, setSchedCron] = useState("0 9 * * *");
  const [schedPrompt, setSchedPrompt] = useState("");
  const [schedEnabled, setSchedEnabled] = useState(true);
  const [schedError, setSchedError] = useState<string | null>(null);

  const resetScheduleForm = () => {
    setEditingScheduleId(null);
    setSchedName("");
    setSchedAction("assistant_prompt");
    setSchedNodeId("");
    setSchedCron("0 9 * * *");
    setSchedPrompt("");
    setSchedEnabled(true);
    setSchedError(null);
  };

  const startEditSchedule = (s: ScheduleRecord) => {
    setEditingScheduleId(s.id);
    setSchedName(s.name);
    setSchedAction(s.action);
    setSchedNodeId(s.node_id || "");
    setSchedCron(s.cron_expr);
    const payloadPrompt =
      s.payload && typeof s.payload.prompt === "string" ? s.payload.prompt : "";
    setSchedPrompt(payloadPrompt);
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

      const payload =
        schedAction === "assistant_prompt" || schedAction === "workflow"
          ? { prompt: schedPrompt.trim(), title: cleanName }
          : { command: schedPrompt.trim() };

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

  // --- Tab 3: System & Cache state (preserved) ---
  const systemQuery = useQuery({
    queryKey: ["system-info"],
    queryFn: api.getSystemInfo,
  });

  const nodesQuery = useQuery({
    queryKey: ["nodes"],
    queryFn: api.listNodes,
  });

  const nodes = useMemo(
    () => nodesQuery.data?.nodes ?? [],
    [nodesQuery.data?.nodes]
  );

  const logoutMutation = useMutation({
    mutationFn: api.authLogout,
    onSuccess: () => {
      queryClient.clear();
      void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
    },
  });

  const sections = useMemo<SettingsSection[]>(() => {
    const sys = systemQuery.data;
    const onlineNodes = nodes.filter((n) => n.status === "online");
    const totalCores = nodes.reduce(
      (acc, n) => acc + (n.telemetry?.cpu_cores ?? 0),
      0
    );
    const engineSet = new Set<string>();
    for (const node of nodes) {
      for (const [eng, ok] of Object.entries(node.telemetry?.engines ?? {})) {
        if (ok) engineSet.add(formatEngine(eng));
      }
    }

    return [
      {
        id: "account",
        title: "账户信息",
        icon: "user",
        description: "当前控制平面登录凭证与权限角色",
        items: [
          {
            id: "display-name",
            label: "显示名称",
            description: "用于会话列表与团队协作标识",
            value: user.display_name || user.username,
          },
          {
            id: "username",
            label: "用户名",
            value: `@${user.username}`,
          },
          {
            id: "role",
            label: "角色权限",
            description:
              user.role === "admin"
                ? "具备节点令牌签发与管理权限"
                : "标准工作台操作权限",
            value: user.role,
          },
          {
            id: "logout",
            label: "当前会话",
            description: "清除本地 Cookie 会话并退出控制台",
            actionText: logoutMutation.isPending ? "退出中..." : "退出登录",
          },
        ],
      },
      {
        id: "cache",
        title: "缓存策略与统计",
        icon: "layers",
        description: "Hub 本地热缓存状态与事件保留上限（/api/v1/system/info）",
        items: [
          {
            id: "hub-version",
            label: "Hub 版本",
            description: sys ? `Commit ${sys.commit || "dev"}` : "正在获取版本信息...",
            value: sys ? `${sys.version}` : "-",
            actionText: "刷新",
          },
          {
            id: "session-count",
            label: "已缓存会话数",
            value: sys ? `${sys.cache_stats.session_count}` : "-",
          },
          {
            id: "event-count",
            label: "已缓存事件条数",
            value: sys ? `${sys.cache_stats.event_count.toLocaleString()}` : "-",
          },
          {
            id: "db-bytes",
            label: "热缓存数据库占用",
            description: sys
              ? `配额上限 ${formatBytes(sys.cache_policy.max_bytes)}`
              : undefined,
            value: sys ? formatBytes(sys.cache_stats.db_bytes) : "-",
          },
          {
            id: "retention-days",
            label: "热缓存保留周期",
            description: "超过保留天数的历史事件将按需从节点冷源拉取",
            value: sys ? `${sys.cache_policy.retention_days} 天` : "-",
          },
          {
            id: "max-events",
            label: "单会话热事件上限",
            value: sys ? `${sys.cache_policy.max_events_per_session} 条` : "-",
          },
        ],
      },
      {
        id: "nodes",
        title: "节点概览",
        icon: "monitor",
        description: "已接入控制平面的计算节点汇总",
        items: [
          {
            id: "node-online",
            label: "在线 / 总节点数",
            value: `${onlineNodes.length} / ${nodes.length}`,
            actionText: "管理节点",
          },
          {
            id: "total-cores",
            label: "集群总 CPU 核心",
            value: `${totalCores} Cores`,
          },
          {
            id: "engines",
            label: "可用 Agent 引擎",
            value: engineSet.size > 0 ? Array.from(engineSet).join(", ") : "暂无",
          },
        ],
      },
    ];
  }, [systemQuery.data, nodes, user, logoutMutation.isPending]);

  const handleItemAction = (sectionId: string, item: SettingsItem) => {
    if (sectionId === "account" && item.id === "logout") {
      logoutMutation.mutate();
      return;
    }
    if (sectionId === "cache" && item.id === "hub-version") {
      void systemQuery.refetch();
      return;
    }
    if (sectionId === "nodes" && item.id === "node-online") {
      navigate("/fleet");
    }
  };

  return (
    <div className="h-full overflow-y-auto p-4 sm:p-6">
      <div className="mx-auto max-w-5xl space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-zinc-900 dark:text-zinc-100">
              控制平面设置
            </h1>
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              管理主助手模型源、全局记忆、定时调度任务与 Hub 缓存策略
            </p>
          </div>
          {systemQuery.isFetching && (
            <span className="inline-flex items-center gap-1.5 text-xs text-zinc-400">
              <UiIcon name="loader" size={14} className="animate-spin" />
              同步中
            </span>
          )}
        </div>

        <Tabs
          activeId={activeTab}
          onChange={handleTabChange}
          tabs={[
            {
              id: "models",
              label: "模型源 (Models)",
              icon: "sparkles",
              badge: models.length,
            },
            {
              id: "automation",
              label: "记忆与定时 (Memories & Schedules)",
              icon: "calendar",
              badge: memories.length + schedules.length,
            },
            {
              id: "system",
              label: "系统与缓存 (System & Cache)",
              icon: "sliders",
            },
          ]}
        />

        {/* Tab 1: Models */}
        {activeTab === "models" && (
          <div className="grid grid-cols-1 lg:grid-cols-5 gap-5">
            {/* Existing Model Profiles */}
            <div className="lg:col-span-3 space-y-3">
              <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
                <div className="flex items-center justify-between">
                  <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                    已配置 LLM 模型源 ({models.length})
                  </h2>
                  {modelsQuery.isFetching && (
                    <UiIcon
                      name="loader"
                      size={13}
                      className="animate-spin text-zinc-400"
                    />
                  )}
                </div>

                {models.length === 0 ? (
                  <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 p-6 text-center text-xs text-zinc-400">
                    暂未配置模型源，请在右侧添加 OpenAI 或 Anthropic 兼容端点
                  </div>
                ) : (
                  <div className="space-y-2.5">
                    {models.map((m) => (
                      <div
                        key={m.id}
                        className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                              {m.name || m.model}
                            </span>
                            <Tag
                              size="sm"
                              tone={
                                m.provider === "anthropic" ? "amber" : "indigo"
                              }
                              label={m.provider}
                            />
                            {m.is_default && (
                              <Tag size="sm" tone="emerald" label="默认模型" />
                            )}
                          </div>
                          <div className="text-[11px] font-mono text-zinc-500 dark:text-zinc-400 truncate">
                            {m.model} · max_tokens={m.max_tokens || 4096}
                          </div>
                          <div className="text-[11px] text-zinc-400 truncate">
                            {m.base_url || "(默认端点)"} · Key:{" "}
                            <span className="font-mono">
                              {maskKeyPreview(m.api_key)}
                            </span>
                          </div>
                        </div>

                        <div className="flex items-center gap-1.5 shrink-0">
                          {!m.is_default && (
                            <button
                              type="button"
                              onClick={() => handleSetDefaultModel(m.id)}
                              disabled={saveModelsMutation.isPending}
                              className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                            >
                              设为默认
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => startEditModel(m)}
                            className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/40"
                          >
                            编辑
                          </button>
                          <button
                            type="button"
                            onClick={() => handleDeleteModel(m.id)}
                            disabled={saveModelsMutation.isPending}
                            className="rounded-lg border border-rose-200 dark:border-rose-900/60 px-2 py-1 text-[11px] font-medium text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40"
                          >
                            删除
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>

            {/* Add / Edit Model Form */}
            <div className="lg:col-span-2">
              <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
                <div className="flex items-center justify-between">
                  <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                    {editingModelId ? "编辑模型配置" : "新增模型源"}
                  </h2>
                  {editingModelId && (
                    <button
                      type="button"
                      onClick={resetModelForm}
                      className="text-[11px] text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"
                    >
                      取消编辑
                    </button>
                  )}
                </div>

                {modelError && (
                  <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-[11px] text-rose-700 dark:text-rose-300">
                    {modelError}
                  </div>
                )}

                <div className="space-y-2.5">
                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                      显示名称
                    </label>
                    <input
                      type="text"
                      value={modelName}
                      onChange={(e) => setModelName(e.target.value)}
                      placeholder="例如：GPT-4o / Claude Sonnet"
                      className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                    />
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                      协议类型 (Provider)
                    </label>
                    <div className="grid grid-cols-2 gap-2">
                      {(["openai", "anthropic"] as ModelProvider[]).map((prov) => (
                        <button
                          key={prov}
                          type="button"
                          onClick={() => {
                            setModelProvider(prov);
                            if (
                              !editingModelId &&
                              (modelBaseUrl === "https://api.openai.com/v1" ||
                                modelBaseUrl === "https://api.anthropic.com" ||
                                !modelBaseUrl)
                            ) {
                              setModelBaseUrl(
                                prov === "anthropic"
                                  ? "https://api.anthropic.com"
                                  : "https://api.openai.com/v1"
                              );
                            }
                            if (
                              !editingModelId &&
                              (modelIdName === "gpt-4o" ||
                                modelIdName === "claude-3-7-sonnet-latest")
                            ) {
                              setModelIdName(
                                prov === "anthropic"
                                  ? "claude-3-7-sonnet-latest"
                                  : "gpt-4o"
                              );
                            }
                          }}
                          className={`rounded-xl border py-1.5 text-xs font-semibold capitalize transition-colors ${
                            modelProvider === prov
                              ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                              : "border-zinc-200 dark:border-zinc-700 text-zinc-600 dark:text-zinc-400"
                          }`}
                        >
                          {prov}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                      Model ID
                    </label>
                    <input
                      type="text"
                      value={modelIdName}
                      onChange={(e) => setModelIdName(e.target.value)}
                      placeholder="gpt-4o / claude-3-7-sonnet-latest"
                      className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                    />
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                      Base URL
                    </label>
                    <input
                      type="text"
                      value={modelBaseUrl}
                      onChange={(e) => setModelBaseUrl(e.target.value)}
                      placeholder="https://api.openai.com/v1"
                      className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                    />
                  </div>

                  <div>
                    <div className="flex items-center justify-between mb-1">
                      <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                        API Key (AEAD 加密存储)
                      </label>
                      <button
                        type="button"
                        onClick={() => setModelShowKey((v) => !v)}
                        className="text-[10.5px] text-indigo-500 hover:underline"
                      >
                        {modelShowKey ? "隐藏" : "显示"}
                      </button>
                    </div>
                    <input
                      type={modelShowKey ? "text" : "password"}
                      value={modelApiKey}
                      onChange={(e) => setModelApiKey(e.target.value)}
                      placeholder={
                        editingModelId ? "保持掩码或输入新密钥" : "sk-..."
                      }
                      className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-2.5 items-end">
                    <div>
                      <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                        Max Tokens
                      </label>
                      <input
                        type="number"
                        min={256}
                        value={modelMaxTokens}
                        onChange={(e) => setModelMaxTokens(e.target.value)}
                        className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                      />
                    </div>
                    <label className="flex items-center gap-2 rounded-xl border border-zinc-200 dark:border-zinc-800 px-3 py-1.5 text-xs cursor-pointer">
                      <input
                        type="checkbox"
                        checked={modelIsDefault}
                        onChange={(e) => setModelIsDefault(e.target.checked)}
                        className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                      />
                      <span className="text-zinc-700 dark:text-zinc-300">
                        设为默认
                      </span>
                    </label>
                  </div>

                  <button
                    type="button"
                    disabled={saveModelsMutation.isPending}
                    onClick={handleSaveModelForm}
                    className="w-full inline-flex items-center justify-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
                  >
                    {saveModelsMutation.isPending && (
                      <UiIcon name="loader" size={13} className="animate-spin" />
                    )}
                    <span>{editingModelId ? "保存修改" : "添加模型源"}</span>
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Tab 2: Memories & Schedules */}
        {activeTab === "automation" && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
            {/* Memories CRUD */}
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
                  <button
                    type="button"
                    disabled={upsertMemoryMutation.isPending}
                    onClick={() => upsertMemoryMutation.mutate()}
                    className="rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
                  >
                    保存记忆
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
                              setMemScope(m.scope);
                              setMemScopeId(m.scope_id || "");
                              setMemKey(m.key);
                              setMemContent(m.content);
                              setMemTags((m.tags || []).join(", "));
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

            {/* Schedules CRUD + AgentScheduleEditor */}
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
                    <option value="assistant_prompt">
                      assistant_prompt (主助手对话)
                    </option>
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

                <textarea
                  rows={2}
                  value={schedPrompt}
                  onChange={(e) => setSchedPrompt(e.target.value)}
                  placeholder="触发后执行的 Prompt 或指令内容..."
                  className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 resize-y"
                />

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
                          <span>
                            · 下次运行: {formatRelativeTime(s.next_run_at)}
                          </span>
                        )}
                        {s.last_run_at && (
                          <span>
                            · 上次运行: {formatRelativeTime(s.last_run_at)}
                          </span>
                        )}
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        )}

        {/* Tab 3: System & Cache (preserved) */}
        {activeTab === "system" && (
          <SettingsPanel
            sections={sections}
            activeId={activeSection}
            onSectionChange={setActiveSection}
            onItemAction={handleItemAction}
          />
        )}
      </div>
    </div>
  );
};

export default SettingsPage;
