import React from "react";
import { useNavigate } from "react-router-dom";
import { EmptyState } from "../components/ui/EmptyState";

export const WorkflowsPage: React.FC = () => {
  const navigate = useNavigate();

  return (
    <div className="flex h-full items-center justify-center p-6 overflow-y-auto">
      <div className="w-full max-w-lg rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm">
        <EmptyState
          icon="git-branch"
          title="协作流 · Phase 2 规划中"
          description="统一任务编排（Unified Task / Workflow / DAG）将在 Phase 2 上线，支持跨节点多 Agent 任务依赖图、自动路由、并发执行与结果归档。"
          actionLabel="返回工作台"
          onAction={() => navigate("/workspace")}
        />
      </div>
    </div>
  );
};

export default WorkflowsPage;
