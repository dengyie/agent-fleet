import React from "react";
import { useNavigate } from "react-router-dom";
import { EmptyState } from "../components/ui/EmptyState";

export const MusePage: React.FC = () => {
  const navigate = useNavigate();

  return (
    <div className="flex h-full items-center justify-center p-6 overflow-y-auto">
      <div className="w-full max-w-lg rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm">
        <EmptyState
          icon="sparkles"
          title="Muse · Phase 3 规划中"
          description="Native Muse Workspace 将在 Phase 3 上线，提供原生多角色协作画布、持久化上下文记忆与跨仓库实时协同体验。"
          actionLabel="返回工作台"
          onAction={() => navigate("/workspace")}
        />
      </div>
    </div>
  );
};

export default MusePage;
