import type { CheckRequest, CheckResponse } from "./api-types";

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

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((options.headers as Record<string, string> | undefined) ?? {}),
  };
  const token = getToken();
  if (token && !path.startsWith("/api/v1/check") && !path.startsWith("/api/public")) {
    headers.Authorization = `Bearer ${token}`;
  }
  const response = await fetch(`${API_BASE}${path}`, { ...options, headers });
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
    const detail =
      data && typeof data === "object" && "detail" in data
        ? String((data as { detail: unknown }).detail)
        : `Ошибка ${response.status}`;
    throw new ApiError(response.status, detail);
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
    return await api<PublicConfig>("/api/public/config");
  } catch {
    return {
      brand_name: "ChatShield",
      moderator_bot_username: "",
      config_bot_username: "",
      support_bot_username: "",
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
