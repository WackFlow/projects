export type PanelTab = "overview" | "chats" | "incidents" | "stats" | "llm" | "access";

export interface OrgInfo {
  id: number;
  name: string;
  slug: string;
  status: string;
  is_demo: boolean;
}

export interface MeData {
  user: {
    id: number;
    email?: string | null;
    name?: string | null;
    telegram_id?: number | null;
    telegram_username?: string | null;
    username?: string | null;
    telegram_verified?: boolean;
    is_superadmin?: boolean;
  };
  org: OrgInfo | null;
  role: string;
  brand: string;
  chats_count: number;
  public_url: string;
}

export interface PanelChatSettings {
  review_threshold: number;
  block_threshold: number;
  enabled_categories: string[] | null;
  custom_rules_text: string | null;
  rules_text: string | null;
  welcome_text: string | null;
  stop_words: string[] | null;
  punishment_matrix: Record<string, unknown> | null;
  link_policy: Record<string, unknown> | null;
  antiraid: Record<string, unknown> | null;
  admins?: unknown;
  whitelist?: unknown;
  lockdown?: unknown;
}

export interface PanelChat {
  id: number;
  platform: string;
  external_id: string;
  title: string | null;
  mode: string;
  status: string;
  network_id: number | null;
  log_chat_id: string | null;
  policy_version: number;
  created_at: string;
  settings: PanelChatSettings;
}

export interface LinkCodeResponse {
  code: string;
  deep_link: string | null;
  command_hint: string;
  expires_in: number;
  moderator_bot_username?: string | null;
}

export interface OrganizationItem {
  id: number;
  name: string;
  slug: string;
  status: string;
  role: string;
  is_demo: boolean;
  is_active: boolean;
}

export interface OrganizationsResponse {
  active_org_id: number | null;
  organizations: OrganizationItem[];
}

export interface TelegramLinkCodeResponse {
  code: string;
  expires_in: number;
  deep_link: string | null;
  command_hint: string;
  moderator_bot_username: string | null;
}

export interface TelegramLinkStatusResponse {
  used: boolean;
  expired: boolean;
  chats_count: number;
}

export interface IncidentItem {
  id: number;
  chat_id: string | null;
  platform: string;
  message_id: string | null;
  user_id: string | null;
  username: string | null;
  text: string | null;
  verdict: string;
  action_taken: string | null;
  category: string | null;
  categories: string[] | null;
  score: number;
  findings: Record<string, unknown>[] | null;
  trace: Record<string, unknown> | null;
  actions: unknown;
  source: string | null;
  status: string;
  message_revision: number | null;
  expires_at: string | null;
  created_at: string;
}

export interface ExecutionItem {
  id: number;
  chat_id: number | null;
  platform: string;
  external_chat_id: string | null;
  message_id: string | null;
  action_type: string;
  verdict: unknown;
  attempt: unknown;
  result: unknown;
  ok: boolean;
  created_at: string;
}

export interface StatsDay {
  messages: number;
  incidents: number;
  llm_calls: number;
  tokens_saved: number;
  llm_cached_calls: number;
  llm_skipped_calls: number;
  llm_limit_skips: number;
  llm_failed_calls: number;
  llm_prompt_tokens: number;
  llm_completion_tokens: number;
  llm_cost_micros: number;
}

export interface TopViolator {
  user_id: string;
  username: string | null;
  incidents: number;
}

export interface TopActive {
  user_id: string;
  username: string | null;
  messages: number;
  first_seen: string;
  last_seen: string;
}

export interface StatsData {
  days: number;
  messages_total: number;
  incidents_total: number;
  all_time_incidents: number;
  llm_calls: number;
  llm_cached_calls: number;
  llm_skipped_calls: number;
  llm_limit_skips: number;
  llm_failed_calls: number;
  llm_prompt_tokens: number;
  llm_completion_tokens: number;
  llm_cost_micros: number;
  tokens_saved: number;
  categories: Record<string, number>;
  by_day: Record<string, StatsDay>;
  top_violators: TopViolator[];
  top_active: TopActive[];
}

export interface EffectiveLLM {
  provider: string;
  base_url: string;
  model: string;
  api_key_configured: boolean;
  api_key_masked: string;
  max_tokens: number;
  timeout_seconds: number;
  enabled: boolean;
  daily_limit: number;
  daily_token_limit: number;
}

export interface LLMResponse {
  effective: EffectiveLLM;
  has_org_override?: boolean;
}

export interface ApiKeyItem {
  id: number;
  name: string;
  prefix: string;
  scopes: string[] | null;
  revoked: boolean;
  last_used_at: string | null;
  created_at: string;
}

export interface ApiKeyCreated {
  id: number;
  name: string;
  api_key: string;
  prefix: string;
  scopes: string[] | null;
}
