import { QueryClientProvider } from "@tanstack/react-query";
import { useEffect, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router";

import { AskPage } from "./ai/AskPage";
import { OfflineCleanupWarning } from "./components/SignOutButton";
import { startSession, useSession, useSessionStatus } from "./lib/auth";
import { queryClient } from "./lib/queryClient";
import { AuthPage } from "./pages/AuthPage";
import { AiSettingsPage } from "./pages/AiSettingsPage";
import { AuditPage } from "./pages/AuditPage";
import { UpdatePrompt } from "./offline/UpdatePrompt";
import { MembersPage } from "./pages/MembersPage";
import { McpAccessPage } from "./pages/McpAccessPage";
import { PageView } from "./pages/PageView";
import { PublicPage } from "./pages/PublicPage";
import { ProposalsPage } from "./proposals/ProposalsPage";
import { IntakePage } from "./portal/IntakePage";
import { LostLinkPage } from "./portal/LostLinkPage";
import { PaddleCheckoutPage, PaymentReturnPage } from "./portal/Payments";
import { PortalPage } from "./portal/PortalPage";
import { PortalSettingsPage } from "./portal/PortalSettingsPage";
import { Home, NewWorkspace, WorkspaceHome, WorkspaceLayout } from "./pages/workspace";

function RequireAuth({ children }: { children: ReactNode }) {
  const session = useSession();
  const status = useSessionStatus();
  const location = useLocation();
  if (status === "loading") {
    return <div className="p-8 text-sm text-zinc-500" role="status">Loading…</div>;
  }
  if (!session) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return children;
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/public/:token" element={<PublicPage />} />
      <Route path="/intake/:token" element={<IntakePage />} />
      <Route path="/portal" element={<LostLinkPage />} />
      <Route path="/portal/return" element={<PaymentReturnPage />} />
      <Route path="/portal/:token" element={<PortalPage />} />
      <Route path="/pay/paddle/:paymentId" element={<PaddleCheckoutPage />} />
      <Route path="/login" element={<AuthPage mode="login" />} />
      <Route path="/register" element={<AuthPage mode="register" />} />
      <Route path="/" element={<RequireAuth><Home /></RequireAuth>} />
      <Route path="/new-workspace" element={<RequireAuth><NewWorkspace /></RequireAuth>} />
      <Route path="/w/:workspaceId" element={<RequireAuth><WorkspaceLayout /></RequireAuth>}>
        <Route index element={<WorkspaceHome />} />
        <Route path="p/:pageId" element={<PageView />} />
        <Route path="settings" element={<AiSettingsPage />} />
        <Route path="members" element={<MembersPage />} />
        <Route path="ai-tools" element={<McpAccessPage />} />
        <Route path="activity" element={<AuditPage />} />
        <Route path="proposals" element={<ProposalsPage />} />
        <Route path="portal" element={<PortalSettingsPage />} />
        <Route path="ask" element={<AskPage />} />
        <Route path="ask/:conversationId" element={<AskPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

export default function App() {
  // A changed identity retires the old client before session subscribers are notified.
  const session = useSession();
  useEffect(startSession, []);
  return (
    <QueryClientProvider client={queryClient} key={session?.user.id ?? "signed-out"}>
      <OfflineCleanupWarning />
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
      <UpdatePrompt />
    </QueryClientProvider>
  );
}
