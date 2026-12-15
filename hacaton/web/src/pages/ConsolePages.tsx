import { ChatsTab } from "../components/panel/ChatsTab";
import { IncidentsTab } from "../components/panel/IncidentsTab";
import { LlmTab } from "../components/panel/LlmTab";
import { OverviewTab } from "../components/panel/OverviewTab";
import { useConsole } from "../layouts/ConsoleLayout";
import { Analytics } from "./Analytics";
import { Audience } from "./Audience";
import { Grids } from "./Grids";
import { Playground } from "./Playground";
import { Requests } from "./Requests";
import { Rules } from "./Rules";
import { Settings } from "./Settings";
import { Superadmin } from "./Superadmin";
import { Webhooks } from "./Webhooks";

export function AppOverview() {
  const { me } = useConsole();
  return <OverviewTab me={me} />;
}

export function AppChats() {
  const { me } = useConsole();
  return <ChatsTab me={me} />;
}

export function AppIncidents() {
  return <IncidentsTab />;
}

export function AppRequests() {
  return <Requests />;
}

export function AppAudience() {
  return <Audience />;
}

export function AppAnalytics() {
  return <Analytics />;
}

export function AppRules() {
  return <Rules />;
}

export function AppGrids() {
  return <Grids />;
}

export function AppWebhooks() {
  return <Webhooks />;
}

export function AppLlm() {
  const { me } = useConsole();
  return <LlmTab me={me} />;
}

export function AppPlayground() {
  return <Playground embedded />;
}

export function AppSettings() {
  return <Settings />;
}

export function AppSuperadmin() {
  return <Superadmin />;
}
