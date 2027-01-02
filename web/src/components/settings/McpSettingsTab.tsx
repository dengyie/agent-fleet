import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { APIKeyInfo, MCPConnector, NodeRecord } from "../../api/types";
import { copyToClipboard } from "../../utils/clipboard";
import { formatRelativeTime } from "../../utils/format";
import ApiKeyTable, { type ApiKeyRow } from "../ui/ApiKeyTable";
import { DataTable, type DataTableColumn } from "../ui/DataTable";
import McpConnectPanel, { type McpClientTab } from "../ui/McpConnectPanel";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface McpSettingsTabProps {
  nodes: NodeRecord[];
  isAdmin: boolean;
  onCountChange?: (count: number) => void;
}

const GH_TABLE_COLUMNS: DataTableColumn[] = [
  { key: "node", label: "节点名称", align: "left" },
  { key: "status", label: "节点状态", align: "left" },
  { key: "installed", label: "gh CLI", align: "left" },
  { key: "auth", label: "登录账号", align: "left" },
  { key: "host", label: "GitHub Host", align: "left" },
  { key: "checked", label: "检测时间", align: "right" },
];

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

export const McpSettingsTab: React.FC<McpSettingsTabProps> = ({
  nodes,
  isAdmin,
  onCountChange,
}) => {
  const queryClient = useQueryClient();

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

  useEffect(() => {
    onCountChange?.(connectors.length);
  }, [connectors.length, onCountChange]);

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
    const hdrLines = Object.entries(c.headers ?? {}).map(([k, v]) => `${k}: ${v}`);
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

  return (
    <div className="space-y-5">
      {/* Outbound Read-Only MCP Endpoint */}
      <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
              Hub 对外只读 MCP 端点 (/api/v1/mcp)
            </h2>
            <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
              内置 fleet_list_nodes · fleet_list_sessions 只读工具（返回脱敏安全投影）
            </p>
          </div>
          <div className="flex items-center gap-2">
            <code className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-1 font-mono text-[11px] text-zinc-800 dark:text-zinc-200">
              {mcpEndpointUrl}
            </code>
            <button
              type="button"
              onClick={() => {
                void copyToClipboard(mcpEndpointUrl).then((ok) => {
                  if (!ok) return;
                  setMcpUrlCopied(true);
                  setTimeout(() => setMcpUrlCopied(false), 1600);
                });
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
              void copyToClipboard(client.snippet);
            }
          }}
        />
      </div>

      {/* API Keys Management Card */}
      <div className="space-y-3">
        {apiKeysQuery.isError && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300"
          >
            <span>
              加载 API Keys 失败：
              {apiKeysQuery.error instanceof Error
                ? apiKeysQuery.error.message
                : "未知错误"}
            </span>
            <button
              type="button"
              onClick={() => void apiKeysQuery.refetch()}
              className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-0.5 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
            >
              重试
            </button>
          </div>
        )}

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
                  void copyToClipboard(createdPlaintextKey).then((ok) => {
                    if (!ok) {
                      setApiKeyError("复制密钥失败，请手动选中复制");
                      return;
                    }
                    setApiKeyError(null);
                    setPlaintextCopied(true);
                    setTimeout(() => setPlaintextCopied(false), 1800);
                  });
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
        <div
          className={`${isAdmin ? "lg:col-span-3" : "lg:col-span-5"} rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3`}
        >
          <div className="flex items-center justify-between">
            <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
              外部 MCP 连接器 ({connectors.length})
            </h2>
            {mcpQuery.isFetching && (
              <UiIcon name="loader" size={13} className="animate-spin text-zinc-400" />
            )}
          </div>

          {mcpQuery.isError && (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300"
            >
              <span>
                加载 MCP 连接器失败：
                {mcpQuery.error instanceof Error ? mcpQuery.error.message : "未知错误"}
              </span>
              <button
                type="button"
                onClick={() => void mcpQuery.refetch()}
                className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-0.5 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
              >
                重试
              </button>
            </div>
          )}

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
  );
};

export default McpSettingsTab;
