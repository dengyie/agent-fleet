import React, { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { FSRoot } from "../../api/types";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface RemoteDirBrowserProps {
  nodeId: string;
  initialPath?: string;
  onSelect: (path: string, rootName?: string) => void;
  onClose?: () => void;
}

interface PathCrumb {
  label: string;
  path: string;
}

function normalizePathForCompare(raw: string): string {
  return raw.replace(/\\/g, "/").replace(/\/+$/, "");
}

function findMatchingRoot(currentPath: string, roots: FSRoot[]): FSRoot | undefined {
  const normCurrent = normalizePathForCompare(currentPath).toLowerCase();
  if (!normCurrent) return undefined;

  let best: FSRoot | undefined;
  let bestLen = -1;
  for (const r of roots) {
    const normRoot = normalizePathForCompare(r.path).toLowerCase();
    if (!normRoot) continue;
    const isExact = normCurrent === normRoot;
    const isPrefix = normCurrent.startsWith(`${normRoot}/`);
    if ((isExact || isPrefix) && normRoot.length > bestLen) {
      best = r;
      bestLen = normRoot.length;
    }
  }
  return best;
}

function buildBreadcrumbs(rawPath: string): PathCrumb[] {
  const trimmed = rawPath.trim();
  if (!trimmed) return [];

  const isWin = trimmed.includes("\\") || /^[A-Za-z]:/.test(trimmed);
  const sep = isWin ? "\\" : "/";

  if (isWin) {
    const parts = trimmed.split(/[/\\]+/).filter(Boolean);
    if (parts.length === 0) return [];
    const crumbs: PathCrumb[] = [];
    let acc = parts[0].endsWith(":") ? `${parts[0]}\\` : parts[0];
    crumbs.push({ label: parts[0], path: acc });
    for (let i = 1; i < parts.length; i++) {
      acc = acc.endsWith(sep) ? `${acc}${parts[i]}` : `${acc}${sep}${parts[i]}`;
      crumbs.push({ label: parts[i], path: acc });
    }
    return crumbs;
  }

  const parts = trimmed.split("/").filter(Boolean);
  const crumbs: PathCrumb[] = [{ label: "/", path: "/" }];
  let acc = "";
  for (const part of parts) {
    acc += `/${part}`;
    crumbs.push({ label: part, path: acc });
  }
  return crumbs;
}

export const RemoteDirBrowser: React.FC<RemoteDirBrowserProps> = ({
  nodeId,
  initialPath = "",
  onSelect,
  onClose,
}) => {
  const [browsePath, setBrowsePath] = useState(initialPath);

  useEffect(() => {
    setBrowsePath(initialPath);
  }, [nodeId, initialPath]);

  const fsQuery = useQuery({
    queryKey: ["node-fs", nodeId, browsePath],
    queryFn: () =>
      api.listNodeFS(nodeId, {
        path: browsePath || undefined,
        include_files: false,
        limit: 200,
      }),
    enabled: Boolean(nodeId),
    retry: false,
  });

  const data = fsQuery.data;
  const roots = useMemo(() => data?.roots ?? [], [data?.roots]);
  const currentPath = data?.path ?? browsePath;
  const matchedRoot = useMemo(
    () => (currentPath ? findMatchingRoot(currentPath, roots) : undefined),
    [currentPath, roots]
  );

  const breadcrumbs = useMemo(
    () => (currentPath ? buildBreadcrumbs(currentPath) : []),
    [currentPath]
  );

  const folders = useMemo(
    () => (data?.entries ?? []).filter((e) => e.is_dir),
    [data?.entries]
  );

  return (
    <div className="rounded-xl border border-indigo-200 dark:border-indigo-900/60 bg-zinc-50/90 dark:bg-zinc-950/80 p-3 space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-zinc-800 dark:text-zinc-200">
          <UiIcon name="folder" size={14} className="text-indigo-500" />
          <span>远端目录浏览器</span>
          {matchedRoot && (
            <Tag size="sm" tone="indigo" label={`Root: ${matchedRoot.name}`} />
          )}
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => void fsQuery.refetch()}
            disabled={fsQuery.isFetching}
            title="刷新目录"
            className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 p-1 text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200 disabled:opacity-40"
          >
            <UiIcon
              name="refresh"
              size={12}
              className={fsQuery.isFetching ? "animate-spin" : ""}
            />
          </button>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              title="收起目录浏览器"
              className="rounded-lg p-1 text-zinc-400 hover:bg-zinc-200/70 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
            >
              <UiIcon name="x" size={13} />
            </button>
          )}
        </div>
      </div>

      {/* Configured Root Chips */}
      {roots.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400">
            根目录:
          </span>
          {roots.map((root) => {
            const isActive = matchedRoot?.path === root.path;
            return (
              <button
                key={`${root.kind}-${root.name}-${root.path}`}
                type="button"
                onClick={() => setBrowsePath(root.path)}
                title={root.path}
                className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
                  isActive
                    ? "border-indigo-500 bg-indigo-600 text-white"
                    : "border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-700 dark:text-zinc-300 hover:border-indigo-400"
                }`}
              >
                <UiIcon name="folder" size={11} />
                <span>{root.name}</span>
              </button>
            );
          })}
        </div>
      )}

      {/* Breadcrumbs & Parent Button */}
      <div className="flex items-center gap-1.5 rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-2.5 py-1.5">
        <button
          type="button"
          disabled={!data?.parent || fsQuery.isFetching}
          onClick={() => data?.parent && setBrowsePath(data.parent)}
          className="inline-flex items-center gap-1 shrink-0 rounded-md border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-800 px-2 py-0.5 text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-700 disabled:opacity-40 disabled:pointer-events-none"
        >
          <UiIcon name="arrow-up" size={11} />
          <span>上级目录</span>
        </button>

        <div className="flex flex-wrap items-center gap-0.5 min-w-0 flex-1 font-mono text-[11px] text-zinc-600 dark:text-zinc-300">
          {breadcrumbs.length === 0 ? (
            <span className="text-zinc-400 truncate">
              {browsePath || "正在定位节点根目录..."}
            </span>
          ) : (
            breadcrumbs.map((crumb, idx) => (
              <React.Fragment key={crumb.path}>
                {idx > 0 && (
                  <UiIcon
                    name="chevron-right"
                    size={11}
                    className="text-zinc-400 shrink-0"
                  />
                )}
                <button
                  type="button"
                  onClick={() => setBrowsePath(crumb.path)}
                  className={`rounded px-1 py-0.5 truncate max-w-[140px] hover:bg-zinc-100 dark:hover:bg-zinc-800 ${
                    idx === breadcrumbs.length - 1
                      ? "font-semibold text-indigo-600 dark:text-indigo-400"
                      : "text-zinc-600 dark:text-zinc-400"
                  }`}
                  title={crumb.path}
                >
                  {crumb.label}
                </button>
              </React.Fragment>
            ))
          )}
        </div>
      </div>

      {/* Directory Listing / Loading / Error */}
      {fsQuery.isLoading ? (
        <div className="flex items-center justify-center gap-2 py-6 text-xs text-zinc-400">
          <UiIcon name="loader" size={14} className="animate-spin" />
          <span>正在读取远端目录...</span>
        </div>
      ) : fsQuery.isError ? (
        <div className="flex items-start justify-between gap-2 rounded-lg border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2.5 text-xs text-rose-700 dark:text-rose-300">
          <div className="flex items-start gap-2 min-w-0">
            <UiIcon name="alert-triangle" size={14} className="shrink-0 mt-0.5" />
            <span className="break-words">
              {fsQuery.error instanceof Error
                ? fsQuery.error.message
                : "无法读取远端节点目录（节点可能已离线）"}
            </span>
          </div>
          <button
            type="button"
            onClick={() => {
              setBrowsePath("");
              void fsQuery.refetch();
            }}
            className="shrink-0 rounded-md border border-rose-300 dark:border-rose-700 px-2 py-0.5 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
          >
            重试
          </button>
        </div>
      ) : (
        <div className="max-h-44 overflow-y-auto rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 divide-y divide-zinc-100 dark:divide-zinc-800/80">
          {folders.length === 0 ? (
            <div className="py-5 text-center text-[11px] text-zinc-400">
              当前目录下没有子文件夹
            </div>
          ) : (
            folders.map((entry) => (
              <button
                key={entry.path}
                type="button"
                onClick={() => setBrowsePath(entry.path)}
                className="w-full flex items-center justify-between gap-2 px-3 py-1.5 text-left text-xs text-zinc-700 dark:text-zinc-200 hover:bg-indigo-50/70 dark:hover:bg-indigo-950/30 transition-colors"
              >
                <span className="flex items-center gap-2 min-w-0">
                  <UiIcon
                    name="folder"
                    size={13}
                    className="shrink-0 text-amber-500"
                  />
                  <span className="truncate font-mono text-[11.5px]">
                    {entry.name}
                  </span>
                </span>
                <UiIcon
                  name="chevron-right"
                  size={13}
                  className="shrink-0 text-zinc-400"
                />
              </button>
            ))
          )}
          {data?.truncated && (
            <div className="px-3 py-1 text-[10.5px] text-amber-600 dark:text-amber-400 bg-amber-50/60 dark:bg-amber-950/20">
              目录项过多，已按上限截断显示
            </div>
          )}
        </div>
      )}

      {/* Footer Selection Button */}
      <div className="flex items-center justify-between gap-2 pt-0.5">
        <span className="font-mono text-[10.5px] text-zinc-500 dark:text-zinc-400 truncate">
          {currentPath || "--"}
        </span>
        <button
          type="button"
          disabled={!currentPath || fsQuery.isError}
          onClick={() => {
            if (!currentPath) return;
            onSelect(currentPath, matchedRoot?.name);
          }}
          className="inline-flex items-center gap-1.5 shrink-0 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3 py-1.5 text-[11px] font-semibold text-white disabled:opacity-40"
        >
          <UiIcon name="check" size={12} />
          <span>使用当前目录</span>
        </button>
      </div>
    </div>
  );
};

export default RemoteDirBrowser;
