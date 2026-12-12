import React, { useEffect, useMemo, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type {
  APIKeyInfo,
  KomariConfig,
  MCPConnector,
  MemoryRecord,
  ModelProfile,
  ModelProvider,
  NotificationSettings,
  ProviderAccountRecord,
  ScheduleAction,
  ScheduleRecord,
  UsageBucket,
  UserInfo,
} from "../api/types";
import AgentScheduleEditor, {
  type ScheduleFrequency,
} from "../components/ui/AgentScheduleEditor";
import ApiKeyTable, { type ApiKeyRow } from "../components/ui/ApiKeyTable";
import { DataTable, type DataTableColumn } from "../components/ui/DataTable";
import McpConnectPanel, {
  type McpClientTab,
} from "../components/ui/McpConnectPanel";
import {
  SettingsPanel,
  type SettingsItem,
  type SettingsSection,
} from "../components/ui/SettingsPanel";
import StatCard from "../components/ui/StatCard";
import { StatusIndicator } from "../components/ui/StatusIndicator";
import { Tabs } from "../components/ui/Tabs";
import { Tag } from "../components/ui/Tag";
import TokenCostBreakdown, {
  type TokenCostSegment,
  type TokenUsageRow,
} from "../components/ui/TokenCostBreakdown";
import { UiIcon } from "../components/ui/UiIcon";
import { AGYControlMatrix } from "../components/agy/AGYControlMatrix";
import { NodeEngineQuotaBoard } from "../components/usage/NodeEngineQuotaBoard";
import {
  formatBytes,
  formatEngine,
  formatRelativeTime,
  SELECTABLE_ENGINES,
} from "../utils/format";

export interface SettingsPageProps {
  user: UserInfo;
}

type SettingsTabId =
  | "models"
  | "agy"
  | "automation"
  | "mcp"
  | "notifications"
  | "usage"
  | "system";

const VALID_TABS: SettingsTabId[] = [
  "models",
  "agy",
  "automation",
  "mcp",
  "notifications",
  "usage",
  "system",
];

const SCHEDULE_FREQUENCIES: ScheduleFrequency[] = [
  { id: "hourly", label: "每小时", expression: "0 * * * *" },
  { id: "daily", label: "每天", expression: "0 9 * * *" },
  { id: "weekdays", label: "工作日", expression: "0 9 * * 1-5" },
  { id: "weekly", label: "每周一", expression: "0 9 * * 1" },
];

const USAGE_COLUMNS: DataTableColumn[] = [
  { key: "key", label: "维度标识", align: "left" },
  { key: "requests", label: "请求次数", align: "right" },
  { key: "tokens_in", label: "输入 Tokens", align: "right" },
  { key: "tokens_out", label: "输出 Tokens", align: "right" },
  { key: "cost_usd", label: "费用 (USD)", align: "right" },
];

const GH_TABLE_COLUMNS: DataTableColumn[] = [
  { key: "node", label: "节点名称", align: "left" },
  { key: "status", label: "节点状态", align: "left" },
  { key: "installed", label: "gh CLI", align: "left" },
  { key: "auth", label: "登录账号", align: "left" },
  { key: "host", label: "GitHub Host", align: "left" },
  { key: "checked", label: "检测时间", align: "right" },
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

function formatUsd(val: number): string {
  if (val >= 100) return `$${val.toFixed(0)}`;
  if (val >= 1) return `$${val.toFixed(2)}`;
  return `$${val.toFixed(4)}`;
}

function parseHeadersText(raw: string): Record<string, string> | undefined {
  const lines = raw
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length === 0) return undefined;
  const out: Record<string, string> = {};
  for (const line of lines) {
    const idx = line.indexOf(":");
    if (idx <= 0) continue;
    const k = line.slice(0, idx).trim();
    const v = line.slice(idx + 1).trim();
    if (k && v) out[k] = v;
  }
  return Object.keys(out).length > 0 ? out : undefined;
}

export const SettingsPage: React.FC<SettingsPageProps> = ({ user }) => {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const isAdmin = user.role === "admin";
  const [searchParams, setSearchParams] = useSearchParams();

  const initialTab = ((): SettingsTabId => {
    const raw = searchParams.get("tab") as SettingsTabId | null;
    if (raw && VALID_TABS.includes(raw)) return raw;
    return "models";
  })();

  const [activeTab, setActiveTab] = useState<SettingsTabId>(initialTab);
  const [activeSection, setActiveSection] = useState("account");

  useEffect(() => {
    const raw = searchParams.get("tab") as SettingsTabId | null;
    if (raw && VALID_TABS.includes(raw)) {
      setActiveTab(raw);
    }
  }, [searchParams]);

  const handleTabChange = (id: string) => {
    const next = id as SettingsTabId;
    setActiveTab(next);
    setSearchParams({ tab: next }, { replace: true, state: location.state });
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

  // --- Tab 1B: Admin Provider Accounts state ---
  const [paFilterProvider, setPaFilterProvider] = useState("");
  const [paEditingId, setPaEditingId] = useState<string | null>(null);
  const [paProvider, setPaProvider] = useState("anthropic");
  const [paSlot, setPaSlot] = useState("1");
  const [paLabel, setPaLabel] = useState("");
  const [paStatus, setPaStatus] = useState("active");
  const [paCredsText, setPaCredsText] = useState("");
  const [paShowCreds, setPaShowCreds] = useState(false);
  const [paMetaText, setPaMetaText] = useState("");
  const [paError, setPaError] = useState<string | null>(null);

  const providerAccountsQuery = useQuery({
    queryKey: ["provider-accounts", paFilterProvider],
    queryFn: () => api.listProviderAccounts(paFilterProvider || undefined),
    enabled: isAdmin,
  });

  const providerAccounts = useMemo<ProviderAccountRecord[]>(
    () => providerAccountsQuery.data?.accounts ?? [],
    [providerAccountsQuery.data?.accounts]
  );

  function resetProviderAccountForm() {
    setPaEditingId(null);
    setPaProvider("anthropic");
    setPaSlot("1");
    setPaLabel("");
    setPaStatus("active");
    setPaCredsText("");
    setPaShowCreds(false);
    setPaMetaText("");
    setPaError(null);
  }

  const startEditProviderAccount = (acc: ProviderAccountRecord) => {
    setPaEditingId(acc.id);
    setPaProvider(acc.provider);
    setPaSlot(String(acc.slot));
    setPaLabel(acc.label || "");
    setPaStatus(acc.status || "active");
    setPaCredsText("");
    setPaShowCreds(false);
    if (acc.metadata && typeof acc.metadata === "object") {
      try {
        setPaMetaText(JSON.stringify(acc.metadata, null, 2));
      } catch {
        setPaMetaText("");
      }
    } else {
      setPaMetaText("");
    }
    setPaError(null);
  };

  const upsertProviderAccountMutation = useMutation({
    mutationFn: () => {
      const cleanProvider = paProvider.trim();
      if (!cleanProvider) throw new Error("请输入供应商名称 (provider)");
      const slotNum = Number.parseInt(paSlot, 10);
      if (Number.isNaN(slotNum) || slotNum < 0) {
        throw new Error("Slot 必须为非负整数");
      }

      const rawCreds = paCredsText.trim();
      if (!rawCreds && !paEditingId) {
        throw new Error("请输入 API Key / Token 或 JSON 凭证");
      }
      let credentials: Record<string, unknown> = {};
      if (rawCreds) {
        if (rawCreds.startsWith("{")) {
          let parsed: unknown;
          try {
            parsed = JSON.parse(rawCreds);
          } catch {
            throw new Error("凭证 JSON 格式不合法");
          }
          if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
            throw new Error("凭证 JSON 必须是对象，例如 {\"api_key\":\"sk-...\"}");
          }
          credentials = parsed as Record<string, unknown>;
        } else {
          credentials = { api_key: rawCreds };
        }
      }

      let metadata: Record<string, unknown> | undefined;
      const rawMeta = paMetaText.trim();
      if (rawMeta) {
        let parsedMeta: unknown;
        try {
          parsedMeta = JSON.parse(rawMeta);
        } catch {
          throw new Error("Metadata JSON 格式不合法");
        }
        if (!parsedMeta || typeof parsedMeta !== "object" || Array.isArray(parsedMeta)) {
          throw new Error("Metadata 必须是 JSON 对象，例如 {\"tier\":\"max\"}");
        }
        metadata = parsedMeta as Record<string, unknown>;
      }

      return api.upsertProviderAccount({
        id: paEditingId || undefined,
        provider: cleanProvider,
        label: paLabel.trim() || undefined,
        slot: slotNum,
        status: paStatus.trim() || "active",
        credentials,
        metadata,
      });
    },
    onSuccess: () => {
      setPaError(null);
      resetProviderAccountForm();
      void queryClient.invalidateQueries({ queryKey: ["provider-accounts"] });
    },
    onError: (err) => {
      setPaError(err instanceof Error ? err.message : "保存供应商凭据失败");
    },
  });

  const deleteProviderAccountMutation = useMutation({
    mutationFn: (id: string) => api.deleteProviderAccount(id),
    onSuccess: () => {
      setPaError(null);
      void queryClient.invalidateQueries({ queryKey: ["provider-accounts"] });
    },
    onError: (err) => {
      setPaError(err instanceof Error ? err.message : "删除供应商凭据失败");
    },
  });

  // --- Shared Nodes Query (AGY Slots, MCP/GH table, Schedules, System) ---
  const nodesQuery = useQuery({
    queryKey: ["nodes"],
    queryFn: api.listNodes,
  });

  const nodes = useMemo(
    () => nodesQuery.data?.nodes ?? [],
    [nodesQuery.data?.nodes]
  );

  // --- Tab 2: AGY 1-10 Slots state ---
  const [agyHintCopied, setAgyHintCopied] = useState(false);

  // --- Tab 3: Memories & Schedules state ---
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

  // --- Tab 4: MCP & GitHub state ---
  const origin =
    typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8790";
  const mcpEndpointUrl = `${origin}/api/v1/mcp`;
  const [mcpUrlCopied, setMcpUrlCopied] = useState(false);

  const mcpClients = useMemo<McpClientTab[]>(
    () => [
      {
        id: "claude",
        label: "Claude Desktop / Code",
        mark: "◆",
        steps: [
          "打开 Claude Desktop 或 Claude Code 的 MCP 配置文件（claude_desktop_config.json / .mcp.json）。",
          `添加只读 HTTP MCP 端点：${mcpEndpointUrl}（仅暴露 fleet_list_* 只读工具）。`,
          "保存配置并重启客户端即可查询节点、会话、服务与告警状态。",
        ],
        snippet: JSON.stringify(
          {
            mcpServers: {
              "agent-fleet": {
                type: "http",
                url: mcpEndpointUrl,
                headers: {
                  Authorization: "Bearer <YOUR_API_KEY>",
                },
              },
            },
          },
          null,
          2
        ),
      },
      {
        id: "cursor",
        label: "Cursor",
        mark: "▸",
        steps: [
          "在 Cursor Settings → Features → MCP Servers 中点击 Add new MCP server。",
          `选择 HTTP / Streamable HTTP 类型，填入 URL: ${mcpEndpointUrl}。`,
          "配置请求头 Authorization: Bearer <YOUR_API_KEY> 后即可在 Cursor Chat 中只读检索 Fleet 状态。",
        ],
        snippet: JSON.stringify(
          {
            mcpServers: {
              "agent-fleet": {
                url: mcpEndpointUrl,
                headers: {
                  Authorization: "Bearer <YOUR_API_KEY>",
                },
              },
            },
          },
          null,
          2
        ),
      },
      {
        id: "curl",
        label: "JSON-RPC 调试",
        mark: "⌘",
        steps: [
          "Hub MCP 端点实现标准 JSON-RPC 2.0（initialize / tools/list / tools/call）。",
          "使用下方创建的 API Key 通过 Bearer Token 鉴权（也可携带控制台 Cookie）。",
        ],
        snippet: `curl -X POST "${mcpEndpointUrl}" \\\n  -H "Authorization: Bearer <YOUR_API_KEY>" \\\n  -H "Content-Type: application/json" \\\n  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'`,
      },
    ],
    [mcpEndpointUrl]
  );

  const mcpQuery = useQuery({
    queryKey: ["mcp-connectors"],
    queryFn: api.listMCPConnectors,
  });

  const connectors = useMemo<MCPConnector[]>(
    () => mcpQuery.data?.connectors ?? [],
    [mcpQuery.data?.connectors]
  );

  const [editingConnectorId, setEditingConnectorId] = useState<string | null>(null);
  const [connName, setConnName] = useState("");
  const [connUrl, setConnUrl] = useState("");
  const [connHeadersText, setConnHeadersText] = useState("");
  const [connEnabled, setConnEnabled] = useState(true);
  const [connError, setConnError] = useState<string | null>(null);
  const [connNotice, setConnNotice] = useState<string | null>(null);

  const resetConnectorForm = () => {
    setEditingConnectorId(null);
    setConnName("");
    setConnUrl("");
    setConnHeadersText("");
    setConnEnabled(true);
    setConnError(null);
  };

  const startEditConnector = (c: MCPConnector) => {
    setEditingConnectorId(c.id);
    setConnName(c.name);
    setConnUrl(c.url);
    setConnEnabled(c.enabled);
    const hdrLines = Object.entries(c.headers ?? {}).map(
      ([k, v]) => `${k}: ${v}`
    );
    setConnHeadersText(hdrLines.join("\n"));
    setConnError(null);
    setConnNotice(null);
  };

  const upsertConnectorMutation = useMutation({
    mutationFn: () => {
      if (!connName.trim()) throw new Error("请输入连接器名称");
      if (!connUrl.trim()) throw new Error("请输入 MCP HTTP Endpoint URL");
      return api.upsertMCPConnector({
        id: editingConnectorId || undefined,
        name: connName.trim(),
        url: connUrl.trim(),
        headers: parseHeadersText(connHeadersText),
        enabled: connEnabled,
      });
    },
    onSuccess: () => {
      setConnError(null);
      setConnNotice("MCP 连接器已加密保存");
      resetConnectorForm();
      void queryClient.invalidateQueries({ queryKey: ["mcp-connectors"] });
    },
    onError: (err) => {
      setConnError(err instanceof Error ? err.message : "保存 MCP 连接器失败");
    },
  });

  const deleteConnectorMutation = useMutation({
    mutationFn: (id: string) => api.deleteMCPConnector(id),
    onSuccess: () => {
      setConnError(null);
      void queryClient.invalidateQueries({ queryKey: ["mcp-connectors"] });
    },
    onError: (err) => {
      setConnError(err instanceof Error ? err.message : "删除连接器失败");
    },
  });

  const probeConnectorMutation = useMutation({
    mutationFn: (id: string) => api.probeMCPConnector(id),
    onSuccess: (res) => {
      if (res.probe_error) {
        setConnNotice(null);
        setConnError(res.probe_error);
      } else {
        setConnError(null);
        setConnNotice(
          `探测成功：${res.connector.name} 可用工具数 ${res.connector.last_tools_count}`
        );
      }
      void queryClient.invalidateQueries({ queryKey: ["mcp-connectors"] });
    },
    onError: (err) => {
      setConnNotice(null);
      setConnError(err instanceof Error ? err.message : "探测 MCP 连接器失败");
    },
  });

  // --- API Keys state ---
  const apiKeysQuery = useQuery({
    queryKey: ["api-keys"],
    queryFn: api.listAPIKeys,
  });

  const apiKeys = useMemo<APIKeyInfo[]>(
    () => apiKeysQuery.data?.api_keys ?? [],
    [apiKeysQuery.data?.api_keys]
  );

  const apiKeyRows = useMemo<ApiKeyRow[]>(
    () =>
      apiKeys.map((k) => ({
        id: k.id,
        name: `${k.name}${k.scopes?.length ? ` [${k.scopes.join(", ")}]` : ""}`,
        preview: `${k.prefix}...`,
        created: k.created_at ? formatRelativeTime(k.created_at) : undefined,
        status: k.revoked_at ? "revoked" : "active",
      })),
    [apiKeys]
  );

  const [apiKeyModalOpen, setApiKeyModalOpen] = useState(false);
  const [newKeyName, setNewKeyName] = useState("");
  const [newKeyScopes, setNewKeyScopes] = useState("mcp");
  const [createdPlaintextKey, setCreatedPlaintextKey] = useState<string | null>(null);
  const [plaintextCopied, setPlaintextCopied] = useState(false);
  const [apiKeyError, setApiKeyError] = useState<string | null>(null);

  const createAPIKeyMutation = useMutation({
    mutationFn: () => {
      const name = newKeyName.trim();
      if (!name) throw new Error("请输入 API Key 名称");
      const scopes = newKeyScopes
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      return api.createAPIKey({
        name,
        scopes: scopes.length > 0 ? scopes : ["mcp"],
      });
    },
    onSuccess: (res) => {
      setApiKeyError(null);
      setApiKeyModalOpen(false);
      setNewKeyName("");
      setNewKeyScopes("mcp");
      setCreatedPlaintextKey(res.key);
      setPlaintextCopied(false);
      void queryClient.invalidateQueries({ queryKey: ["api-keys"] });
    },
    onError: (err) => {
      setApiKeyError(err instanceof Error ? err.message : "创建 API Key 失败");
    },
  });

  const revokeAPIKeyMutation = useMutation({
    mutationFn: (id: string) => api.revokeAPIKey(id),
    onSuccess: () => {
      setApiKeyError(null);
      void queryClient.invalidateQueries({ queryKey: ["api-keys"] });
    },
    onError: (err) => {
      setApiKeyError(err instanceof Error ? err.message : "吊销 API Key 失败");
    },
  });

  const ghRows = useMemo(
    () =>
      nodes.map((n) => {
        const gh = n.telemetry?.gh_status;
        return {
          node: n.name,
          status: n.status,
          installed: gh ? (gh.installed ? "已安装" : "未安装") : "未上报",
          auth: gh?.logged_in
            ? gh.username || "已登录"
            : gh?.installed
              ? gh.error || "未登录"
              : "-",
          host: gh?.host || "-",
          checked: gh?.checked_at ? formatRelativeTime(gh.checked_at) : "-",
        };
      }),
    [nodes]
  );

  // --- Tab 5: Notifications & Komari state ---
  const notificationsQuery = useQuery({
    queryKey: ["settings-notifications"],
    queryFn: api.getNotifications,
    enabled: isAdmin,
  });

  const komariQuery = useQuery({
    queryKey: ["settings-komari"],
    queryFn: api.getKomari,
    enabled: isAdmin,
  });

  const [notifForm, setNotifForm] = useState<NotificationSettings>({
    telegram_bot_token: "",
    telegram_chat_id: "",
    webhook_url: "",
    notify_on_incident: true,
    notify_on_resolve: true,
    notify_on_node_offline: true,
    notify_on_approval: false,
    notify_on_workflow: false,
  });
  const [clearTgToken, setClearTgToken] = useState(false);
  const [clearWebhookSecret, setClearWebhookSecret] = useState(false);
  const [showTgToken, setShowTgToken] = useState(false);
  const [notifNotice, setNotifNotice] = useState<string | null>(null);
  const [notifError, setNotifError] = useState<string | null>(null);

  useEffect(() => {
    if (!notificationsQuery.data) return;
    setNotifForm({
      telegram_bot_token: notificationsQuery.data.telegram_bot_token ?? "",
      telegram_chat_id: notificationsQuery.data.telegram_chat_id ?? "",
      webhook_url: notificationsQuery.data.webhook_url ?? "",
      notify_on_incident: notificationsQuery.data.notify_on_incident ?? true,
      notify_on_resolve: notificationsQuery.data.notify_on_resolve ?? true,
      notify_on_node_offline:
        notificationsQuery.data.notify_on_node_offline ?? true,
      notify_on_approval: notificationsQuery.data.notify_on_approval ?? false,
      notify_on_workflow: notificationsQuery.data.notify_on_workflow ?? false,
    });
    setClearTgToken(false);
    setClearWebhookSecret(false);
  }, [notificationsQuery.data]);

  const saveNotifMutation = useMutation({
    mutationFn: () =>
      api.saveNotifications({
        ...notifForm,
        ...(clearTgToken ? { clear_telegram_bot_token: true } : {}),
        ...(clearWebhookSecret ? { clear_webhook_secret: true } : {}),
      }),
    onSuccess: () => {
      setNotifError(null);
      setClearTgToken(false);
      setClearWebhookSecret(false);
      setNotifNotice("告警通知配置已加密保存");
      void queryClient.invalidateQueries({ queryKey: ["settings-notifications"] });
    },
    onError: (err) => {
      setNotifError(err instanceof Error ? err.message : "保存告警通知失败");
    },
  });

  const testNotifMutation = useMutation({
    mutationFn: api.testNotifications,
    onSuccess: (res) => {
      setNotifError(null);
      setNotifNotice(res.message || "测试通知已发送，请检查 Telegram / Webhook 接收端");
    },
    onError: (err) => {
      setNotifError(err instanceof Error ? err.message : "发送测试通知失败");
    },
  });

  const [komariForm, setKomariForm] = useState<KomariConfig>({
    enabled: false,
    base_url: "",
    api_token: "",
  });
  const [showKomariToken, setShowKomariToken] = useState(false);
  const [komariNotice, setKomariNotice] = useState<string | null>(null);
  const [komariError, setKomariError] = useState<string | null>(null);

  useEffect(() => {
    if (!komariQuery.data) return;
    setKomariForm({
      enabled: Boolean(komariQuery.data.enabled),
      base_url: komariQuery.data.base_url ?? "",
      api_token: komariQuery.data.api_token ?? "",
    });
  }, [komariQuery.data]);

  const saveKomariMutation = useMutation({
    mutationFn: () => api.saveKomari(komariForm),
    onSuccess: () => {
      setKomariError(null);
      setKomariNotice("Komari 配置已保存");
      void queryClient.invalidateQueries({ queryKey: ["settings-komari"] });
      void queryClient.invalidateQueries({ queryKey: ["komari-summary"] });
    },
    onError: (err) => {
      setKomariError(err instanceof Error ? err.message : "保存 Komari 配置失败");
    },
  });

  // --- Tab 6: Usage Analytics state ---
  const [usageDays, setUsageDays] = useState<number>(30);
  const [usageDim, setUsageDim] = useState<
    "by_model" | "by_provider" | "by_node" | "by_date"
  >("by_model");

  const usageQuery = useQuery({
    queryKey: ["usage-summary", usageDays],
    queryFn: () => api.getUsageSummary(usageDays),
  });

  const usageReport = usageQuery.data?.summary;
  const nodeEngineQuotas = useMemo(
    () => usageQuery.data?.node_engine_quotas ?? [],
    [usageQuery.data?.node_engine_quotas]
  );

  const costSegments = useMemo<TokenCostSegment[]>(() => {
    if (!usageReport) return [];
    const byProvider = usageReport.by_provider ?? [];
    const byModel = usageReport.by_model ?? [];
    const source = byProvider.length > 0 ? byProvider : byModel;
    return source.map((b) => ({
      id: b.key || "unknown",
      label: b.key || "(unknown)",
      amountUsd: b.cost_usd ?? 0,
    }));
  }, [usageReport]);

  const tokenUsageRows = useMemo<TokenUsageRow[]>(() => {
    if (!usageReport) return [];
    const totalTokens =
      (usageReport.total_tokens_in ?? 0) + (usageReport.total_tokens_out ?? 0);
    return (usageReport.by_model ?? []).slice(0, 8).map((b) => {
      const tokens = (b.tokens_in ?? 0) + (b.tokens_out ?? 0);
      const percent =
        totalTokens > 0 ? Math.round((tokens / totalTokens) * 100) : 0;
      return {
        id: b.key || "unknown",
        label: b.key || "(unknown)",
        tokens,
        percent,
      };
    });
  }, [usageReport]);

  const activeUsageBuckets = useMemo<UsageBucket[]>(() => {
    if (!usageReport) return [];
    return usageReport[usageDim] ?? [];
  }, [usageReport, usageDim]);

  const usageTableRows = useMemo(
    () =>
      activeUsageBuckets.map((b) => ({
        key: b.key || "(hub / local)",
        requests: b.requests.toLocaleString("en-US"),
        tokens_in: b.tokens_in.toLocaleString("en-US"),
        tokens_out: b.tokens_out.toLocaleString("en-US"),
        cost_usd: formatUsd(b.cost_usd),
      })),
    [activeUsageBuckets]
  );

  const dailyCostTrend = useMemo(
    () => (usageReport?.by_date ?? []).map((b) => b.cost_usd),
    [usageReport]
  );
  const dailyReqTrend = useMemo(
    () => (usageReport?.by_date ?? []).map((b) => b.requests),
    [usageReport]
  );

  // --- Tab 7: System & Cache state (preserved) ---
  const systemQuery = useQuery({
    queryKey: ["system-info"],
    queryFn: api.getSystemInfo,
  });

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
            value: sys?.version ? `${sys.version}` : "-",
            actionText: "刷新",
          },
          {
            id: "session-count",
            label: "已缓存会话数",
            value: sys?.cache_stats ? `${sys.cache_stats.session_count}` : "-",
          },
          {
            id: "event-count",
            label: "已缓存事件条数",
            value: sys?.cache_stats ? `${sys.cache_stats.event_count.toLocaleString()}` : "-",
          },
          {
            id: "db-bytes",
            label: "热缓存数据库占用",
            description: sys?.cache_policy
              ? `配额上限 ${formatBytes(sys.cache_policy.max_bytes)}`
              : undefined,
            value: sys?.cache_stats ? formatBytes(sys.cache_stats.db_bytes) : "-",
          },
          {
            id: "retention-days",
            label: "热缓存保留周期",
            description: "超过保留天数的历史事件将按需从节点冷源拉取",
            value: sys?.cache_policy ? `${sys.cache_policy.retention_days} 天` : "-",
          },
          {
            id: "max-events",
            label: "单会话热事件上限",
            value: sys?.cache_policy ? `${sys.cache_policy.max_events_per_session} 条` : "-",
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
      <div className="mx-auto max-w-6xl space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-zinc-900 dark:text-zinc-100">
              控制平面设置
            </h1>
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              统一管理主助手模型源、AGY 账号槽位、记忆定时、MCP/GitHub、告警通知、用量账单与系统缓存
            </p>
          </div>
          {systemQuery.isFetching && (
            <span className="mr-12 inline-flex items-center gap-1.5 text-xs text-zinc-400">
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
              id: "agy",
              label: "AGY 1–10 账号位",
              icon: "users",
            },
            {
              id: "automation",
              label: "记忆与定时 (Memories & Schedules)",
              icon: "calendar",
              badge: memories.length + schedules.length,
            },
            {
              id: "mcp",
              label: "MCP 与 GitHub",
              icon: "git-branch",
              badge: connectors.length,
            },
            {
              id: "notifications",
              label: "告警通知 (Notifications & Komari)",
              icon: "bell",
            },
            {
              id: "usage",
              label: "用量统计 (Usage Analytics)",
              icon: "trending-up",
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
          <div className="space-y-4">
            {!isAdmin && (
              <div className="flex items-center gap-2 rounded-xl border border-amber-200 dark:border-amber-800/60 bg-amber-50/80 dark:bg-amber-950/30 px-4 py-2.5 text-xs text-amber-800 dark:text-amber-300">
                <UiIcon name="lock" size={14} className="shrink-0" />
                <span>当前账户为只读权限，仅管理员可新增、编辑、删除或变更默认模型源。</span>
              </div>
            )}
            <div className="grid grid-cols-1 lg:grid-cols-5 gap-5">
              <div className={`${isAdmin ? "lg:col-span-3" : "lg:col-span-5"} space-y-3`}>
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
                      暂未配置模型源{isAdmin ? "，请在右侧添加 OpenAI 或 Anthropic 兼容端点" : ""}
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

                          {isAdmin && (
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
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              {isAdmin && (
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
              )}
            </div>

            {/* Admin-only Provider Accounts Vault */}
            {isAdmin && (
              <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 sm:p-5 shadow-sm space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="space-y-0.5">
                    <div className="flex items-center gap-2">
                      <UiIcon name="lock" size={14} className="text-indigo-500" />
                      <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                        供应商凭据库 (Provider Accounts)
                      </h2>
                      <Tag size="sm" tone="indigo" label="Admin Only" />
                    </div>
                    <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                      按 Provider 与 Slot 管理 AEAD 加密存储的上游凭据，密钥写入后永不回显。
                    </p>
                  </div>

                  <div className="flex items-center gap-2">
                    <select
                      value={paFilterProvider}
                      onChange={(e) => setPaFilterProvider(e.target.value)}
                      aria-label="按供应商筛选"
                      className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-1 text-xs text-zinc-800 dark:text-zinc-200 focus:border-indigo-500 focus:outline-none"
                    >
                      <option value="">全部供应商</option>
                      <option value="anthropic">anthropic</option>
                      <option value="openai">openai</option>
                      <option value="gemini">gemini</option>
                      <option value="agy">agy</option>
                    </select>
                    <button
                      type="button"
                      onClick={() => void providerAccountsQuery.refetch()}
                      disabled={providerAccountsQuery.isFetching}
                      className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800 disabled:opacity-40"
                    >
                      <UiIcon
                        name="refresh"
                        size={12}
                        className={providerAccountsQuery.isFetching ? "animate-spin" : ""}
                      />
                      <span>刷新</span>
                    </button>
                  </div>
                </div>

                <div className="grid grid-cols-1 lg:grid-cols-5 gap-5">
                  {/* Accounts List */}
                  <div className="lg:col-span-3 space-y-2.5">
                    {providerAccountsQuery.isLoading ? (
                      <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-400">
                        <UiIcon name="loader" size={14} className="animate-spin" />
                        <span>正在加载供应商凭据...</span>
                      </div>
                    ) : providerAccountsQuery.isError ? (
                      <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2.5 text-xs text-rose-700 dark:text-rose-300">
                        加载凭据失败：
                        {providerAccountsQuery.error instanceof Error
                          ? providerAccountsQuery.error.message
                          : "未知错误"}
                      </div>
                    ) : providerAccounts.length === 0 ? (
                      <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 p-6 text-center text-xs text-zinc-400">
                        暂无已保存的供应商凭据，可在右侧添加
                      </div>
                    ) : (
                      providerAccounts.map((acc) => {
                        const metaText =
                          acc.metadata && typeof acc.metadata === "object"
                            ? JSON.stringify(acc.metadata)
                            : "";
                        return (
                          <div
                            key={acc.id}
                            className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                          >
                            <div className="min-w-0 space-y-1">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                                  {acc.label || `${acc.provider} #${acc.slot}`}
                                </span>
                                <Tag size="sm" tone="indigo" label={acc.provider} />
                                <Tag size="sm" tone="sky" label={`Slot #${acc.slot}`} />
                                <Tag
                                  size="sm"
                                  tone={
                                    acc.status === "active"
                                      ? "emerald"
                                      : acc.status === "rate_limited"
                                        ? "amber"
                                        : "rose"
                                  }
                                  label={acc.status}
                                />
                              </div>
                              <div className="text-[11px] font-mono text-zinc-400 truncate">
                                ID: {acc.id} · 更新于 {formatRelativeTime(acc.updated_at)}
                              </div>
                              {metaText && metaText !== "{}" && metaText !== "null" && (
                                <div className="text-[10.5px] font-mono text-zinc-500 dark:text-zinc-400 truncate">
                                  meta: {metaText}
                                </div>
                              )}
                            </div>

                            <div className="flex items-center gap-1.5 shrink-0">
                              <button
                                type="button"
                                onClick={() => startEditProviderAccount(acc)}
                                className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/40"
                              >
                                编辑
                              </button>
                              <button
                                type="button"
                                disabled={deleteProviderAccountMutation.isPending}
                                onClick={() => deleteProviderAccountMutation.mutate(acc.id)}
                                className="rounded-lg border border-rose-200 dark:border-rose-900/60 px-2 py-1 text-[11px] font-medium text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40 disabled:opacity-40"
                              >
                                删除
                              </button>
                            </div>
                          </div>
                        );
                      })
                    )}
                  </div>

                  {/* Upsert Form */}
                  <div className="lg:col-span-2 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/50 dark:bg-zinc-950/40 p-3.5 space-y-2.5">
                    <div className="flex items-center justify-between">
                      <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                        {paEditingId ? "更新供应商凭据" : "新增 / 覆盖凭据"}
                      </h3>
                      {paEditingId && (
                        <button
                          type="button"
                          onClick={resetProviderAccountForm}
                          className="text-[11px] text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"
                        >
                          取消编辑
                        </button>
                      )}
                    </div>

                    {paError && (
                      <div className="rounded-lg border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-2.5 py-1.5 text-[11px] text-rose-700 dark:text-rose-300">
                        {paError}
                      </div>
                    )}

                    <div className="grid grid-cols-2 gap-2">
                      <div>
                        <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                          Provider *
                        </label>
                        <input
                          type="text"
                          list="provider-account-suggestions"
                          value={paProvider}
                          onChange={(e) => setPaProvider(e.target.value)}
                          placeholder="anthropic"
                          className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                        />
                        <datalist id="provider-account-suggestions">
                          <option value="anthropic" />
                          <option value="openai" />
                          <option value="gemini" />
                          <option value="agy" />
                        </datalist>
                      </div>
                      <div>
                        <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                          Slot (&gt;= 0)
                        </label>
                        <input
                          type="number"
                          min={0}
                          value={paSlot}
                          onChange={(e) => setPaSlot(e.target.value)}
                          className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                        />
                      </div>
                    </div>

                    <div className="grid grid-cols-2 gap-2">
                      <div>
                        <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                          标签 (Label)
                        </label>
                        <input
                          type="text"
                          value={paLabel}
                          onChange={(e) => setPaLabel(e.target.value)}
                          placeholder="例如：Primary Claude"
                          className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                        />
                      </div>
                      <div>
                        <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                          状态
                        </label>
                        <select
                          value={paStatus}
                          onChange={(e) => setPaStatus(e.target.value)}
                          className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                        >
                          <option value="active">active</option>
                          <option value="rate_limited">rate_limited</option>
                          <option value="disabled">disabled</option>
                        </select>
                      </div>
                    </div>

                    <div>
                      <div className="flex items-center justify-between mb-1">
                        <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                          凭据密钥 / JSON (AEAD 加密)
                        </label>
                        <button
                          type="button"
                          onClick={() => setPaShowCreds((v) => !v)}
                          className="text-[10.5px] text-indigo-500 hover:underline"
                        >
                          {paShowCreds ? "隐藏" : "显示"}
                        </button>
                      </div>
                      <input
                        type={paShowCreds ? "text" : "password"}
                        value={paCredsText}
                        onChange={(e) => setPaCredsText(e.target.value)}
                        placeholder={
                          paEditingId
                            ? "输入新密钥（或 JSON）以替换加密凭据"
                            : 'sk-... 或 {"api_key":"sk-..."}'
                        }
                        className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                      />
                    </div>

                    <div>
                      <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                        Metadata JSON（可选）
                      </label>
                      <input
                        type="text"
                        value={paMetaText}
                        onChange={(e) => setPaMetaText(e.target.value)}
                        placeholder='{"tier":"max"}'
                        className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                      />
                    </div>

                    <button
                      type="button"
                      disabled={upsertProviderAccountMutation.isPending}
                      onClick={() => upsertProviderAccountMutation.mutate()}
                      className="w-full inline-flex items-center justify-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
                    >
                      {upsertProviderAccountMutation.isPending && (
                        <UiIcon name="loader" size={13} className="animate-spin" />
                      )}
                      <span>{paEditingId ? "更新供应商凭据" : "保存供应商凭据"}</span>
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {/* Tab 2: AGY 1-10 Slots */}
        {activeTab === "agy" && (
          <div className="space-y-5">
            <div className="rounded-2xl border border-indigo-200 dark:border-indigo-900/60 bg-indigo-50/60 dark:bg-indigo-950/20 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <UiIcon
                    name="terminal"
                    size={15}
                    className="text-indigo-600 dark:text-indigo-400"
                  />
                  <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                    AGY 原生账号槽位登录指引
                  </h2>
                </div>
                <p className="text-xs text-zinc-600 dark:text-zinc-300">
                  在目标节点终端执行{" "}
                  <code className="rounded bg-zinc-900 px-1.5 py-0.5 font-mono text-[11px] text-zinc-100">
                    agf agy login -N
                  </code>{" "}
                  （N 为 1–10 槽位号）完成独立 HOME 登录，节点心跳将自动同步各槽位在线状态。
                </p>
              </div>
              <button
                type="button"
                onClick={() => {
                  void navigator.clipboard.writeText("agf agy login -N");
                  setAgyHintCopied(true);
                  setTimeout(() => setAgyHintCopied(false), 1800);
                }}
                className="shrink-0 inline-flex items-center gap-1.5 rounded-xl border border-indigo-200 dark:border-indigo-800 bg-white dark:bg-zinc-900 px-3 py-1.5 text-xs font-medium text-indigo-700 dark:text-indigo-300 hover:bg-indigo-50"
              >
                <UiIcon name={agyHintCopied ? "check" : "copy"} size={13} />
                <span>{agyHintCopied ? "已复制命令" : "复制 agf agy login -N"}</span>
              </button>
            </div>

            {/* Per-Node AGY Quota & Rotation Control Matrix */}
            <AGYControlMatrix nodes={nodes} />
          </div>
        )}

        {/* Tab 3: Memories & Schedules */}
        {activeTab === "automation" && (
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

        {/* Tab 4: MCP & GitHub */}
        {activeTab === "mcp" && (
          <div className="space-y-5">
            {/* Outbound Read-Only MCP Endpoint */}
            <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                    Hub 对外只读 MCP 端点 (/api/v1/mcp)
                  </h2>
                  <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                    内置 fleet_list_nodes · fleet_list_sessions · fleet_list_services · fleet_list_incidents 只读工具
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <code className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-1 font-mono text-[11px] text-zinc-800 dark:text-zinc-200">
                    {mcpEndpointUrl}
                  </code>
                  <button
                    type="button"
                    onClick={() => {
                      void navigator.clipboard.writeText(mcpEndpointUrl);
                      setMcpUrlCopied(true);
                      setTimeout(() => setMcpUrlCopied(false), 1600);
                    }}
                    className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
                  >
                    <UiIcon name={mcpUrlCopied ? "check" : "copy"} size={12} />
                    <span>{mcpUrlCopied ? "已复制" : "复制 URL"}</span>
                  </button>
                </div>
              </div>

              <McpConnectPanel
                title="客户端接入指南"
                description="将 Agent Fleet Hub 的只读 MCP Server 挂载至外部 AI IDE 或桌面助手。"
                clients={mcpClients}
                onCopy={(client) => {
                  if (client.snippet) {
                    void navigator.clipboard.writeText(client.snippet);
                  }
                }}
              />
            </div>

            {/* API Keys Management Card */}
            <div className="space-y-3">
              {apiKeyError && (
                <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                  {apiKeyError}
                </div>
              )}

              {createdPlaintextKey && (
                <div className="rounded-2xl border border-emerald-300 dark:border-emerald-800 bg-emerald-50/80 dark:bg-emerald-950/30 p-4 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-bold text-emerald-800 dark:text-emerald-300">
                      API Key 已创建（明文密钥仅显示一次，请立即保存）
                    </span>
                    <button
                      type="button"
                      onClick={() => setCreatedPlaintextKey(null)}
                      className="text-emerald-600 hover:text-emerald-800"
                    >
                      <UiIcon name="x" size={14} />
                    </button>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <code className="flex-1 min-w-0 break-all rounded-lg border border-emerald-200 dark:border-emerald-800 bg-white dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100">
                      {createdPlaintextKey}
                    </code>
                    <button
                      type="button"
                      onClick={() => {
                        void navigator.clipboard.writeText(createdPlaintextKey);
                        setPlaintextCopied(true);
                        setTimeout(() => setPlaintextCopied(false), 1800);
                      }}
                      className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 px-3 py-2 text-xs font-semibold text-white"
                    >
                      <UiIcon name={plaintextCopied ? "check" : "copy"} size={13} />
                      <span>{plaintextCopied ? "已复制" : "复制密钥"}</span>
                    </button>
                  </div>
                </div>
              )}

              <ApiKeyTable
                title="Control Plane API Keys (用于外部 MCP / Bearer 鉴权)"
                keys={apiKeyRows}
                createLabel="创建 API Key"
                onCreate={() => {
                  setApiKeyError(null);
                  setApiKeyModalOpen(true);
                }}
                onRevoke={(row) => revokeAPIKeyMutation.mutate(row.id)}
              />

              {apiKeyModalOpen && (
                <div className="rounded-2xl border border-indigo-200 dark:border-indigo-800/60 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                      新建 API Key
                    </h3>
                    <button
                      type="button"
                      onClick={() => setApiKeyModalOpen(false)}
                      className="text-zinc-400 hover:text-zinc-700"
                    >
                      <UiIcon name="x" size={14} />
                    </button>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                      <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                        名称 *
                      </label>
                      <input
                        type="text"
                        value={newKeyName}
                        onChange={(e) => setNewKeyName(e.target.value)}
                        placeholder="例如：claude-desktop-mcp"
                        className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 text-xs text-zinc-900 dark:text-zinc-100"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                        Scopes（逗号分隔，默认 mcp）
                      </label>
                      <input
                        type="text"
                        value={newKeyScopes}
                        onChange={(e) => setNewKeyScopes(e.target.value)}
                        placeholder="mcp"
                        className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                      />
                    </div>
                  </div>
                  <div className="flex items-center justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => setApiKeyModalOpen(false)}
                      className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-3 py-1.5 text-xs text-zinc-600 dark:text-zinc-300"
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      disabled={createAPIKeyMutation.isPending}
                      onClick={() => createAPIKeyMutation.mutate()}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3.5 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
                    >
                      {createAPIKeyMutation.isPending && (
                        <UiIcon name="loader" size={12} className="animate-spin" />
                      )}
                      <span>生成密钥</span>
                    </button>
                  </div>
                </div>
              )}
            </div>

            {!isAdmin && (
              <div className="flex items-center gap-2 rounded-xl border border-amber-200 dark:border-amber-800/60 bg-amber-50/80 dark:bg-amber-950/30 px-4 py-2.5 text-xs text-amber-800 dark:text-amber-300">
                <UiIcon name="lock" size={14} className="shrink-0" />
                <span>外部 MCP 连接器的增删改及连通性探测仅管理员可操作。</span>
              </div>
            )}

            {/* External MCP Connectors CRUD + Probe */}
            <div className="grid grid-cols-1 lg:grid-cols-5 gap-5">
              <div className={`${isAdmin ? "lg:col-span-3" : "lg:col-span-5"} rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3`}>
                <div className="flex items-center justify-between">
                  <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                    外部 MCP 连接器 ({connectors.length})
                  </h2>
                  {mcpQuery.isFetching && (
                    <UiIcon
                      name="loader"
                      size={13}
                      className="animate-spin text-zinc-400"
                    />
                  )}
                </div>

                {connError && !isAdmin && (
                  <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-[11px] text-rose-700 dark:text-rose-300">
                    {connError}
                  </div>
                )}

                {connNotice && (
                  <div className="rounded-xl border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 px-3 py-2 text-[11px] text-emerald-700 dark:text-emerald-300">
                    {connNotice}
                  </div>
                )}

                {connectors.length === 0 ? (
                  <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-6 text-center text-xs text-zinc-400">
                    暂未配置外部 MCP 连接器，可在右侧新增 HTTP JSON-RPC MCP 端点
                  </div>
                ) : (
                  <div className="space-y-2.5">
                    {connectors.map((c) => {
                      const statusOk = c.last_status === "ok";
                      return (
                        <div
                          key={c.id}
                          className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                        >
                          <div className="min-w-0 space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                                {c.name}
                              </span>
                              <Tag
                                size="sm"
                                tone={c.enabled ? "emerald" : "neutral"}
                                label={c.enabled ? "启用" : "停用"}
                              />
                              {c.last_status && (
                                <Tag
                                  size="sm"
                                  tone={statusOk ? "emerald" : "rose"}
                                  label={
                                    statusOk
                                      ? `OK (${c.last_tools_count} tools)`
                                      : c.last_status
                                  }
                                />
                              )}
                            </div>
                            <div className="font-mono text-[11px] text-zinc-500 dark:text-zinc-400 truncate">
                              {c.url}
                            </div>
                            {c.last_checked_at && (
                              <div className="text-[10.5px] text-zinc-400">
                                上次探测: {formatRelativeTime(c.last_checked_at)}
                              </div>
                            )}
                          </div>

                          {isAdmin && (
                            <div className="flex items-center gap-1.5 shrink-0">
                              <button
                                type="button"
                                disabled={probeConnectorMutation.isPending}
                                onClick={() => probeConnectorMutation.mutate(c.id)}
                                className="rounded-lg bg-indigo-600 hover:bg-indigo-500 px-2.5 py-1 text-[11px] font-semibold text-white disabled:opacity-50"
                              >
                                探测
                              </button>
                              <button
                                type="button"
                                onClick={() => startEditConnector(c)}
                                className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/40"
                              >
                                编辑
                              </button>
                              <button
                                type="button"
                                disabled={deleteConnectorMutation.isPending}
                                onClick={() => deleteConnectorMutation.mutate(c.id)}
                                className="rounded-lg border border-rose-200 dark:border-rose-900/60 px-2 py-1 text-[11px] font-medium text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40"
                              >
                                删除
                              </button>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              {isAdmin && (
                <div className="lg:col-span-2 rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
                <div className="flex items-center justify-between">
                  <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                    {editingConnectorId ? "编辑 MCP 连接器" : "新增外部 MCP 连接器"}
                  </h2>
                  {editingConnectorId && (
                    <button
                      type="button"
                      onClick={resetConnectorForm}
                      className="text-[11px] text-zinc-400 hover:text-zinc-700"
                    >
                      取消编辑
                    </button>
                  )}
                </div>

                {connError && (
                  <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-[11px] text-rose-700 dark:text-rose-300">
                    {connError}
                  </div>
                )}

                <div className="space-y-2.5">
                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                      名称 *
                    </label>
                    <input
                      type="text"
                      value={connName}
                      onChange={(e) => setConnName(e.target.value)}
                      placeholder="例如：github-mcp"
                      className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 text-xs text-zinc-900 dark:text-zinc-100"
                    />
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                      Endpoint URL *
                    </label>
                    <input
                      type="text"
                      value={connUrl}
                      onChange={(e) => setConnUrl(e.target.value)}
                      placeholder="https://mcp.example.com/mcp"
                      className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                    />
                  </div>

                  <div>
                    <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                      自定义请求头（每行 Key: Value，AEAD 加密）
                    </label>
                    <textarea
                      rows={3}
                      value={connHeadersText}
                      onChange={(e) => setConnHeadersText(e.target.value)}
                      placeholder="Authorization: Bearer xxx"
                      className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 resize-y"
                    />
                  </div>

                  <label className="inline-flex items-center gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={connEnabled}
                      onChange={(e) => setConnEnabled(e.target.checked)}
                      className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                    />
                    <span>启用连接器</span>
                  </label>

                  <button
                    type="button"
                    disabled={upsertConnectorMutation.isPending}
                    onClick={() => upsertConnectorMutation.mutate()}
                    className="w-full rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
                  >
                    {editingConnectorId ? "保存连接器" : "添加连接器"}
                  </button>
                </div>
              </div>
              )}
            </div>

            {/* Node gh CLI Auth Status Table */}
            <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
              <div>
                <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                  节点 GitHub CLI (`gh`) 认证状态总览
                </h2>
                <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                  由各节点 `agf daemon` 周期探测上报（自动脱敏所有 Token）
                </p>
              </div>
              <DataTable
                columns={GH_TABLE_COLUMNS}
                rows={ghRows}
                emptyText="暂无节点遥测记录"
              />
            </div>
          </div>
        )}

        {/* Tab 5: Notifications & Komari */}
        {activeTab === "notifications" &&
          (!isAdmin ? (
            <div className="rounded-2xl border border-amber-200 dark:border-amber-800/60 bg-amber-50/80 dark:bg-amber-950/30 p-6 flex items-center gap-3 text-xs text-amber-800 dark:text-amber-300">
              <UiIcon name="lock" size={18} className="shrink-0" />
              <div>
                <div className="font-bold">仅管理员可访问告警通知与 Komari 设置</div>
                <p className="mt-1 text-[11px] opacity-85">
                  当前登录角色为 {user.role}，涉及加密存储的 Telegram Bot Token、Webhook 与 Komari API Token 仅限 admin 角色查看和修改。
                </p>
              </div>
            </div>
          ) : (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
            {/* Telegram & Webhook Notification Settings */}
            <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-4">
              <div>
                <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                  告警通知渠道 (Telegram & Webhook)
                </h2>
                <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                  凭据采用 Hub AEAD 密钥加密落盘，支持故障触发、恢复与节点离线推送
                </p>
              </div>

              {notifError && (
                <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                  {notifError}
                </div>
              )}
              {notifNotice && (
                <div className="rounded-xl border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
                  {notifNotice}
                </div>
              )}

              <div className="space-y-3">
                <div>
                  <div className="flex items-center justify-between mb-1">
                    <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                      Telegram Bot Token
                    </label>
                    <div className="flex items-center gap-2.5">
                      <button
                        type="button"
                        onClick={() => setShowTgToken((v) => !v)}
                        className="text-[10.5px] text-indigo-500 hover:underline"
                      >
                        {showTgToken ? "隐藏" : "显示"}
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setClearTgToken(true);
                          setNotifForm((p) => ({ ...p, telegram_bot_token: "" }));
                        }}
                        className="text-[10.5px] text-rose-500 hover:underline"
                      >
                        清除密钥
                      </button>
                    </div>
                  </div>
                  <input
                    type={showTgToken ? "text" : "password"}
                    value={notifForm.telegram_bot_token}
                    onChange={(e) => {
                      const val = e.target.value;
                      if (val.trim()) setClearTgToken(false);
                      setNotifForm((p) => ({
                        ...p,
                        telegram_bot_token: val,
                      }));
                    }}
                    placeholder={
                      clearTgToken ? "已标记清除（点击保存后生效）" : "123456:ABC-DEF..."
                    }
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                  />
                </div>

                <div>
                  <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                    Telegram Chat ID
                  </label>
                  <input
                    type="text"
                    value={notifForm.telegram_chat_id}
                    onChange={(e) =>
                      setNotifForm((p) => ({
                        ...p,
                        telegram_chat_id: e.target.value,
                      }))
                    }
                    placeholder="-1001234567890"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                  />
                </div>

                <div>
                  <div className="flex items-center justify-between mb-1">
                    <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                      Webhook URL (可选，接收 AlertEvent JSON POST)
                    </label>
                    <button
                      type="button"
                      onClick={() => {
                        setClearWebhookSecret(true);
                        setNotifForm((p) => ({ ...p, webhook_url: "" }));
                      }}
                      className="text-[10.5px] text-rose-500 hover:underline"
                    >
                      清除密钥
                    </button>
                  </div>
                  <input
                    type="text"
                    value={notifForm.webhook_url}
                    onChange={(e) => {
                      const val = e.target.value;
                      if (val.trim()) setClearWebhookSecret(false);
                      setNotifForm((p) => ({ ...p, webhook_url: val }));
                    }}
                    placeholder={
                      clearWebhookSecret
                        ? "已标记清除（点击保存后生效）"
                        : "https://hooks.example.com/alerts"
                    }
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                  />
                </div>

                <div className="space-y-2 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 p-3">
                  <label className="flex items-center gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={notifForm.notify_on_incident}
                      onChange={(e) =>
                        setNotifForm((p) => ({
                          ...p,
                          notify_on_incident: e.target.checked,
                        }))
                      }
                      className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                    />
                    <span>服务连续故障触发 Incident 时通知 (notify_on_incident)</span>
                  </label>
                  <label className="flex items-center gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={notifForm.notify_on_resolve}
                      onChange={(e) =>
                        setNotifForm((p) => ({
                          ...p,
                          notify_on_resolve: e.target.checked,
                        }))
                      }
                      className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                    />
                    <span>服务恢复且 Incident 自动关闭时通知 (notify_on_resolve)</span>
                  </label>
                  <label className="flex items-center gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={notifForm.notify_on_node_offline}
                      onChange={(e) =>
                        setNotifForm((p) => ({
                          ...p,
                          notify_on_node_offline: e.target.checked,
                        }))
                      }
                      className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                    />
                    <span>计算节点离线时通知 (notify_on_node_offline)</span>
                  </label>
                  <label className="flex items-start gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={Boolean(notifForm.notify_on_approval)}
                      onChange={(e) =>
                        setNotifForm((p) => ({
                          ...p,
                          notify_on_approval: e.target.checked,
                        }))
                      }
                      className="mt-0.5 h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                    />
                    <span>
                      工具审批提醒 (notify_on_approval) — 节点触发高危操作/confirm 审批时推送 Telegram / Webhook（附工作台链接）
                    </span>
                  </label>
                  <label className="flex items-start gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={Boolean(notifForm.notify_on_workflow)}
                      onChange={(e) =>
                        setNotifForm((p) => ({
                          ...p,
                          notify_on_workflow: e.target.checked,
                        }))
                      }
                      className="mt-0.5 h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                    />
                    <span>
                      工作流终态通知 (notify_on_workflow) — DAG 工作流执行成功、失败或取消时推送通知
                    </span>
                  </label>
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    disabled={saveNotifMutation.isPending}
                    onClick={() => saveNotifMutation.mutate()}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
                  >
                    {saveNotifMutation.isPending && (
                      <UiIcon name="loader" size={13} className="animate-spin" />
                    )}
                    <span>保存通知配置</span>
                  </button>
                  <button
                    type="button"
                    disabled={testNotifMutation.isPending}
                    onClick={() => testNotifMutation.mutate()}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3.5 py-2 text-xs font-medium text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800 disabled:opacity-50"
                  >
                    <UiIcon name="send" size={13} />
                    <span>发送测试通知</span>
                  </button>
                </div>
              </div>
            </div>

            {/* Komari External Monitor Settings */}
            <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-4">
              <div>
                <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                  Komari 外部探针集成 (Read-Only)
                </h2>
                <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                  连接 Komari `/api/public` 或 `/api/nodes` 接口，辅助服务 4 维健康中的 `external_availability` 判定
                </p>
              </div>

              {komariError && (
                <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                  {komariError}
                </div>
              )}
              {komariNotice && (
                <div className="rounded-xl border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
                  {komariNotice}
                </div>
              )}

              <div className="space-y-3">
                <label className="flex items-center gap-2 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-3 py-2.5 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={komariForm.enabled}
                    onChange={(e) =>
                      setKomariForm((p) => ({ ...p, enabled: e.target.checked }))
                    }
                    className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                  />
                  <span>启用 Komari 探针状态同步</span>
                </label>

                <div>
                  <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                    Komari Base URL
                  </label>
                  <input
                    type="text"
                    value={komariForm.base_url}
                    onChange={(e) =>
                      setKomariForm((p) => ({ ...p, base_url: e.target.value }))
                    }
                    placeholder="https://komari.example.com"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                  />
                </div>

                <div>
                  <div className="flex items-center justify-between mb-1">
                    <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                      API Token (可选，Bearer 鉴权)
                    </label>
                    <button
                      type="button"
                      onClick={() => setShowKomariToken((v) => !v)}
                      className="text-[10.5px] text-indigo-500 hover:underline"
                    >
                      {showKomariToken ? "隐藏" : "显示"}
                    </button>
                  </div>
                  <input
                    type={showKomariToken ? "text" : "password"}
                    value={komariForm.api_token}
                    onChange={(e) =>
                      setKomariForm((p) => ({ ...p, api_token: e.target.value }))
                    }
                    placeholder="留空则请求 /api/public"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                  />
                </div>

                <button
                  type="button"
                  disabled={saveKomariMutation.isPending}
                  onClick={() => saveKomariMutation.mutate()}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
                >
                  {saveKomariMutation.isPending && (
                    <UiIcon name="loader" size={13} className="animate-spin" />
                  )}
                  <span>保存 Komari 配置</span>
                </button>
              </div>
            </div>
          </div>
          ))}

        {/* Tab 6: Usage Analytics */}
        {activeTab === "usage" && (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                  Token 与费用统计报表
                </h2>
                <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                  聚合统计 Hub 主助手、工作流及节点 Turn 的模型消耗
                </p>
              </div>

              <div className="flex items-center gap-1.5">
                {[7, 30, 90].map((d) => (
                  <button
                    key={d}
                    type="button"
                    onClick={() => setUsageDays(d)}
                    className={`rounded-lg px-2.5 py-1 text-xs font-medium ${
                      usageDays === d
                        ? "bg-indigo-600 text-white"
                        : "border border-zinc-200 dark:border-zinc-700 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
                    }`}
                  >
                    近 {d} 天
                  </button>
                ))}
              </div>
            </div>

            {/* StatCards */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
              <StatCard
                label={`总请求数 (${usageDays}d)`}
                value={
                  usageReport
                    ? (usageReport.total_requests ?? 0).toLocaleString("en-US")
                    : "-"
                }
                icon="zap"
                trend={dailyReqTrend.length > 1 ? dailyReqTrend : undefined}
              />
              <StatCard
                label={`输入 Tokens (${usageDays}d)`}
                value={
                  usageReport
                    ? (usageReport.total_tokens_in ?? 0).toLocaleString("en-US")
                    : "-"
                }
                icon="arrow-up"
              />
              <StatCard
                label={`输出 Tokens (${usageDays}d)`}
                value={
                  usageReport
                    ? (usageReport.total_tokens_out ?? 0).toLocaleString("en-US")
                    : "-"
                }
                icon="arrow-down"
              />
              <StatCard
                label={`总估算费用 (${usageDays}d)`}
                value={
                  usageReport ? formatUsd(usageReport.total_cost_usd ?? 0) : "-"
                }
                icon="credit-card"
                trend={dailyCostTrend.length > 1 ? dailyCostTrend : undefined}
              />
            </div>

            {/* Multi-Engine Local Quotas & Usage */}
            <NodeEngineQuotaBoard nodeQuotas={nodeEngineQuotas} />

            {/* TokenCostBreakdown */}
            <TokenCostBreakdown
              title={`费用与模型 Token 分布（近 ${usageDays} 天）`}
              segments={costSegments}
              usageRows={tokenUsageRows}
              spendUsed={usageReport?.total_cost_usd ?? 0}
            />

            {/* Dimensional DataTable */}
            <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                  明细统计表
                </h3>
                <div className="flex flex-wrap items-center gap-1.5">
                  {(
                    [
                      ["by_model", "按模型"],
                      ["by_provider", "按服务商"],
                      ["by_node", "按节点"],
                      ["by_date", "按日期"],
                    ] as const
                  ).map(([dim, label]) => (
                    <button
                      key={dim}
                      type="button"
                      onClick={() => setUsageDim(dim)}
                      className={`rounded-lg px-2.5 py-1 text-[11px] font-medium ${
                        usageDim === dim
                          ? "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-300"
                          : "text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                      }`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              <DataTable
                columns={USAGE_COLUMNS}
                rows={usageTableRows}
                emptyText="当前时间窗口内暂无用量记录"
              />
            </div>
          </div>
        )}

        {/* Tab 7: System & Cache (preserved) */}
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
