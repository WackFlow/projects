// Сгенерировано из OpenAPI движка (web/scripts/gen_types.py).
/* eslint-disable */
/* biome-ignore-all lint: автогенерация */

export interface Action {
  type: string;
  message_id?: string | null;
  user_id?: string | null;
  duration_minutes?: number | null;
  text?: string | null;
  permissions?: Record<string, unknown>;
  params?: Record<string, unknown>;
  until_date_minutes?: number | null;
  delete_last_minutes?: number | null;
}

export interface ApiKeyCreate {
  name?: string;
}

export interface BlacklistPayload {
  kind?: string;
  value: string;
  reason?: string;
  scope?: string;
  org_id?: number | null;
}

export interface CallbackInfo {
  id: string;
  data: string;
}

export interface ChatInfo {
  platform?: string;
  external_id: string;
  title?: string | null;
}

export interface ChatLinkCodeRequest {
  telegram_id: number;
}

export interface ChatPatch {
  title?: string | null;
  mode?: string | null;
  log_chat_id?: string | null;
  network_id?: number | null;
  settings?: Record<string, unknown>;
}

export interface ChatSettingsUpdate {
  telegram_id: number;
  platform?: string;
  external_chat_id: string;
  mode?: string | null;
  review_threshold?: number | null;
  block_threshold?: number | null;
  custom_rules_text?: string | null;
  stop_words?: string[] | null;
  response_language?: string | null;
}

export interface CheckRequest {
  text: string;
  urls?: string[];
  chat_id?: string | null;
  platform?: string;
  rules_text?: string;
  stop_words?: string[];
  review_threshold?: number;
  block_threshold?: number;
  use_llm?: boolean;
  org_id?: number | null;
}

export interface CheckResponse {
  verdict: string;
  action: string;
  score: number;
  category?: string | null;
  categories?: string[];
  explanation?: string;
  findings?: Record<string, unknown>[];
  trace?: Record<string, unknown>;
  layers?: string[];
  llm_used?: boolean;
  llm_status?: string | null;
  llm_called?: boolean;
  llm_cached?: boolean;
  llm_skipped?: boolean;
  llm_failed?: boolean;
  llm_failure_reason?: string | null;
  requires_manual_review?: boolean;
  prompt_tokens?: number;
  completion_tokens?: number;
  cost_micros?: number;
  tokens_saved?: number;
  latency_ms?: number;
}

export interface TelegramDeeplinkStartRequest {
  purpose: "login" | "link";
}

export interface TelegramDeeplinkStartResponse {
  token: string;
  deep_link: string;
  expires_in?: number;
  status?: string;
}

export interface TelegramDeeplinkStatusRequest {
  token: string;
}

export interface TelegramDeeplinkStatusResponse {
  status: string;
  token?: string | null;
  linked?: boolean | null;
  expires_in?: number;
}

export interface TelegramCodeRequest {
  code: string;
}

export interface AuthTokenResponse {
  token: string;
  csrf_token?: string;
  user?: Record<string, unknown>;
  org?: Record<string, unknown>;
  linked?: boolean;
}

export interface CommandRequest {
  platform?: string;
  chat: ChatInfo;
  actor: UserInfo;
  command: string;
  args?: string[];
  target?: CommandTarget;
  reason?: string | null;
  quiet?: boolean;
  raw_text?: string;
  meta?: Record<string, unknown>;
}

export interface CommandResult {
  text?: string | null;
  actions?: Action[];
  silent?: boolean;
  error?: string | null;
  ok?: boolean;
}

export interface CommandTarget {
  user_id?: string | null;
  username?: string | null;
  message_id?: string | null;
}

export interface ConfigIncidentsRequest {
  telegram_id: number;
  after_id?: number;
  limit?: number;
}

export interface EnsureChatRequest {
  org_id: number;
  platform: string;
  external_chat_id: string;
  title?: string | null;
}

export interface Event {
  type: "message" | "edit" | "join" | "leave" | "command" | "callback";
  platform?: string;
  chat: ChatInfo;
  user?: UserInfo | null;
  message?: MessageInfo | null;
  callback?: CallbackInfo | null;
  timestamp?: string;
}

export interface EventResponse {
  actions?: Action[];
  verdict?: string;
  action?: string;
  incident_id?: number | null;
  score?: number;
  category?: string | null;
  categories?: string[];
  layer?: string;
  explanation?: string;
  trace?: Record<string, unknown>;
  latency_ms?: number;
  llm_used?: boolean;
  tokens_saved?: number;
}

export interface HealthResponse {
  status?: string;
  brand: string;
  version?: string;
  database?: string;
}

export interface IncidentPatch {
  status: string;
  action?: string | null;
}

export interface IntegrationsPayload {
  vk_group_id?: string | null;
  vk_group_token?: string | null;
  max_bot_token?: string | null;
}

export interface LLMSettingsPayload {
  provider?: string | null;
  base_url?: string | null;
  model?: string | null;
  api_key?: string | null;
  max_tokens?: number | null;
  timeout_seconds?: number | null;
  enabled?: boolean | null;
  daily_limit?: number | null;
  reset?: boolean;
}

export interface LinkChatRequest {
  code: string;
  platform?: string;
  external_chat_id: string;
  title?: string | null;
  actor_telegram_id?: number | null;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface MagicRequest {
  token: string;
}

export interface MessageInfo {
  id?: string | null;
  text?: string;
  urls?: string[];
  reply_to_id?: string | null;
  is_forwarded?: boolean;
  forwarded_from?: string | null;
  author_id?: string | null;
  author_username?: string | null;
  author_name?: string | null;
}

export interface OrgDecision {
  decision: string;
}

export interface PlatformSettingsPayload {
  approval_required?: boolean | null;
  brand_name?: string | null;
}

export interface RegisterRequest {
  email: string;
  password: string;
  name?: string;
  org_name?: string;
}

export interface SupportAppealRequest {
  telegram_id: number;
  username?: string | null;
  incident_id: number;
  text?: string;
}

export interface SupportDeliveredRequest {
  telegram_id: number;
  ticket_ids: number[];
}

export interface SupportTicketRequest {
  telegram_id: number;
  username?: string | null;
  text?: string;
  incident_id?: number | null;
}

export interface TelegramLoginRequest {
  data: Record<string, unknown>;
}

export interface TgUserRequest {
  telegram_id: number;
  username?: string | null;
  name?: string | null;
}

export interface TicketReply {
  answer: string;
}

export interface UserInfo {
  id: string;
  username?: string | null;
  name?: string | null;
  is_admin?: boolean;
  is_bot?: boolean;
}

export interface WebhookCreate {
  url: string;
  secret?: string;
  events?: string[];
}

export interface ApiPaths {
  list_api_keys_api_panel_api_keys_get: "/api/panel/api-keys";
  create_api_key_api_panel_api_keys_post: "/api/panel/api-keys";
  revoke_api_key_api_panel_api_keys__key_id__delete: "/api/panel/api-keys/{key_id}";
  list_audit_api_panel_audit_get: "/api/panel/audit";
  auth_login_api_panel_auth_login_post: "/api/panel/auth/login";
  auth_magic_api_panel_auth_magic_post: "/api/panel/auth/magic";
  auth_panel_link_api_panel_auth_panel_link_post: "/api/panel/auth/panel-link";
  auth_register_api_panel_auth_register_post: "/api/panel/auth/register";
  auth_telegram_api_panel_auth_telegram_post: "/api/panel/auth/telegram";
  list_chats_api_panel_chats_get: "/api/panel/chats";
  get_chat_api_panel_chats__chat_id__get: "/api/panel/chats/{chat_id}";
  patch_chat_api_panel_chats__chat_id__patch: "/api/panel/chats/{chat_id}";
  create_chat_link_code_api_panel_chats__chat_id__link_code_post: "/api/panel/chats/{chat_id}/link-code";
  list_incidents_panel_api_panel_incidents_get: "/api/panel/incidents";
  patch_incident_api_panel_incidents__incident_id__patch: "/api/panel/incidents/{incident_id}";
  get_integrations_api_panel_integrations_get: "/api/panel/integrations";
  put_integrations_api_panel_integrations_put: "/api/panel/integrations";
  get_llm_panel_api_panel_llm_get: "/api/panel/llm";
  put_llm_panel_api_panel_llm_put: "/api/panel/llm";
  me_api_panel_me_get: "/api/panel/me";
  privacy_info_api_panel_privacy_get: "/api/panel/privacy";
  panel_stats_api_panel_stats_get: "/api/panel/stats";
  superadmin_blacklist_api_panel_superadmin_blacklist_get: "/api/panel/superadmin/blacklist";
  add_blacklist_api_panel_superadmin_blacklist_post: "/api/panel/superadmin/blacklist";
  delete_blacklist_api_panel_superadmin_blacklist__entry_id__delete: "/api/panel/superadmin/blacklist/{entry_id}";
  put_superadmin_llm_api_panel_superadmin_llm_put: "/api/panel/superadmin/llm";
  superadmin_orgs_api_panel_superadmin_organizations_get: "/api/panel/superadmin/organizations";
  superadmin_org_decision_api_panel_superadmin_organizations__org_id__decision_post: "/api/panel/superadmin/organizations/{org_id}/decision";
  superadmin_requests_api_panel_superadmin_requests_get: "/api/panel/superadmin/requests";
  superadmin_settings_api_panel_superadmin_settings_get: "/api/panel/superadmin/settings";
  put_superadmin_settings_api_panel_superadmin_settings_put: "/api/panel/superadmin/settings";
  list_tickets_api_panel_tickets_get: "/api/panel/tickets";
  reply_ticket_api_panel_tickets__ticket_id__reply_post: "/api/panel/tickets/{ticket_id}/reply";
  list_webhooks_api_panel_webhooks_get: "/api/panel/webhooks";
  create_webhook_api_panel_webhooks_post: "/api/panel/webhooks";
  delete_webhook_api_panel_webhooks__webhook_id__delete: "/api/panel/webhooks/{webhook_id}";
  public_config_api_public_config_get: "/api/public/config";
  api_check_api_v1_check_post: "/api/v1/check";
  api_ingest_api_v1_ingest_post: "/api/v1/ingest";
  health_health_get: "/health";
  adapter_configs_internal_adapters__platform__get: "/internal/adapters/{platform}";
  internal_ensure_chat_internal_chats_ensure_post: "/internal/chats/ensure";
  internal_commands_internal_commands_post: "/internal/commands";
  config_chat_link_code_internal_config_chat_link_code_post: "/internal/config/chat-link-code";
  config_chat_settings_internal_config_chat_settings_post: "/internal/config/chat-settings";
  config_chats_internal_config_chats_post: "/internal/config/chats";
  config_incidents_internal_config_incidents_post: "/internal/config/incidents";
  config_magic_link_internal_config_magic_link_post: "/internal/config/magic-link";
  config_me_internal_config_me_post: "/internal/config/me";
  config_start_internal_config_start_post: "/internal/config/start";
  internal_events_internal_events_post: "/internal/events";
  internal_events_for_org_internal_events_for_org_post: "/internal/events-for-org";
  internal_link_chat_internal_link_chat_post: "/internal/link-chat";
  support_appeal_internal_support_appeal_post: "/internal/support/appeal";
  support_delivered_internal_support_delivered_post: "/internal/support/delivered";
  support_pending_internal_support_pending_post: "/internal/support/pending";
  support_ticket_internal_support_ticket_post: "/internal/support/ticket";
  support_tickets_internal_support_tickets_post: "/internal/support/tickets";
}
