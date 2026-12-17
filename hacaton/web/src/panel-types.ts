export type PanelTab = "overview" | "chats" | "incidents" | "stats" | "llm" | "access";

export interface OrgInfo {
  id: number;
  name: string;
  slug: string;
  status: string;
  is_demo: boolean;
}

export interface MeData {
  panel_rank?: number;
  full_access?: boolean;
  onboarding_complete: boolean;
  user: {
    id: number;
    email?: string | null;
    email_verified?: boolean;
    name?: string | null;
    telegram_id?: number | null;
    telegram_username?: string | null;
    username?: string | null;
    telegram_verified?: boolean;
    is_superadmin?: boolean;
    totp_enabled?: boolean;
  };
  org: OrgInfo | null;
  role: string;
  brand: string;
  chats_count: number;
  recent_chats?: { id: number; platform: string; title: string | null }[];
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

export interface PunishmentStage {
  strike: number;
  action: string;
  minutes?: number;
}

export interface AdvancedSettings {
  vision_enabled: boolean;
  stt_enabled: boolean;
  stickers_enabled: boolean;
  trust_threshold: number;
  sticker_ttl_days: number;
  delete_types: string[];
  warn_threshold: number;
  warn_action: "mute" | "ban";
  warn_minutes: number;
  night_enabled: boolean;
  night_start: number;
  night_end: number;
  utc_offset: number;
  captcha_enabled: boolean;
  sandbox_minutes: number;
  join_check_enabled: boolean;
  moderation_preset: "custom" | "soft";
  incident_cards_in_group: boolean;
}

export interface PanelChatSettings {
  advanced?: Partial<AdvancedSettings> | null;
  review_threshold: number;
  block_threshold: number;
  enabled_categories: string[] | null;
  custom_rules_text: string | null;
  rules_text: string | null;
  welcome_text: string | null;
  stop_words: string[] | null;
  punishment_matrix: PunishmentStage[] | null;
  link_policy: Record<string, unknown> | null;
  antiraid: Record<string, unknown> | null;
  content_filters?: ContentFiltersSettings | null;
  face_control?: FaceControlSettings | null;
  join_requests?: JoinRequestsSettings | null;
  lols_api_key_configured?: boolean;
  admins?: unknown;
  whitelist?: string[];
  lockdown?: unknown;
}

export interface PanelChat {
  panel_rank?: number;
  shadow_mode?: boolean;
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
  panel_rank?: number;
  full_access?: boolean;
  shadow_mode?: boolean;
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

export interface OrganizationRequestResponse extends OrganizationsResponse {
  org: OrgInfo;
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
  conflict?: boolean;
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

// ---------------- Stage 7: VK, аналитика BYOK, поддержка ----------------

export interface VkIntegrationInfo {
  group_id: string | null;
  token_configured: boolean;
  callback_secret_configured: boolean;
  confirmation_code_configured: boolean;
  callback_url: string;
  connected_chat_id: number | null;
  webhook_connected: boolean;
  linked_peer_ids: string[];
}

export interface IntegrationsResponse {
  virustotal?: { key_configured: boolean };
  vk: VkIntegrationInfo;
  max: {
    token_configured: boolean;
    webhook_url: string;
    webhook_secret_configured: boolean;
    api_base_url: string;
    profile: string;
  };
  notes?: Record<string, string>;
}

export interface IntegrationsPayload {
  virustotal_api_key?: string;
  vk_group_id?: string | null;
  vk_group_title?: string | null;
  vk_group_token?: string | null;
  clear_vk_token?: boolean;
  vk_callback_secret?: string | null;
  clear_vk_callback_secret?: boolean;
  vk_confirmation_code?: string | null;
  clear_vk_confirmation_code?: boolean;
  max_bot_token?: string | null;
  clear_max_token?: boolean;
}

export interface AnalyticsConfigResponse {
  tgstat: {
    key_configured: boolean;
    key_masked: string;
    channel: string | null;
    enabled: boolean;
  };
  vk_stats: {
    group_id: string | null;
    token_configured: boolean;
    enabled: boolean;
    available: boolean;
  };
  manual_fallback: boolean;
  allowed_hosts: string[];
  timeout_seconds: number;
  cache_ttl_seconds: number;
}

export interface AnalyticsOverviewRow {
  day: string;
  messages: number;
  incidents: number;
  llm_calls: number;
  llm_cost_micros: number;
  joins: number;
  leaves: number;
  join_requests: number;
  blocked: number;
  raids: number;
  views: number | null;
  reach: number | null;
  subscribers: number | null;
  mentions: number | null;
  source: string;
}

export interface AnalyticsOverviewResponse {
  days: number;
  rows: AnalyticsOverviewRow[];
  sources: {
    tgstat: {
      configured: boolean;
      key_configured: boolean;
      channel: string | null;
      enabled: boolean;
      status: string;
      cached: boolean;
      mentions_total?: number | null;
    };
    vk: {
      configured: boolean;
      group_id: string | null;
      token_configured: boolean;
      enabled: boolean;
      status: string;
      cached: boolean;
      members?: number | null;
    };
    manual: { rows: number; days: string[] };
    fallback: string;
    external_active: string[];
  };
  join_spikes: string[];
  correlation: {
    join_spike_days: string[];
    antiraid_days: string[];
    correlated_days: string[];
    external_spike_days: string[];
    join_external_correlated_days: string[];
    has_antiraid_signal: boolean;
    note: string;
  };
}

export interface SuperadminTicket {
  id: number;
  org_id: number | null;
  org_name?: string | null;
  chat_id: number | null;
  incident_id: number | null;
  platform: string;
  platform_user_id: string | null;
  username: string | null;
  subject: string;
  text: string;
  status: string;
  answer: string | null;
  answer_delivered: boolean;
  created_at: string;
  answered_at: string | null;
}

export interface OutboxPlatformSummary {
  pending: number;
  in_progress: number;
  completed: number;
  dead: number;
  queue_depth: number;
  oldest_age_seconds: number | null;
  oldest_created_at: string | null;
}

export interface OutboxSummary {
  now: string;
  org_id: number | null;
  pending: number;
  in_progress: number;
  completed: number;
  dead: number;
  queue_depth: number;
  oldest_age_seconds: number | null;
  oldest_created_at: string | null;
  platforms: Record<string, OutboxPlatformSummary>;
}

export interface OutboxDeadItem {
  id: number;
  org_id: number;
  chat_id: string;
  chat_db_id: number;
  platform: string;
  message_id: string | null;
  action_type: string;
  attempts: number;
  max_attempts: number;
  idempotency_key: string;
  verdict: Record<string, unknown>;
  attempt: Record<string, unknown>;
  result: Record<string, unknown>;
  diagnostics: {
    dead_reason?: string;
    last_failure?: Record<string, unknown>;
    [key: string]: unknown;
  };
  ok: boolean;
  created_at: string | null;
  last_attempt_at: string | null;
  completed_at: string | null;
  dead_at: string | null;
  next_attempt_at: string | null;
}

export interface SuperadminOutboxResponse {
  summary: OutboxSummary;
  dead: OutboxDeadItem[];
  dead_total: number;
}

export interface SuperadminOverview {
  outbox?: OutboxSummary;
  organizations: { total: number; by_status: Record<string, number>; demo: number };
  users_total: number;
  chats: { total: number; by_platform: Record<string, number> };
  tickets: { total: number; by_status: Record<string, number>; unanswered: number };
  incidents: { total: number; last_7d: number };
  last_7d: {
    messages: number;
    incidents: number;
    llm_calls: number;
    llm_cost_micros: number;
    tokens_saved: number;
    audience_events: Record<string, number>;
  };
  demo: {
    count: number;
    restrictions: Record<string, unknown>;
    items: {
      id: number;
      name: string;
      slug: string;
      status: string;
      llm_enabled: boolean;
      incident_retention_days: number;
      llm_daily_token_limit: number;
      created_at: string;
    }[];
  };
  platform_llm: { configured: boolean; model: string | null; enabled: boolean };
}

export interface GridChatItem {
  id: number;
  platform: string;
  external_id: string;
  title: string | null;
  mode: string;
  policy_version: number;
  review_threshold: number;
  block_threshold: number;
  enabled_categories: string[];
}

export interface ChatGrid {
  id: number;
  name: string;
  description: string;
  created_at: string | null;
  chats: GridChatItem[];
  chats_count: number;
  modes: string[];
}

export interface GridApplyPolicyPayload {
  mode?: string;
  review_threshold?: number;
  block_threshold?: number;
  enabled_categories?: string[];
  custom_rules_text?: string;
  rules_text?: string;
  welcome_text?: string;
  stop_words?: string[];
}

export interface GridApplyPolicyResponse {
  ok: boolean;
  grid_id: number;
  applied: number;
  fields: string[];
  chat_ids: number[];
  policy_versions: Record<string, number>;
  execution_ids: number[];
}

export interface GridGbanResponse {
  ok: boolean;
  grid_id: number;
  user_id: string;
  blacklist_entry_id: number;
  executions: number;
  execution_ids: number[];
}

export interface GridGunbanResponse {
  ok: boolean;
  grid_id: number;
  user_id: string;
  removed_entries: number;
  executions: number;
  execution_ids: number[];
}

export interface WebhookItem {
  id: number;
  name: string;
  url: string;
  network_id: number | null;
  network_name: string | null;
  events: string[];
  enabled: boolean;
  secret_configured: boolean;
  secret_secondary_configured?: boolean;
  secret_masked: string;
  preset?: string;
  schema_version?: string;
  created_at: string | null;
  deliveries_total?: number;
  deliveries_failed?: number;
}

export interface WebhookDeliveryItem {
  id: number;
  webhook_id: number;
  event: string;
  target_host: string;
  status: string;
  attempts: number;
  max_attempts: number;
  http_status: number | null;
  error: string;
  next_attempt_at: string | null;
  last_attempt_at: string | null;
  delivered_at: string | null;
  created_at: string | null;
  expires_at: string | null;
}
