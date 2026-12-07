import React from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api/client";
import { UiIcon } from "./components/ui/UiIcon";
import { AppShell } from "./layout/AppShell";
import { FleetPage } from "./pages/FleetPage";
import { CliAuthorizePage, LoginPage } from "./pages/LoginPage";
import { MusePage } from "./pages/MusePage";
import { SettingsPage } from "./pages/SettingsPage";
import { WorkflowsPage } from "./pages/WorkflowsPage";
import { WorkspacePage } from "./pages/WorkspacePage";

const AuthenticatedApp: React.FC = () => {
  const authQuery = useQuery({
    queryKey: ["auth-me"],
    queryFn: api.authMe,
    retry: false,
  });

  if (authQuery.isLoading) {
    return (
      <div className="flex h-screen items-center justify-center bg-zinc-50 dark:bg-zinc-950 text-zinc-500 dark:text-zinc-400">
        <div className="flex items-center gap-2.5 text-sm">
          <UiIcon name="loader" size={18} className="animate-spin text-indigo-500" />
          <span>正在连接 Agent Fleet Hub...</span>
        </div>
      </div>
    );
  }

  const auth = authQuery.data;
  if (authQuery.isError || !auth || !auth.authenticated || !auth.user) {
    return <LoginPage needsSetup={auth?.needs_setup ?? false} />;
  }

  return (
    <AppShell user={auth.user}>
      <Routes>
        <Route path="/" element={<Navigate to="/workspace" replace />} />
        <Route path="/workspace" element={<WorkspacePage user={auth.user} />} />
        <Route path="/workflows" element={<WorkflowsPage />} />
        <Route path="/fleet" element={<FleetPage user={auth.user} />} />
        <Route path="/muse" element={<MusePage />} />
        <Route path="/settings" element={<SettingsPage user={auth.user} />} />
        <Route path="*" element={<Navigate to="/workspace" replace />} />
      </Routes>
    </AppShell>
  );
};

export const App: React.FC = () => {
  return (
    <Routes>
      <Route path="/cli-authorize" element={<CliAuthorizePage />} />
      <Route path="*" element={<AuthenticatedApp />} />
    </Routes>
  );
};

export default App;
