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
  OrganizationsResponse,
  TelegramLinkCodeResponse,
  TelegramLinkStatusResponse,
} from "./panel-types";

const API_BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? "";
const TOKEN_KEY = "cs_panel_token";

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY);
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
  const response = await fetch(`${API_BASE}${path}`, { ...requestInit, headers });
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

export async function loginEmail(email: string, password: string): Promise<AuthTokenResponse> {
  return api<AuthTokenResponse>("/api/panel/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
    skipAuth: true,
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
