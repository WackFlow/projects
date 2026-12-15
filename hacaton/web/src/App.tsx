import { Navigate, Route, Routes } from "react-router-dom";
import { ConsoleLayout } from "./layouts/ConsoleLayout";
import { PublicLayout } from "./layouts/PublicLayout";
import { ApiDocs } from "./pages/ApiDocs";
import {
  AppAnalytics,
  AppAudience,
  AppChats,
  AppGrids,
  AppIncidents,
  AppLlm,
  AppOverview,
  AppPlayground,
  AppRequests,
  AppRules,
  AppSettings,
  AppSuperadmin,
  AppWebhooks,
} from "./pages/ConsolePages";
import { Landing } from "./pages/Landing";
import { Login } from "./pages/Login";
import { Playground } from "./pages/Playground";
import { Security } from "./pages/Security";

export function App() {
  return (
    <Routes>
      <Route element={<PublicLayout />}>
        <Route path="/" element={<Landing />} />
        <Route path="/playground" element={<Playground />} />
        <Route path="/security" element={<Security />} />
        <Route path="/api" element={<ApiDocs />} />
        <Route path="/login" element={<Login />} />
      </Route>

      <Route path="/app" element={<ConsoleLayout />}>
        <Route index element={<Navigate to="/app/overview" replace />} />
        <Route path="overview" element={<AppOverview />} />
        <Route path="chats" element={<AppChats />} />
        <Route path="incidents" element={<AppIncidents />} />
        <Route path="requests" element={<AppRequests />} />
        <Route path="audience" element={<AppAudience />} />
        <Route path="analytics" element={<AppAnalytics />} />
        <Route path="rules" element={<AppRules />} />
        <Route path="grids" element={<AppGrids />} />
        <Route path="webhooks" element={<AppWebhooks />} />
        <Route path="llm" element={<AppLlm />} />
        <Route path="playground" element={<AppPlayground />} />
        <Route path="settings" element={<AppSettings />} />
        <Route path="superadmin" element={<AppSuperadmin />} />
      </Route>

      <Route path="/panel" element={<Navigate to="/app/overview" replace />} />
      <Route path="/profile" element={<Navigate to="/app/settings" replace />} />
      <Route path="/superadmin" element={<Navigate to="/app/superadmin" replace />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
