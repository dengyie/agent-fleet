import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type {
  ModelProfile,
  ModelProvider,
  ProviderAccountRecord,
} from "../../api/types";
import { formatRelativeTime } from "../../utils/format";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface ModelsSettingsTabProps {
  isAdmin: boolean;
  onCountChange?: (count: number) => void;
}

function maskKeyPreview(key: string): string {
  if (!key) return "未配置";
  if (key.startsWith("***")) return key;
  if (key.length <= 4) return "***";
  return `***${key.slice(-4)}`;
}

export const ModelsSettingsTab: React.FC<ModelsSettingsTabProps> = ({
  isAdmin,
  onCountChange,
}) => {
  const queryClient = useQueryClient();

  const modelsQuery = useQuery({
    queryKey: ["settings-models"],
    queryFn: api.getModels,
  });

  const models = useMemo(
    () => modelsQuery.data?.models ?? [],
    [modelsQuery.data?.models]
  );

  useEffect(() => {
    onCountChange?.(models.length);
  }, [models.length, onCountChange]);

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

  // --- Admin Provider Accounts state ---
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
      let credentials: Record<string, unknown> | undefined;
      if (rawCreds) {
        if (rawCreds.startsWith("{")) {
          let parsed: unknown;
          try {
            parsed = JSON.parse(rawCreds);
          } catch {
            throw new Error("凭证 JSON 格式不合法");
          }
          if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
            throw new Error('凭证 JSON 必须是对象，例如 {"api_key":"sk-..."}');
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
          throw new Error('Metadata 必须是 JSON 对象，例如 {"tier":"max"}');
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

  return (
    <div className="space-y-4">
      {!isAdmin && (
        <div className="flex items-center gap-2 rounded-xl border border-amber-200 dark:border-amber-800/60 bg-amber-50/80 dark:bg-amber-950/30 px-4 py-2.5 text-xs text-amber-800 dark:text-amber-300">
          <UiIcon name="lock" size={14} className="shrink-0" />
          <span>当前账户为只读权限，仅管理员可新增、编辑、删除或变更默认模型源。</span>
        </div>
      )}

      {modelsQuery.isError && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300"
        >
          <span>
            加载模型配置失败：
            {modelsQuery.error instanceof Error ? modelsQuery.error.message : "未知错误"}
          </span>
          <button
            type="button"
            onClick={() => void modelsQuery.refetch()}
            className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-1 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
          >
            重试
          </button>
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
                          tone={m.provider === "anthropic" ? "amber" : "indigo"}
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
                        <span className="font-mono">{maskKeyPreview(m.api_key)}</span>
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
                    placeholder={editingModelId ? "保持掩码或输入新密钥" : "sk-..."}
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
                    <span className="text-zinc-700 dark:text-zinc-300">设为默认</span>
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
            <div className="lg:col-span-3 space-y-2.5">
              {providerAccountsQuery.isLoading ? (
                <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-400">
                  <UiIcon name="loader" size={14} className="animate-spin" />
                  <span>正在加载供应商凭据...</span>
                </div>
              ) : providerAccountsQuery.isError ? (
                <div
                  role="alert"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2.5 text-xs text-rose-700 dark:text-rose-300"
                >
                  <span>
                    加载凭据失败：
                    {providerAccountsQuery.error instanceof Error
                      ? providerAccountsQuery.error.message
                      : "未知错误"}
                  </span>
                  <button
                    type="button"
                    onClick={() => void providerAccountsQuery.refetch()}
                    className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-1 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
                  >
                    重试
                  </button>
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
                      ? "留空则保留现有加密密钥"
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
  );
};

export default ModelsSettingsTab;
