import React, { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "../api/client";
import type { UserInfo } from "../api/types";
import { ThemeToggle } from "../components/ui/ThemeToggle";
import { UiIcon } from "../components/ui/UiIcon";

interface AuthCardProps {
  needsSetup: boolean;
  subtitle?: string;
  onSuccess?: () => void;
}

const AuthFormCard: React.FC<AuthCardProps> = ({ needsSetup, subtitle, onSuccess }) => {
  const queryClient = useQueryClient();
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const authMutation = useMutation({
    mutationFn: async () => {
      if (needsSetup) {
        if (password !== confirmPassword) {
          throw new Error("两次输入的密码不一致");
        }
        return api.authSetup({
          username: username.trim(),
          display_name: displayName.trim() || username.trim(),
          password,
        });
      }
      return api.authLogin({
        username: username.trim(),
        password,
      });
    },
    onSuccess: async () => {
      setErrorMsg(null);
      await queryClient.invalidateQueries({ queryKey: ["auth-me"] });
      onSuccess?.();
    },
    onError: (err) => {
      setErrorMsg(err instanceof Error ? err.message : "操作失败，请重试");
    },
  });

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg(null);
    if (!username.trim() || !password) {
      setErrorMsg("请输入用户名和密码");
      return;
    }
    authMutation.mutate();
  };

  return (
    <div className="w-full max-w-md rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-7 shadow-xl shadow-zinc-200/40 dark:shadow-black/40">
      <div className="flex items-center gap-3 mb-6">
        <img src="/logo.png" alt="Agent Fleet" className="h-10 w-10 rounded-xl object-contain" />
        <div>
          <h1 className="text-lg font-bold text-zinc-900 dark:text-zinc-100">
            {needsSetup ? "初始化管理员账号" : "登录 Agent Fleet"}
          </h1>
          <p className="text-xs text-zinc-500 dark:text-zinc-400">
            {subtitle ||
              (needsSetup
                ? "首次启动，请创建控制面管理员账户"
                : "多节点 Agent 控制平面")}
          </p>
        </div>
      </div>

      {errorMsg && (
        <div className="mb-4 flex items-start gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300">
          <UiIcon name="alert-triangle" size={15} className="shrink-0 mt-0.5" />
          <span>{errorMsg}</span>
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
            用户名
          </label>
          <input
            type="text"
            autoComplete="username"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder="例如 admin"
            className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-900 dark:text-zinc-100 placeholder:text-zinc-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/20"
          />
        </div>

        {needsSetup && (
          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
              显示名称
            </label>
            <input
              type="text"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              placeholder="例如 管理员"
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-900 dark:text-zinc-100 placeholder:text-zinc-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/20"
            />
          </div>
        )}

        <div>
          <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
            密码
          </label>
          <input
            type="password"
            autoComplete={needsSetup ? "new-password" : "current-password"}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="输入密码"
            className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-900 dark:text-zinc-100 placeholder:text-zinc-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/20"
          />
        </div>

        {needsSetup && (
          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
              确认密码
            </label>
            <input
              type="password"
              autoComplete="new-password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              placeholder="再次输入密码"
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-900 dark:text-zinc-100 placeholder:text-zinc-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/20"
            />
          </div>
        )}

        <button
          type="submit"
          disabled={authMutation.isPending}
          className="w-full flex items-center justify-center gap-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2.5 text-sm font-semibold text-white transition-colors disabled:opacity-60"
        >
          {authMutation.isPending && (
            <UiIcon name="loader" size={16} className="animate-spin" />
          )}
          <span>{needsSetup ? "创建管理员并进入" : "登录"}</span>
        </button>
      </form>
    </div>
  );
};

export interface LoginPageProps {
  needsSetup?: boolean;
}

export const LoginPage: React.FC<LoginPageProps> = ({ needsSetup = false }) => {
  const navigate = useNavigate();

  return (
    <div className="relative flex min-h-screen flex-col items-center justify-center bg-zinc-50 dark:bg-zinc-950 px-4 py-12">
      <div className="absolute top-4 right-4">
        <ThemeToggle storageKey="agent-fleet-theme" />
      </div>
      <AuthFormCard
        needsSetup={needsSetup}
        onSuccess={() => navigate("/workspace", { replace: true })}
      />
    </div>
  );
};

export const CliAuthorizePage: React.FC = () => {
  const [searchParams] = useSearchParams();
  const grant = searchParams.get("grant")?.trim() || "";
  const navigate = useNavigate();

  const [approvedAccount, setApprovedAccount] = useState<UserInfo | null>(null);
  const [approvingId, setApprovingId] = useState<string | null>(null);
  const [approveError, setApproveError] = useState<string | null>(null);

  const authQuery = useQuery({
    queryKey: ["auth-me"],
    queryFn: api.authMe,
    retry: false,
  });

  const optionsQuery = useQuery({
    queryKey: ["cli-options", grant],
    queryFn: () => api.authCliOptions(grant),
    enabled: Boolean(grant) && Boolean(authQuery.data?.authenticated),
    retry: false,
  });

  const approveMutation = useMutation({
    mutationFn: (account: UserInfo) => api.authCliApprove(grant, account.id),
    onMutate: (account) => {
      setApprovingId(account.id);
      setApproveError(null);
    },
    onSuccess: (res, account) => {
      if (res.state === "authorized" || res.ok) {
        setApprovedAccount(account);
      }
    },
    onError: (err) => {
      setApproveError(err instanceof Error ? err.message : "CLI 授权失败");
    },
    onSettled: () => {
      setApprovingId(null);
    },
  });

  const needsSetup = authQuery.data?.needs_setup ?? false;
  const authenticated = authQuery.data?.authenticated ?? false;

  return (
    <div className="relative flex min-h-screen flex-col items-center justify-center bg-zinc-50 dark:bg-zinc-950 px-4 py-12">
      <div className="absolute top-4 right-4">
        <ThemeToggle storageKey="agent-fleet-theme" />
      </div>

      {!grant ? (
        <div className="w-full max-w-md rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-7 text-center shadow-xl">
          <div className="mx-auto mb-3 inline-flex rounded-2xl bg-rose-50 dark:bg-rose-950/40 p-3 text-rose-500">
            <UiIcon name="alert-triangle" size={24} />
          </div>
          <h1 className="text-base font-bold text-zinc-900 dark:text-zinc-100">
            缺少授权参数
          </h1>
          <p className="mt-1.5 text-xs text-zinc-500 dark:text-zinc-400">
            请从终端执行 <code className="font-mono">agf login</code> 并通过生成的链接访问此页面。
          </p>
        </div>
      ) : authQuery.isLoading ? (
        <div className="flex items-center gap-2 text-sm text-zinc-500">
          <UiIcon name="loader" size={18} className="animate-spin" />
          <span>正在校验登录状态...</span>
        </div>
      ) : !authenticated ? (
        <AuthFormCard
          needsSetup={needsSetup}
          subtitle="登录后选择要授权给 CLI (agf login) 的账户"
        />
      ) : approvedAccount ? (
        <div className="w-full max-w-md rounded-2xl border border-emerald-200 dark:border-emerald-800/60 bg-white dark:bg-zinc-900 p-7 text-center shadow-xl">
          <div className="mx-auto mb-4 inline-flex rounded-2xl bg-emerald-50 dark:bg-emerald-950/50 p-3.5 text-emerald-600 dark:text-emerald-400">
            <UiIcon name="check-circle" size={28} />
          </div>
          <h1 className="text-lg font-bold text-zinc-900 dark:text-zinc-100">
            CLI 授权成功
          </h1>
          <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
            已将 <span className="font-semibold text-zinc-800 dark:text-zinc-200">{approvedAccount.display_name || approvedAccount.username}</span> 授权给 <code className="font-mono">agf login</code>，您现在可以返回终端继续操作。
          </p>
          <button
            type="button"
            onClick={() => navigate("/workspace", { replace: true })}
            className="mt-6 inline-flex items-center gap-1.5 rounded-xl bg-zinc-900 dark:bg-zinc-100 px-4 py-2 text-xs font-semibold text-white dark:text-zinc-900 hover:opacity-90 transition-opacity"
          >
            <span>进入控制台</span>
            <UiIcon name="arrow-right" size={14} />
          </button>
        </div>
      ) : (
        <div className="w-full max-w-md rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-7 shadow-xl">
          <div className="flex items-center gap-3 mb-5">
            <img src="/logo.png" alt="Agent Fleet" className="h-10 w-10 rounded-xl object-contain" />
            <div>
              <h1 className="text-base font-bold text-zinc-900 dark:text-zinc-100">
                授权 CLI 登录 (agf login)
              </h1>
              <p className="text-xs text-zinc-500 dark:text-zinc-400">
                点击下方账户卡片确认授予 CLI 访问权限
              </p>
            </div>
          </div>

          <div className="mb-4 rounded-xl bg-zinc-50 dark:bg-zinc-950/60 border border-zinc-200/80 dark:border-zinc-800 px-3 py-2 text-[11px] font-mono text-zinc-500 dark:text-zinc-400 truncate">
            Grant: {grant}
          </div>

          {approveError && (
            <div className="mb-4 flex items-start gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
              <UiIcon name="alert-triangle" size={14} className="shrink-0 mt-0.5" />
              <span>{approveError}</span>
            </div>
          )}

          {optionsQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-500">
              <UiIcon name="loader" size={16} className="animate-spin" />
              <span>加载可授权账号...</span>
            </div>
          ) : optionsQuery.isError ? (
            <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 p-4 text-xs text-rose-700 dark:text-rose-300">
              {optionsQuery.error instanceof ApiError
                ? optionsQuery.error.message
                : "授权请求无效或已过期"}
            </div>
          ) : (
            <div className="space-y-2.5">
              {(optionsQuery.data?.accounts ?? []).map((account) => {
                const isBusy = approvingId === account.id;
                return (
                  <button
                    key={account.id}
                    type="button"
                    disabled={approveMutation.isPending}
                    onClick={() => approveMutation.mutate(account)}
                    className="w-full flex items-center gap-3 rounded-xl border border-zinc-200 dark:border-zinc-700/80 bg-zinc-50/70 dark:bg-zinc-800/40 hover:border-indigo-400 dark:hover:border-indigo-500 hover:bg-indigo-50/40 dark:hover:bg-indigo-950/30 px-4 py-3 text-left transition-all disabled:opacity-60"
                  >
                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-indigo-100 dark:bg-indigo-950/60 text-indigo-600 dark:text-indigo-400">
                      <UiIcon name="user" size={16} />
                    </div>
                    <div className="flex-1 min-w-0">
                      <div className="text-sm font-semibold text-zinc-900 dark:text-zinc-100 truncate">
                        {account.display_name || account.username}
                      </div>
                      <div className="text-xs text-zinc-500 dark:text-zinc-400 truncate">
                        @{account.username} · {account.role}
                      </div>
                    </div>
                    <div className="shrink-0 text-xs font-medium text-indigo-600 dark:text-indigo-400 flex items-center gap-1">
                      {isBusy ? (
                        <UiIcon name="loader" size={14} className="animate-spin" />
                      ) : (
                        <>
                          <span>授权</span>
                          <UiIcon name="chevron-right" size={14} />
                        </>
                      )}
                    </div>
                  </button>
                );
              })}

              {(optionsQuery.data?.accounts ?? []).length === 0 && (
                <div className="py-6 text-center text-xs text-zinc-400">
                  没有可用的授权账户
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export default LoginPage;
