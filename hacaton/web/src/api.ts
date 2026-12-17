import type {
  AuthTokenResponse,
  CheckRequest,
  CheckResponse,
  TelegramCodeRequest,
  TelegramDeeplinkStartResponse,
  TelegramDeeplinkStatusResponse,
} from "./api-types";
import { BRAND_NAME, FALLBACK_BOT_USERNAMES } from "./brand";
import type {
  AnalyticsConfigResponse,
  AnalyticsOverviewResponse,
  AudienceResponse,
  BulkRequestPayload,
  BulkRequestPreviewResponse,
  BulkRequestResult,
  ChatGrid,
  DownloadedFile,
  GridApplyPolicyPayload,
  GridApplyPolicyResponse,
  GridGbanResponse,
  GridGunbanResponse,
  IntegrationsPayload,
  IntegrationsResponse,
  JoinRequestsResponse,
  LLMResponse,
  OrganizationRequestResponse,
  OrganizationsResponse,
  PanelChat,
  RequestActionResponse,
  RollbackPayload,
  RollbackPreviewPayload,
  RollbackPreviewResponse,
  RollbackResult,
  TelegramLinkCodeResponse,
  TelegramLinkStatusResponse,
  WebhookDeliveryItem,
  WebhookItem,
} from "./panel-types";

const API_BASE = (
  (import.meta.env.VITE_API_BASE_URL as string | undefined) ??
  (import.meta.env.VITE_API_URL as string | undefined) ??
  ""
)
  .trim()
  .replace(/\/+$/, "");
const crossOrigin =
  Boolean(API_BASE) &&
  typeof window !== "undefined" &&
  new URL(API_BASE, window.location.href).origin !== window.location.origin;
const credentials: RequestCredentials = crossOrigin ? "omit" : "same-origin";
let authToken: string | null = null;
let csrfToken: string | null = null;

function readCookie(name: string): string | null {
  if (crossOrigin || typeof document === "undefined") return null;
  const prefix = `${name}=`;
  for (const part of document.cookie.split(";")) {
    const item = part.trim();
    if (item.startsWith(prefix)) return decodeURIComponent(item.slice(prefix.length));
  }
  return null;
}

export function getToken(): string | null {
  return authToken;
}

export function setToken(token: string): void {
  authToken = token;
}

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

export function getCsrfToken(): string | null {
  return readCookie("ec_csrf") ?? csrfToken;
}

export function clearToken(): void {
  authToken = null;
  csrfToken = null;
}

export function hasAuthSession(): boolean {
  return Boolean(authToken || readCookie("ec_csrf"));
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export interface ApiOptions extends RequestInit {
  skipAuth?: boolean;
}

function parseDetail(data: unknown, status: number): string {
  if (data && typeof data === "object" && "detail" in data) {
    const detail = (data as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const parts = detail
        .map((item) => {
          if (item && typeof item === "object" && "msg" in item) {
            return String((item as { msg: unknown }).msg);
          }
          return String(item);
        })
        .filter(Boolean);
      if (parts.length > 0) return parts.join("; ");
    }
    if (detail != null) return String(detail);
  }
  return `Ошибка ${status}`;
}

export async function api<T>(path: string, options: ApiOptions = {}): Promise<T> {
  const { skipAuth, ...requestInit } = options;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((requestInit.headers as Record<string, string> | undefined) ?? {}),
  };
  const token = getToken();
  const isPublicPath = path.startsWith("/api/v1/check") || path.startsWith("/api/public");
  if (token && !skipAuth && !isPublicPath) {
    headers.Authorization = `Bearer ${token}`;
  }
  const method = (requestInit.method ?? "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrf = getCsrfToken();
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }
  const response = await fetch(`${API_BASE}${path}`, {
    ...requestInit,
    headers,
    credentials,
  });
  let data: unknown = null;
  const text = await response.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!response.ok) {
    throw new ApiError(response.status, parseDetail(data, response.status));
  }
  if (data && typeof data === "object" && "csrf_token" in data) {
    const value = (data as { csrf_token?: unknown }).csrf_token;
    if (typeof value === "string") setCsrfToken(value);
  }
  return data as T;
}

export interface PublicConfig {
  brand_name: string;
  moderator_bot_username: string;
  config_bot_username: string;
  support_bot_username: string;
  approval_required: boolean;
}

export async function fetchPublicConfig(): Promise<PublicConfig> {
  try {
    const data = await api<Partial<PublicConfig>>("/api/public/config");
    return {
      brand_name: data.brand_name?.trim() || BRAND_NAME,
      moderator_bot_username:
        data.moderator_bot_username?.trim() || FALLBACK_BOT_USERNAMES.moderator,
      config_bot_username: data.config_bot_username?.trim() || FALLBACK_BOT_USERNAMES.config,
      support_bot_username: data.support_bot_username?.trim() || FALLBACK_BOT_USERNAMES.support,
      approval_required: Boolean(data.approval_required),
    };
  } catch {
    return {
      brand_name: BRAND_NAME,
      moderator_bot_username: FALLBACK_BOT_USERNAMES.moderator,
      config_bot_username: FALLBACK_BOT_USERNAMES.config,
      support_bot_username: FALLBACK_BOT_USERNAMES.support,
      approval_required: false,
    };
  }
}

export async function checkText(payload: CheckRequest): Promise<CheckResponse> {
  return api<CheckResponse>("/api/v1/check", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// ---------------- Auth helpers ----------------

export async function loginEmail(
  email: string,
  password: string,
  totpCode?: string,
): Promise<AuthTokenResponse> {
  return api<AuthTokenResponse>("/api/panel/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password, totp_code: totpCode || undefined }),
    skipAuth: true,
  });
}

export async function logoutPanel(): Promise<void> {
  try {
    await api<{ ok: boolean }>("/api/panel/auth/logout", { method: "POST" });
  } finally {
    clearToken();
  }
}

export interface AuthSessionItem {
  id: number;
  ip_address: string | null;
  user_agent: string | null;
  created_at: string;
  last_seen_at: string | null;
  expires_at: string;
  revoked: boolean;
  current: boolean;
}

export async function fetchAuthSessions(): Promise<AuthSessionItem[]> {
  const data = await api<{ items: AuthSessionItem[] }>("/api/panel/auth/sessions");
  return data.items;
}

export async function revokeAuthSession(sessionId: number): Promise<void> {
  await api<{ ok: boolean }>(`/api/panel/auth/sessions/${sessionId}`, { method: "DELETE" });
}

export async function revokeAllAuthSessions(): Promise<{ revoked: number }> {
  return api<{ ok: boolean; revoked: number }>("/api/panel/auth/sessions/revoke-all", {
    method: "POST",
  });
}

export async function setupTotp(): Promise<{ secret: string; otpauth_uri: string }> {
  return api<{ secret: string; otpauth_uri: string }>("/api/panel/auth/2fa/setup", {
    method: "POST",
  });
}

export async function enableTotp(code: string): Promise<{ enabled: boolean }> {
  return api<{ ok: boolean; enabled: boolean }>("/api/panel/auth/2fa/enable", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

export interface OnboardingData {
  org_id: number;
  steps: { key: string; title: string; done: boolean }[];
  completed: number;
  total: number;
  percent: number;
  next_step: { key: string; title: string; done: boolean } | null;
}

export interface UsageData {
  day: string;
  plan: string;
  trial_ends_at: string | null;
  quotas: Record<string, number>;
  usage: Record<string, number>;
  limits: Record<string, number>;
  exceeded: Record<string, boolean>;
  plans_available: string[];
}

export interface BotDiagnosticsData {
  chats: {
    chat_id: number;
    healthy: boolean;
    missing_permissions: string[];
    permissions: { permission: string; title: string; granted: boolean | string }[];
  }[];
  privacy: Record<string, unknown>;
  summary: { chats_total: number; healthy: number; with_missing_permissions: number };
}

export async function fetchOnboarding(): Promise<OnboardingData> {
  return api<OnboardingData>("/api/panel/onboarding/progress");
}

export async function fetchUsage(): Promise<UsageData> {
  return api<UsageData>("/api/panel/usage");
}

export async function fetchBotDiagnostics(): Promise<BotDiagnosticsData> {
  return api<BotDiagnosticsData>("/api/panel/diagnostics/bot");
}

export interface DigestRunItem {
  id: number;
  period_start: string;
  period_end: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export async function fetchDigests(): Promise<DigestRunItem[]> {
  const data = await api<{ items: DigestRunItem[] }>("/api/panel/digests");
  return data.items;
}

export async function generateDigest(): Promise<DigestRunItem> {
  const data = await api<{ digest: DigestRunItem }>("/api/panel/digests/generate", {
    method: "POST",
  });
  return data.digest;
}

export interface TrainerScenario {
  id: string;
  title: string;
  text: string;
}

export interface TrainerAnswer {
  scenario_id: string;
  correct: boolean;
  expected: string;
  category: string | null;
  explanation: string;
  red_flags: string[];
}

export async function fetchTrainerScenarios(): Promise<TrainerScenario[]> {
  const data = await api<{ items: TrainerScenario[] }>("/api/panel/trainer/scenarios");
  return data.items;
}

export async function answerTrainer(scenarioId: string, answer: string): Promise<TrainerAnswer> {
  return api<TrainerAnswer>("/api/panel/trainer/answer", {
    method: "POST",
    body: JSON.stringify({ scenario_id: scenarioId, answer }),
  });
}

export async function exportPolicy(chatId: number): Promise<Record<string, unknown>> {
  return api<Record<string, unknown>>(`/api/panel/chats/${chatId}/policies/export`);
}

export async function importPolicy(
  chatId: number,
  document: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  return api<Record<string, unknown>>(`/api/panel/chats/${chatId}/policies/import`, {
    method: "POST",
    body: JSON.stringify(document),
  });
}

export async function rollbackPolicy(
  chatId: number,
  version: number,
): Promise<Record<string, unknown>> {
  return api<Record<string, unknown>>(`/api/panel/chats/${chatId}/policies/rollback`, {
    method: "POST",
    body: JSON.stringify({ version }),
  });
}

export interface MemberItem {
  user_id: number;
  email: string | null;
  name: string;
  role: string;
  is_owner: boolean;
}

export interface InvitationItem {
  id: number;
  email: string | null;
  role: string;
  token_prefix: string;
  expires_at: string;
  active: boolean;
  accept_url?: string;
}

export async function fetchMembers(): Promise<MemberItem[]> {
  const data = await api<{ items: MemberItem[] }>("/api/panel/organization/members");
  return data.items;
}

export async function updateMemberRole(userId: number, role: string): Promise<void> {
  await api<{ ok: boolean }>(`/api/panel/organization/members/${userId}`, {
    method: "PATCH",
    body: JSON.stringify({ role }),
  });
}

export async function fetchInvitations(): Promise<InvitationItem[]> {
  const data = await api<{ items: InvitationItem[] }>("/api/panel/invitations");
  return data.items;
}

export async function createInvitation(email: string, role: string): Promise<InvitationItem> {
  return api<InvitationItem>("/api/panel/invitations", {
    method: "POST",
    body: JSON.stringify({ email: email || undefined, role }),
  });
}

export async function revokeInvitation(id: number): Promise<void> {
  await api<{ ok: boolean }>(`/api/panel/invitations/${id}`, { method: "DELETE" });
}

export async function requeueWebhookDelivery(deliveryId: number): Promise<WebhookDeliveryItem> {
  return api<WebhookDeliveryItem>(`/api/panel/webhooks/deliveries/${deliveryId}/requeue`, {
    method: "POST",
  });
}

export interface CapabilityFeatureRow {
  feature: string;
  title: string;
  badges: Record<string, string>;
}

export interface CapabilityData {
  platforms: {
    platform: string;
    title: string;
    configured: boolean;
    profile: string;
    badges: Record<string, string>;
  }[];
  badge_table: CapabilityFeatureRow[];
}

export async function fetchCapabilities(): Promise<CapabilityData> {
  return api<CapabilityData>("/api/panel/integrations/capabilities");
}

export interface PlatformIdentityItem {
  id: number;
  identity_key: string;
  platform: string;
  platform_user_id: string;
  username: string | null;
}

export async function fetchIdentities(): Promise<PlatformIdentityItem[]> {
  const data = await api<{ items: PlatformIdentityItem[] }>("/api/panel/identities");
  return data.items;
}

export async function linkIdentity(payload: {
  platform: string;
  platform_user_id: string;
  identity_key?: string;
  username?: string;
}): Promise<PlatformIdentityItem> {
  return api<PlatformIdentityItem>("/api/panel/identities", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function unlinkIdentity(linkId: number): Promise<void> {
  await api<{ ok: boolean }>(`/api/panel/identities/${linkId}`, { method: "DELETE" });
}

export async function disableTotp(code: string): Promise<{ enabled: boolean }> {
  return api<{ ok: boolean; enabled: boolean }>("/api/panel/auth/2fa/disable", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

export async function registerEmail(payload: {
  email: string;
  password: string;
  name?: string;
  org_name?: string;
}): Promise<AuthTokenResponse> {
  return api<AuthTokenResponse>("/api/panel/auth/register", {
    method: "POST",
    body: JSON.stringify(payload),
    skipAuth: true,
  });
}

export function requestEmailVerification() {
  return api<{ sent: boolean }>("/api/panel/auth/email/verify/request", { method: "POST" });
}

export function verifyEmail(code: string) {
  return api<{ verified: boolean }>("/api/panel/auth/email/verify", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

export function requestPasswordReset(email: string) {
  return api<{ ok: boolean }>("/api/panel/auth/password/reset/request", {
    method: "POST",
    body: JSON.stringify({ email }),
    skipAuth: true,
  });
}

export function resetPassword(email: string, code: string, newPassword: string) {
  return api<{ ok: boolean }>("/api/panel/auth/password/reset", {
    method: "POST",
    body: JSON.stringify({ email, code, new_password: newPassword }),
    skipAuth: true,
  });
}

export async function loginMagic(token: string): Promise<AuthTokenResponse> {
  return api<AuthTokenResponse>("/api/panel/auth/magic", {
    method: "POST",
    body: JSON.stringify({ token }),
    skipAuth: true,
  });
}

export async function loginDemo(): Promise<AuthTokenResponse> {
  return api<AuthTokenResponse>("/api/panel/auth/demo", {
    method: "POST",
    skipAuth: true,
  });
}

export async function startTelegramDeeplink(
  purpose: "login" | "link",
  skipAuth: boolean,
): Promise<TelegramDeeplinkStartResponse> {
  return api<TelegramDeeplinkStartResponse>("/api/panel/auth/telegram/deeplink/start", {
    method: "POST",
    body: JSON.stringify({ purpose }),
    skipAuth,
  });
}

export async function pollTelegramDeeplink(
  token: string,
  skipAuth: boolean,
): Promise<TelegramDeeplinkStatusResponse> {
  return api<TelegramDeeplinkStatusResponse>("/api/panel/auth/telegram/deeplink/status", {
    method: "POST",
    body: JSON.stringify({ token }),
    skipAuth,
  });
}

export async function submitTelegramCode(
  code: string,
  skipAuth: boolean,
): Promise<AuthTokenResponse> {
  const payload: TelegramCodeRequest = { code };
  return api<AuthTokenResponse>("/api/panel/auth/telegram/code", {
    method: "POST",
    body: JSON.stringify(payload),
    skipAuth,
  });
}

export async function fetchOrganizations(): Promise<OrganizationsResponse> {
  return api<OrganizationsResponse>("/api/panel/organizations");
}

export async function requestOrganization(name: string): Promise<OrganizationRequestResponse> {
  return api<OrganizationRequestResponse>("/api/panel/organizations", {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

export async function selectOrganization(orgId: number): Promise<OrganizationsResponse> {
  return api<OrganizationsResponse>("/api/panel/organizations/select", {
    method: "POST",
    body: JSON.stringify({ org_id: orgId }),
  });
}

export async function createTelegramLinkCode(): Promise<TelegramLinkCodeResponse> {
  return api<TelegramLinkCodeResponse>("/api/panel/telegram/link-code", {
    method: "POST",
  });
}

export async function checkTelegramLinkStatus(code: string): Promise<TelegramLinkStatusResponse> {
  return api<TelegramLinkStatusResponse>("/api/panel/telegram/link-status", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

export const CATEGORY_LABELS: Record<string, string> = {
  PHISHING: "Фишинг и ссылки",
  RECRUITMENT: "Вербовка",
  SCAM: "Мошенничество",
  SPAM: "Спам и рейды",
  TOXICITY: "Токсичность",
  RULES: "Правила чата",
};

export const ALL_CATEGORIES = ["PHISHING", "RECRUITMENT", "SCAM", "SPAM", "TOXICITY", "RULES"];

export function categoryLabel(code: string | null | undefined): string {
  if (!code) return "—";
  return CATEGORY_LABELS[code] ?? code;
}

// ---------------- Stage 6: Panel helpers ----------------

export async function fetchLlm(): Promise<LLMResponse> {
  return api<LLMResponse>("/api/panel/llm");
}

export async function updatePanelChat(
  chatId: number,
  payload: Record<string, unknown>,
): Promise<PanelChat> {
  return api<PanelChat>(`/api/panel/chats/${chatId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export interface RequestsQuery {
  chat_id?: number | null;
  status?: string;
  risk_min?: number | null;
  limit?: number;
}

export async function fetchRequests(query: RequestsQuery = {}): Promise<JoinRequestsResponse> {
  const params = new URLSearchParams();
  if (query.chat_id != null) params.set("chat_id", String(query.chat_id));
  if (query.status) params.set("status", query.status);
  if (query.risk_min != null) params.set("risk_min", String(query.risk_min));
  if (query.limit != null) params.set("limit", String(query.limit));
  const suffix = params.toString();
  return api<JoinRequestsResponse>(`/api/panel/requests${suffix ? `?${suffix}` : ""}`);
}

export async function approveRequest(requestId: number): Promise<RequestActionResponse> {
  return api<RequestActionResponse>(`/api/panel/requests/${requestId}/approve`, {
    method: "POST",
  });
}

export async function rejectRequest(requestId: number): Promise<RequestActionResponse> {
  return api<RequestActionResponse>(`/api/panel/requests/${requestId}/reject`, {
    method: "POST",
  });
}

export async function previewBulkRequests(
  payload: BulkRequestPayload,
): Promise<BulkRequestPreviewResponse> {
  return api<BulkRequestPreviewResponse>("/api/panel/requests/bulk-preview", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function bulkRequests(
  payload: BulkRequestPayload & { confirmation_token: string },
): Promise<BulkRequestResult> {
  return api<BulkRequestResult>("/api/panel/requests/bulk", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface AudienceQuery {
  chat_id?: number | null;
  days?: number;
  limit?: number;
}

export async function fetchAudience(query: AudienceQuery = {}): Promise<AudienceResponse> {
  const params = new URLSearchParams();
  if (query.chat_id != null) params.set("chat_id", String(query.chat_id));
  if (query.days != null) params.set("days", String(query.days));
  if (query.limit != null) params.set("limit", String(query.limit));
  const suffix = params.toString();
  return api<AudienceResponse>(`/api/panel/audience${suffix ? `?${suffix}` : ""}`);
}

export async function rollbackPreview(
  payload: RollbackPreviewPayload,
): Promise<RollbackPreviewResponse> {
  return api<RollbackPreviewResponse>("/api/panel/audience/rollback-preview", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function rollbackAudience(payload: RollbackPayload): Promise<RollbackResult> {
  return api<RollbackResult>("/api/panel/audience/rollback", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface ExportParams {
  format: "csv" | "json";
  kind: "audience" | "incidents";
  chat_id?: number | null;
  days?: number;
}

function parseContentDispositionFilename(header: string | null): string | null {
  if (!header) return null;
  const utf8 = /filename\*=UTF-8''([^;\n]+)/i.exec(header);
  if (utf8?.[1]) {
    try {
      return decodeURIComponent(utf8[1].trim().replace(/^"|"$/g, ""));
    } catch {
      return utf8[1].trim().replace(/^"|"$/g, "");
    }
  }
  const plain = /filename="?([^";\n]+)"?/i.exec(header);
  return plain?.[1]?.trim() ?? null;
}

export async function downloadPanelExport(params: ExportParams): Promise<DownloadedFile> {
  const query = new URLSearchParams();
  query.set("format", params.format);
  query.set("kind", params.kind);
  if (params.chat_id != null) query.set("chat_id", String(params.chat_id));
  if (params.days != null) query.set("days", String(params.days));
  const headers: Record<string, string> = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(`${API_BASE}/api/panel/audience/export?${query.toString()}`, {
    headers,
    credentials,
  });
  if (!response.ok) {
    const text = await response.text();
    let data: unknown = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { detail: text };
      }
    }
    throw new ApiError(response.status, parseDetail(data, response.status));
  }
  const blob = await response.blob();
  const filename =
    parseContentDispositionFilename(response.headers.get("Content-Disposition")) ??
    `${params.kind === "audience" ? "easycontur-audience" : "easycontur-incidents"}.${params.format}`;
  return { blob, filename };
}

export async function exportAudienceCsv(chatId: number | null, days: number) {
  return downloadPanelExport({ format: "csv", kind: "audience", chat_id: chatId, days });
}

export async function exportIncidentsCsv(chatId: number | null, days: number) {
  return downloadPanelExport({ format: "csv", kind: "incidents", chat_id: chatId, days });
}

export async function exportAudienceJson(chatId: number | null, days: number) {
  return downloadPanelExport({ format: "json", kind: "audience", chat_id: chatId, days });
}

// ---------------- Stage 7: интеграции VK и BYOK-аналитика ----------------

export async function fetchIntegrations(): Promise<IntegrationsResponse> {
  return api<IntegrationsResponse>("/api/panel/integrations");
}

export async function saveIntegrations(
  payload: IntegrationsPayload,
): Promise<IntegrationsResponse & { ok: boolean }> {
  return api<IntegrationsResponse & { ok: boolean }>("/api/panel/integrations", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function fetchAnalyticsConfig(): Promise<AnalyticsConfigResponse> {
  return api<AnalyticsConfigResponse>("/api/panel/analytics/config");
}

export async function saveAnalyticsConfig(payload: {
  tgstat_api_key?: string;
  clear_tgstat_api_key?: boolean;
  tgstat_channel?: string;
  tgstat_enabled?: boolean;
  vk_stats_enabled?: boolean;
}): Promise<AnalyticsConfigResponse> {
  return api<AnalyticsConfigResponse>("/api/panel/analytics/config", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function fetchAnalyticsOverview(days: number): Promise<AnalyticsOverviewResponse> {
  return api<AnalyticsOverviewResponse>(`/api/panel/analytics/overview?days=${days}`);
}

export async function importAnalyticsData(
  format: "csv" | "json",
  raw: string,
): Promise<{ ok: boolean; imported: number; days: string[]; source: string }> {
  const token = getToken();
  const csrf = getCsrfToken();
  const response = await fetch(`${API_BASE}/api/panel/analytics/import?format=${format}`, {
    method: "POST",
    credentials,
    headers: {
      "Content-Type": format === "json" ? "application/json" : "text/csv",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(csrf ? { "X-CSRF-Token": csrf } : {}),
    },
    body: raw,
  });
  const text = await response.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!response.ok) {
    throw new ApiError(response.status, parseDetail(data, response.status));
  }
  return data as { ok: boolean; imported: number; days: string[]; source: string };
}

export async function downloadAnalyticsExport(params: {
  format: "csv" | "json";
  kind: "analytics" | "events";
  days: number;
}): Promise<DownloadedFile> {
  const query = new URLSearchParams();
  query.set("format", params.format);
  query.set("kind", params.kind);
  query.set("days", String(params.days));
  const headers: Record<string, string> = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(`${API_BASE}/api/panel/analytics/export?${query.toString()}`, {
    headers,
    credentials,
  });
  if (!response.ok) {
    const text = await response.text();
    let data: unknown = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { detail: text };
      }
    }
    throw new ApiError(response.status, parseDetail(data, response.status));
  }
  const blob = await response.blob();
  const filename =
    parseContentDispositionFilename(response.headers.get("Content-Disposition")) ??
    `${params.kind}.${params.format}`;
  return { blob, filename };
}

export async function fetchGrids(): Promise<ChatGrid[]> {
  const data = await api<{ items: ChatGrid[] }>("/api/panel/grids");
  return data.items;
}

export async function createGrid(payload: {
  name: string;
  description?: string;
  chat_ids: number[];
}): Promise<ChatGrid> {
  return api<ChatGrid>("/api/panel/grids", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateGrid(
  gridId: number,
  payload: { name?: string; description?: string; chat_ids?: number[] },
): Promise<ChatGrid> {
  return api<ChatGrid>(`/api/panel/grids/${gridId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteGrid(
  gridId: number,
): Promise<{ ok: boolean; id: number; detached_chat_ids: number[] }> {
  return api<{ ok: boolean; id: number; detached_chat_ids: number[] }>(
    `/api/panel/grids/${gridId}`,
    { method: "DELETE" },
  );
}

export async function applyGridPolicy(
  gridId: number,
  payload: GridApplyPolicyPayload,
): Promise<GridApplyPolicyResponse> {
  return api<GridApplyPolicyResponse>(`/api/panel/grids/${gridId}/apply-policy`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function gridGban(
  gridId: number,
  payload: { user_id: string; username?: string; reason?: string },
): Promise<GridGbanResponse> {
  return api<GridGbanResponse>(`/api/panel/grids/${gridId}/gban`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function gridGunban(
  gridId: number,
  payload: { user_id: string; reason?: string },
): Promise<GridGunbanResponse> {
  return api<GridGunbanResponse>(`/api/panel/grids/${gridId}/gunban`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchWebhooks(): Promise<WebhookItem[]> {
  const data = await api<{ items: WebhookItem[] }>("/api/panel/webhooks");
  return data.items;
}

export async function createWebhook(payload: {
  name?: string;
  url: string;
  secret: string;
  secret_secondary?: string;
  events: string[];
  network_id?: number | null;
  enabled?: boolean;
  preset?: string;
  schema_version?: string;
}): Promise<WebhookItem> {
  return api<WebhookItem>("/api/panel/webhooks", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateWebhook(
  webhookId: number,
  payload: {
    name?: string;
    url?: string;
    secret?: string;
    secret_secondary?: string;
    events?: string[];
    network_id?: number | null;
    enabled?: boolean;
    preset?: string;
    schema_version?: string;
  },
): Promise<WebhookItem> {
  return api<WebhookItem>(`/api/panel/webhooks/${webhookId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteWebhook(webhookId: number): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`/api/panel/webhooks/${webhookId}`, { method: "DELETE" });
}

export async function fetchWebhookDeliveries(
  webhookId: number,
  limit = 50,
): Promise<WebhookDeliveryItem[]> {
  const data = await api<{ items: WebhookDeliveryItem[] }>(
    `/api/panel/webhooks/${webhookId}/deliveries?limit=${limit}`,
  );
  return data.items;
}
