import React, { useRef } from "react";
import { api } from "../../api/client";
import type { ArtifactRecord } from "../../api/types";
import { formatBytes } from "../../utils/format";
import ChangedFilesList, { type ChangedFile } from "../ui/ChangedFilesList";
import { UiIcon } from "../ui/UiIcon";

export interface WorkflowArtifactsSectionProps {
  changedFiles: ChangedFile[];
  artifacts: ArtifactRecord[];
  uploadPending: boolean;
  previewPending: boolean;
  onUploadFile: (file: File) => void;
  onPreviewArtifact: (artifact: ArtifactRecord) => void;
}

export const WorkflowArtifactsSection: React.FC<WorkflowArtifactsSectionProps> = ({
  changedFiles,
  artifacts,
  uploadPending,
  previewPending,
  onUploadFile,
  onPreviewArtifact,
}) => {
  const fileInputRef = useRef<HTMLInputElement>(null);

  const handleFileInput = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    onUploadFile(file);
    e.target.value = "";
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <ChangedFilesList
        title="变更文件与产物列表"
        files={changedFiles}
        onFileClick={(file) => {
          const matched = artifacts.find((a) => a.name === file.path);
          if (matched) {
            onPreviewArtifact(matched);
          }
        }}
      />

      <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-sm font-bold text-zinc-900 dark:text-zinc-50 flex items-center gap-1.5">
            <UiIcon name="paperclip" size={14} className="text-indigo-500" />
            <span>工作流产物 ({artifacts.length})</span>
          </h3>
          <input
            ref={fileInputRef}
            type="file"
            className="hidden"
            onChange={handleFileInput}
          />
          <button
            type="button"
            disabled={uploadPending}
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-800 px-2.5 py-1 text-xs font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-700 disabled:opacity-50"
          >
            {uploadPending ? (
              <UiIcon name="loader" size={12} className="animate-spin" />
            ) : (
              <UiIcon name="upload" size={12} />
            )}
            <span>上传产物</span>
          </button>
        </div>

        {artifacts.length === 0 ? (
          <div className="rounded-lg border border-dashed border-zinc-200 dark:border-zinc-800 py-6 text-center text-xs text-zinc-400">
            暂无关联产物，可点击右上角上传或等待步骤产出
          </div>
        ) : (
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {artifacts.map((art) => (
              <li
                key={art.id}
                className="flex items-center justify-between gap-2 py-2"
              >
                <div className="min-w-0">
                  <div className="truncate text-xs font-medium text-zinc-800 dark:text-zinc-200 font-mono">
                    {art.name}
                  </div>
                  <div className="text-[10.5px] text-zinc-400">
                    {art.mime_type} · {formatBytes(art.size_bytes)}
                  </div>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    onClick={() => onPreviewArtifact(art)}
                    disabled={previewPending}
                    className="inline-flex items-center gap-1 rounded-md border border-zinc-200 dark:border-zinc-700 px-2 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                  >
                    <UiIcon name="eye" size={12} />
                    <span>预览</span>
                  </button>
                  <a
                    href={api.artifactDownloadUrl(art.id)}
                    download={art.name}
                    className="inline-flex items-center gap-1 rounded-md border border-zinc-200 dark:border-zinc-700 px-2 py-1 text-[11px] font-medium text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/40"
                  >
                    <UiIcon name="external-link" size={12} />
                    <span>下载</span>
                  </a>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
};
