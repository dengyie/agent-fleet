import React, { Suspense, useMemo } from "react";
import { Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api/client";
import { UiIcon } from "./components/ui/UiIcon";
import { AppShell } from "./layout/AppShell";

const CliAuthorizePage = React.lazy(() =>
  import("./pages/LoginPage").then((m) => ({ default: m.CliAuthorizePage }))
);
const LoginPage = React.lazy(() =>
  import("./pages/LoginPage").then((m) => ({ default: m.LoginPage }))
);
const SettingsOverlay = React.lazy(() =>
  import("./components/settings/SettingsOverlay").then((m) => ({
    default: m.SettingsOverlay,
  }))
);
const WorkspacePage = React.lazy(() =>
  import("./pages/WorkspacePage").then((m) => ({ default: m.WorkspacePage }))
);
const FleetPage = React.lazy(() => import("./pages/FleetPage"));
const MusePage = React.lazy(() => import("./pages/MusePage"));
const SettingsPage = React.lazy(() => import("./pages/SettingsPage"));
const WorkflowsPage = React.lazy(() => import("./pages/WorkflowsPage"));

const RouteFallback: React.FC = () => (
  <div className="flex h-full min-h-[200px] items-center justify-center text-zinc-500 dark:text-zinc-400">
    <div className="flex items-center gap-2 text-xs">
      <UiIcon name="loader" size={16} className="animate-spin text-indigo-500" />
      <span>正在加载页面...</span>
    </div>
  </div>
);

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
    return (
      <Suspense fallback={<RouteFallback />}>
        <LoginPage needsSetup={auth?.needs_setup ?? false} />
      </Suspense>
    );
  }

  return (
    <AppShell user={auth.user}>
      <Suspense fallback={<RouteFallback />}>
        <Routes location={pageLocation}>
          <Route path="/" element={<Navigate to="/workspace" replace />} />
          <Route path="/workspace" element={<WorkspacePage user={auth.user} />} />
          <Route path="/workflows" element={<WorkflowsPage />} />
          <Route path="/fleet" element={<FleetPage user={auth.user} />} />
          <Route path="/muse" element={<MusePage />} />
          <Route path="*" element={<Navigate to="/workspace" replace />} />
        </Routes>
      </Suspense>
      {settingsOpen && (
        <Suspense fallback={<RouteFallback />}>
          <SettingsOverlay
            onClose={() => {
              if (backgroundLocation) navigate(-1);
              else navigate("/workspace", { replace: true });
            }}
          >
            <Suspense fallback={<RouteFallback />}>
              <SettingsPage user={auth.user} />
            </Suspense>
          </SettingsOverlay>
        </Suspense>
      )}
    </AppShell>
  );
};

export const App: React.FC = () => {
  return (
    <Suspense fallback={<RouteFallback />}>
      <Routes>
        <Route path="/cli-authorize" element={<CliAuthorizePage />} />
        <Route path="*" element={<AuthenticatedApp />} />
      </Routes>
    </Suspense>
  );
};

export default App;
