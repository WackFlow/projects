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

export interface ContentFiltersSettings {
  forwards: boolean;
  channel_posts: boolean;
  stickers: boolean;
  links: boolean;
  auto_unpin_channel_comments: boolean;
  sticker_packs: string[];
}

export interface FaceControlSettings {
  enabled: boolean;
  captcha_enabled: boolean;
  block_folder_invites: boolean;
  captcha_timeout_seconds: number;
  medium_threshold: number;
  high_threshold: number;
  external_check_enabled: boolean;
  external_providers: string[];
  lols_api_key_configured?: boolean;
}

export type JoinRequestsMode = "auto" | "delayed" | "manual";

export interface JoinRequestsSettings {
  mode: JoinRequestsMode;
  delay_minutes: number;
}

export interface NightModeSettings {
  enabled: boolean;
  start: string;
  end: string;
  restrict_new: boolean;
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
  content_filters?: ContentFiltersSettings | null;
  face_control?: FaceControlSettings | null;
  join_requests?: JoinRequestsSettings | null;
  lols_api_key_configured?: boolean;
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

// ---------------- Stage 6: заявки на вступление ----------------

export type JoinRequestStatus = "pending" | "delayed" | "approved" | "rejected" | "expired";

export interface JoinRequestItem {
  id: number;
  chat_id: number;
  external_chat_id: string | null;
  platform: string;
  user_id: string;
  username: string | null;
  invite_link: string | null;
  risk_score: number;
  risk_factors: string[];
  status: JoinRequestStatus | string;
  mode: string;
  created_at: string;
  available_at: string | null;
  decided_at: string | null;
  expires_at: string | null;
}

export interface JoinRequestsResponse {
  items: JoinRequestItem[];
  total: number;
  settings?: {
    mode?: JoinRequestsMode | string;
    delay_minutes?: number;
    medium_threshold?: number;
    high_threshold?: number;
  } | null;
}

export interface RequestActionResponse {
  ok: boolean;
  id: number;
  status: string;
  execution_id?: number | null;
}

export type BulkRequestAction = "approve_clean" | "reject_selected" | "reject_by_link";

export interface BulkRequestPayload {
  action: BulkRequestAction;
  chat_id?: number | null;
  request_ids?: number[];
  invite_link?: string | null;
}

export interface BulkRequestPreviewItem {
  id: number;
  user_id: string;
  username: string | null;
  risk_score: number;
  invite_link: string | null;
  status: string;
}

export interface BulkRequestPreviewResponse {
  confirmation_token: string;
  expires_in: number;
  action: string;
  count: number;
  preview: BulkRequestPreviewItem[];
}

export interface BulkRequestResult {
  ok: boolean;
  processed: number;
  execution_ids: number[];
}

// ---------------- Stage 6: аудитория и анти-рейд ----------------

export interface AudienceItem {
  id: number;
  chat_id: number;
  external_chat_id: string | null;
  user_id: string;
  username: string | null;
  invite_link: string | null;
  via_chat_folder_invite_link: boolean;
  risk_score: number;
  risk_factors: string[];
  event_type: string;
  status: string;
  joined_at: string;
  rolled_back_at: string | null;
}

export interface InviteLinkStats {
  invite_link: string;
  joins: number;
  suspicious: number;
  last_join_at: string | null;
}

export interface AntiraidStatus {
  active: boolean;
  lockdown: boolean;
  ro_until: string | null;
  joins_last_minute: number;
  threshold: number;
}

export interface AudienceResponse {
  items: AudienceItem[];
  total: number;
  invite_links: InviteLinkStats[];
  antiraid: AntiraidStatus;
  note: string;
}

export interface RollbackPreviewPayload {
  chat_id: number;
  invite_link?: string | null;
  window_minutes: number;
}

export interface RollbackPreviewItem {
  id: number;
  user_id: string;
  username: string | null;
  invite_link: string | null;
  joined_at: string;
  risk_score: number;
  event_type: string;
}

export interface RollbackPreviewResponse {
  confirmation_token: string;
  expires_in: number;
  count: number;
  window_minutes: number;
  invite_link: string | null;
  preview: RollbackPreviewItem[];
  note: string;
}

export interface RollbackPayload {
  chat_id: number;
  invite_link?: string | null;
  window_minutes?: number;
  confirmation_token: string;
}

export interface RollbackResult {
  ok: boolean;
  rolled_back: number;
  executions: number;
  execution_ids: number[];
}

export interface DownloadedFile {
  blob: Blob;
  filename: string;
}
