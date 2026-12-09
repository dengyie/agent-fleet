import React, { useMemo } from "react";
import { Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api/client";
import { UiIcon } from "./components/ui/UiIcon";
import { AppShell } from "./layout/AppShell";
import { FleetPage } from "./pages/FleetPage";
import { CliAuthorizePage, LoginPage } from "./pages/LoginPage";
import { MusePage } from "./pages/MusePage";
import { SettingsPage } from "./pages/SettingsPage";
import { SettingsOverlay } from "./components/settings/SettingsOverlay";
import { WorkflowsPage } from "./pages/WorkflowsPage";
import { WorkspacePage } from "./pages/WorkspacePage";

const AuthenticatedApp: React.FC = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const routeState = location.state as { backgroundLocation?: ReturnType<typeof useLocation> } | null;
  const backgroundLocation = routeState?.backgroundLocation;
  const settingsOpen = location.pathname === "/settings";
  const pageLocation = useMemo(() => {
    if (backgroundLocation) return backgroundLocation;
    if (settingsOpen) return { ...location, pathname: "/workspace", search: "", hash: "" };
    return location;
  }, [backgroundLocation, location, settingsOpen]);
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
      <Routes location={pageLocation}>
        <Route path="/" element={<Navigate to="/workspace" replace />} />
        <Route path="/workspace" element={<WorkspacePage user={auth.user} />} />
        <Route path="/workflows" element={<WorkflowsPage />} />
        <Route path="/fleet" element={<FleetPage user={auth.user} />} />
        <Route path="/muse" element={<MusePage />} />
        <Route path="*" element={<Navigate to="/workspace" replace />} />
      </Routes>
      {settingsOpen && (
        <SettingsOverlay
          onClose={() => {
            if (backgroundLocation) navigate(-1);
            else navigate("/workspace", { replace: true });
          }}
        >
          <SettingsPage user={auth.user} />
        </SettingsOverlay>
      )}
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
