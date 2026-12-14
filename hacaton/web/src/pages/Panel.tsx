import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { ALL_CATEGORIES, api, categoryLabel, clearToken, getToken } from "../api";

type Tab =
  | "overview"
  | "chats"
  | "incidents"
  | "stats"
  | "api"
  | "llm"
  | "integrations"
  | "tickets"
  | "audit"
  | "privacy";

interface MeResponse {
  user: {
    id: number;
    email: string | null;
    name: string;
    telegram_id: number | null;
    is_superadmin: boolean;
  };
  org: { id: number; name: string; slug: string; status: string } | null;
  role: string;
  brand: string;
  chats_count: number;
  public_url: string;
}

interface ChatSettingsData {
  review_threshold: number;
  block_threshold: number;
  enabled_categories: string[];
  custom_rules_text: string;
  rules_text: string;
  welcome_text: string;
  stop_words: string[];
  punishment_matrix: Record<string, unknown>[];
  link_policy: Record<string, unknown>;
  antiraid: Record<string, unknown>;
  admins: string[];
  whitelist: string[];
  lockdown: boolean;
}

interface ChatItem {
  id: number;
  platform: string;
  external_id: string;
  title: string | null;
  mode: string;
  status: string;
  log_chat_id: string | null;
  settings: ChatSettingsData;
}

interface ChatForm {
  title: string;
  mode: string;
  log_chat_id: string;
  review_threshold: number;
  block_threshold: number;
  enabled_categories: string[];
  custom_rules_text: string;
  rules_text: string;
  welcome_text: string;
  stop_words: string;
  punishment_matrix: string;
  link_policy: string;
  antiraid: string;
  admins: string;
  whitelist: string;
  lockdown: boolean;
}

interface FindingItem {
  rule_id: string;
  title: string;
  category: string;
  severity: string;
  score: number;
  detector: string;
  explain?: string;
}

interface IncidentItem {
  id: number;
  chat_id: string;
  platform: string;
  message_id: string | null;
  user_id: string | null;
  username: string | null;
  text: string;
  verdict: string;
  action_taken: string;
  category: string | null;
  categories: string[];
  score: number;
  findings: FindingItem[];
  trace: Record<string, unknown>;
  actions: Record<string, unknown>[];
  source: string;
  status: string;
  created_at: string;
}

interface StatsData {
  days: number;
  messages_total: number;
  incidents_total: number;
  all_time_incidents: number;
  llm_calls: number;
  tokens_saved: number;
  categories: Record<string, number>;
  by_day: Record<string, { messages: number; incidents: number; tokens_saved: number }>;
  top_violators: { user_id: string; username: string | null; incidents: number }[];
  top_active: {
    user_id: string;
    username: string | null;
    messages: number;
    first_seen: string;
    last_seen: string;
  }[];
}

interface ApiKeyItem {
  id: number;
  name: string;
  prefix: string;
  scopes: string[];
  revoked: boolean;
  last_used_at: string | null;
  created_at: string;
}

interface WebhookItem {
  id: number;
  url: string;
  events: string[];
  enabled: boolean;
  created_at: string;
}

interface EffectiveLLM {
  provider: string;
  base_url: string;
  model: string;
  api_key_configured: boolean;
  api_key_masked: string;
  max_tokens: number;
  timeout_seconds: number;
  enabled: boolean;
  daily_limit: number;
}

interface LLMResponse {
  effective: EffectiveLLM;
  has_org_override: boolean;
}

interface IntegrationsData {
  vk: { group_id: string | null; token_configured: boolean };
  max: { token_configured: boolean };
  notes: { vk: string; max: string };
}

interface TicketItem {
  id: number;
  subject: string;
  text: string;
  status: string;
  answer: string | null;
  incident_id: number | null;
  username: string | null;
  platform_user_id: string | null;
  created_at: string;
}

interface AuditItem {
  id: number;
  actor_type: string;
  actor_user_id: number | null;
  action: string;
  details: Record<string, unknown>;
  created_at: string;
}

interface PrivacyResponse {
  title: string;
  items: string[];
}

function chatToForm(chat: ChatItem): ChatForm {
  const st = chat.settings;
  return {
    title: chat.title ?? "",
    mode: chat.mode,
    log_chat_id: chat.log_chat_id ?? "",
    review_threshold: st.review_threshold,
    block_threshold: st.block_threshold,
    enabled_categories: [...(st.enabled_categories ?? [])],
    custom_rules_text: st.custom_rules_text ?? "",
    rules_text: st.rules_text ?? "",
    welcome_text: st.welcome_text ?? "",
    stop_words: (st.stop_words ?? []).join(", "),
    punishment_matrix: JSON.stringify(st.punishment_matrix ?? [], null, 2),
    link_policy: JSON.stringify(st.link_policy ?? {}, null, 2),
    antiraid: JSON.stringify(st.antiraid ?? {}, null, 2),
    admins: (st.admins ?? []).join(", "),
    whitelist: (st.whitelist ?? []).join(", "),
    lockdown: Boolean(st.lockdown),
  };
}

function splitList(value: string): string[] {
  return value
    .split(/[,\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function verdictClass(v: string): string {
  if (v === "allow") return "verdict-badge verdict-allow";
  if (v === "block" || v === "quarantine" || v === "global_ban")
    return "verdict-badge verdict-block";
  return "verdict-badge verdict-review";
}

export function Panel() {
  const navigate = useNavigate();
  const [me, setMe] = useState<MeResponse | null>(null);
  const [tab, setTab] = useState<Tab>("overview");
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [chats, setChats] = useState<ChatItem[]>([]);
  const [selectedChatId, setSelectedChatId] = useState<number | null>(null);
  const [chatForm, setChatForm] = useState<ChatForm | null>(null);
  const [linkInfo, setLinkInfo] = useState<{
    code: string;
    deep_link: string | null;
    command_hint: string;
  } | null>(null);
  const [incidents, setIncidents] = useState<IncidentItem[]>([]);
  const [incidentTotal, setIncidentTotal] = useState(0);
  const [incidentStatus, setIncidentStatus] = useState("");
  const [incidentCategory, setIncidentCategory] = useState("");
  const [stats, setStats] = useState<StatsData | null>(null);
  const [statsDays, setStatsDays] = useState(7);
  const [apiKeys, setApiKeys] = useState<ApiKeyItem[]>([]);
  const [newApiKey, setNewApiKey] = useState("");
  const [keyName, setKeyName] = useState("");
  const [webhooks, setWebhooks] = useState<WebhookItem[]>([]);
  const [hookUrl, setHookUrl] = useState("");
  const [createdHookSecret, setCreatedHookSecret] = useState("");
  const [llm, setLlm] = useState<LLMResponse | null>(null);
  const [llmForm, setLlmForm] = useState({
    provider: "",
    base_url: "",
    model: "",
    api_key: "",
    daily_limit: 2000,
    enabled: true,
  });
  const [integrations, setIntegrations] = useState<IntegrationsData | null>(null);
  const [vkGroupId, setVkGroupId] = useState("");
  const [vkToken, setVkToken] = useState("");
  const [maxToken, setMaxToken] = useState("");
  const [tickets, setTickets] = useState<TicketItem[]>([]);
  const [ticketAnswers, setTicketAnswers] = useState<Record<number, string>>({});
  const [audit, setAudit] = useState<AuditItem[]>([]);
  const [privacy, setPrivacy] = useState<PrivacyResponse | null>(null);

  const flash = useCallback((message: string) => {
    setToast(message);
    window.setTimeout(() => setToast(""), 3000);
  }, []);

  const handleAuthError = useCallback(
    (err: unknown) => {
      if (err instanceof Error && "status" in err && (err as { status: number }).status === 401) {
        clearToken();
        navigate("/login");
        return;
      }
      setError(err instanceof Error ? err.message : "Ошибка запроса");
    },
    [navigate],
  );

  const loadMe = useCallback(async () => {
    try {
      const data = await api<MeResponse>("/api/panel/me");
      setMe(data);
      setError("");
    } catch (err) {
      handleAuthError(err);
    }
  }, [handleAuthError]);

  const loadChats = useCallback(async () => {
    try {
      const data = await api<{ items: ChatItem[] }>("/api/panel/chats");
      setChats(data.items);
      setSelectedChatId((current) => {
        if (current && data.items.some((c) => c.id === current)) return current;
        return data.items[0]?.id ?? null;
      });
    } catch (err) {
      handleAuthError(err);
    }
  }, [handleAuthError]);

  const loadIncidents = useCallback(async () => {
    try {
      const params = new URLSearchParams({ limit: "50" });
      if (incidentStatus) params.set("status", incidentStatus);
      if (incidentCategory) params.set("category", incidentCategory);
      const data = await api<{ items: IncidentItem[]; total: number }>(
        `/api/panel/incidents?${params.toString()}`,
      );
      setIncidents(data.items);
      setIncidentTotal(data.total);
    } catch (err) {
      handleAuthError(err);
    }
  }, [incidentStatus, incidentCategory, handleAuthError]);

  const loadStats = useCallback(async () => {
    try {
      const data = await api<StatsData>(`/api/panel/stats?days=${statsDays}`);
      setStats(data);
    } catch (err) {
      handleAuthError(err);
    }
  }, [statsDays, handleAuthError]);

  const loadApi = useCallback(async () => {
    try {
      const keys = await api<{ items: ApiKeyItem[] }>("/api/panel/api-keys");
      const hooks = await api<{ items: WebhookItem[] }>("/api/panel/webhooks");
      setApiKeys(keys.items);
      setWebhooks(hooks.items);
    } catch (err) {
      handleAuthError(err);
    }
  }, [handleAuthError]);

  const loadLlm = useCallback(async () => {
    try {
      const data = await api<LLMResponse>("/api/panel/llm");
      setLlm(data);
      setLlmForm({
        provider: data.effective.provider,
        base_url: data.effective.base_url,
        model: data.effective.model,
        api_key: "",
        daily_limit: data.effective.daily_limit,
        enabled: data.effective.enabled,
      });
    } catch (err) {
      handleAuthError(err);
    }
  }, [handleAuthError]);

  const loadIntegrations = useCallback(async () => {
    try {
      const data = await api<IntegrationsData>("/api/panel/integrations");
      setIntegrations(data);
      setVkGroupId(data.vk.group_id ?? "");
    } catch (err) {
      handleAuthError(err);
    }
  }, [handleAuthError]);

  const loadTickets = useCallback(async () => {
    try {
      const data = await api<{ items: TicketItem[] }>("/api/panel/tickets");
      setTickets(data.items);
    } catch (err) {
      handleAuthError(err);
    }
  }, [handleAuthError]);

  const loadAudit = useCallback(async () => {
    try {
      const data = await api<{ items: AuditItem[] }>("/api/panel/audit");
      setAudit(data.items);
    } catch (err) {
      handleAuthError(err);
    }
  }, [handleAuthError]);

  const loadPrivacy = useCallback(async () => {
    try {
      setPrivacy(await api<PrivacyResponse>("/api/panel/privacy"));
    } catch (err) {
      handleAuthError(err);
    }
  }, [handleAuthError]);

  useEffect(() => {
    if (!getToken()) return;
    loadMe();
  }, [loadMe]);

  useEffect(() => {
    if (!me) return;
    if (tab === "overview" || tab === "chats") loadChats();
    if (tab === "overview" || tab === "incidents") loadIncidents();
    if (tab === "overview" || tab === "stats") loadStats();
    if (tab === "api") loadApi();
    if (tab === "llm") loadLlm();
    if (tab === "integrations") loadIntegrations();
    if (tab === "tickets") loadTickets();
    if (tab === "audit") loadAudit();
    if (tab === "privacy") loadPrivacy();
  }, [
    tab,
    me,
    loadChats,
    loadIncidents,
    loadStats,
    loadApi,
    loadLlm,
    loadIntegrations,
    loadTickets,
    loadAudit,
    loadPrivacy,
  ]);

  useEffect(() => {
    const chat = chats.find((item) => item.id === selectedChatId);
    if (chat) {
      setChatForm(chatToForm(chat));
      setLinkInfo(null);
    }
  }, [selectedChatId, chats]);

  const selectedChat = useMemo(
    () => chats.find((item) => item.id === selectedChatId) ?? null,
    [chats, selectedChatId],
  );

  if (!getToken()) {
    return <Navigate to="/login" replace />;
  }

  async function saveChat() {
    if (!selectedChat || !chatForm) return;
    try {
      const matrix = JSON.parse(chatForm.punishment_matrix || "[]") as Record<string, unknown>[];
      const linkPolicy = JSON.parse(chatForm.link_policy || "{}") as Record<string, unknown>;
      const antiraid = JSON.parse(chatForm.antiraid || "{}") as Record<string, unknown>;
      await api<ChatItem>(`/api/panel/chats/${selectedChat.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: chatForm.title,
          mode: chatForm.mode,
          log_chat_id: chatForm.log_chat_id || null,
          settings: {
            review_threshold: chatForm.review_threshold,
            block_threshold: chatForm.block_threshold,
            enabled_categories: chatForm.enabled_categories,
            custom_rules_text: chatForm.custom_rules_text,
            rules_text: chatForm.rules_text,
            welcome_text: chatForm.welcome_text,
            stop_words: splitList(chatForm.stop_words),
            punishment_matrix: matrix,
            link_policy: linkPolicy,
            antiraid,
            admins: splitList(chatForm.admins),
            whitelist: splitList(chatForm.whitelist),
            lockdown: chatForm.lockdown,
          },
        }),
      });
      flash("Настройки чата сохранены");
      setError("");
      await loadChats();
    } catch (err) {
      if (err instanceof SyntaxError) {
        setError("Некорректный JSON в матрице наказаний или политиках");
      } else {
        handleAuthError(err);
      }
    }
  }

  async function createLinkCode() {
    if (!selectedChat) return;
    try {
      const data = await api<{ code: string; deep_link: string | null; command_hint: string }>(
        `/api/panel/chats/${selectedChat.id}/link-code`,
        { method: "POST" },
      );
      setLinkInfo(data);
    } catch (err) {
      handleAuthError(err);
    }
  }

  async function patchIncident(id: number, status: string, action?: string) {
    try {
      await api(`/api/panel/incidents/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ status, action: action ?? null }),
      });
      flash("Инцидент обновлён");
      await loadIncidents();
    } catch (err) {
      handleAuthError(err);
    }
  }

  async function createApiKey() {
    try {
      const data = await api<{ api_key: string }>("/api/panel/api-keys", {
        method: "POST",
        body: JSON.stringify({ name: keyName || "Ключ" }),
      });
      setNewApiKey(data.api_key);
      setKeyName("");
      flash("API-ключ создан — сохраните его сейчас, он больше не показывается");
      await loadApi();
    } catch (err) {
      handleAuthError(err);
    }
  }

  async function revokeKey(id: number) {
    try {
      await api(`/api/panel/api-keys/${id}`, { method: "DELETE" });
      await loadApi();
    } catch (err) {
      handleAuthError(err);
    }
  }

  async function createWebhook() {
    try {
      const data = await api<{ secret: string }>("/api/panel/webhooks", {
        method: "POST",
        body: JSON.stringify({ url: hookUrl, events: ["incident"] }),
      });
      setCreatedHookSecret(data.secret);
      setHookUrl("");
      await loadApi();
    } catch (err) {
      handleAuthError(err);
    }
  }

  async function deleteWebhook(id: number) {
    try {
      await api(`/api/panel/webhooks/${id}`, { method: "DELETE" });
      await loadApi();
    } catch (err) {
      handleAuthError(err);
    }
  }

  async function saveLlm(reset = false) {
    try {
      const data = await api<LLMResponse>("/api/panel/llm", {
        method: "PUT",
        body: JSON.stringify(
          reset
            ? { reset: true }
            : {
                provider: llmForm.provider,
                base_url: llmForm.base_url,
                model: llmForm.model,
                api_key: llmForm.api_key || undefined,
                daily_limit: llmForm.daily_limit,
                enabled: llmForm.enabled,
              },
        ),
      });
      setLlm(data);
      setLlmForm((f) => ({ ...f, api_key: "" }));
      flash(reset ? "Переопределения организации сброшены" : "Настройки LLM сохранены");
    } catch (err) {
      handleAuthError(err);
    }
  }

  async function saveIntegrations() {
    try {
      await api("/api/panel/integrations", {
        method: "PUT",
        body: JSON.stringify({
          vk_group_id: vkGroupId || undefined,
          vk_group_token: vkToken || undefined,
          max_bot_token: maxToken || undefined,
        }),
      });
      setVkToken("");
      setMaxToken("");
      flash("Интеграции сохранены");
      await loadIntegrations();
    } catch (err) {
      handleAuthError(err);
    }
  }

  async function replyTicket(id: number) {
    const answer = (ticketAnswers[id] ?? "").trim();
    if (!answer) return;
    try {
      await api(`/api/panel/tickets/${id}/reply`, {
        method: "POST",
        body: JSON.stringify({ answer }),
      });
      setTicketAnswers((prev) => ({ ...prev, [id]: "" }));
      flash("Ответ отправлен (бот Поддержки доставит его пользователю)");
      await loadTickets();
    } catch (err) {
      handleAuthError(err);
    }
  }

  function logout() {
    clearToken();
    navigate("/login");
  }

  const tabLabels: [Tab, string][] = [
    ["overview", "Обзор"],
    ["chats", "Чаты и настройки"],
    ["incidents", "Инциденты"],
    ["stats", "Статистика"],
    ["api", "API и вебхуки"],
    ["llm", "LLM-судья"],
    ["integrations", "VK и Max"],
    ["tickets", "Обращения"],
    ["audit", "Аудит"],
    ["privacy", "Приватность"],
  ];

  return (
    <>
      <header className="container topbar">
        <Link to="/" className="brand">
          <span className="brand-mark" />
          {me?.brand ?? "ChatShield"}
        </Link>
        <nav className="nav">
          <Link to="/playground">Playground</Link>
          {me?.user.is_superadmin && <Link to="/superadmin">Суперадминка</Link>}
          <button className="link" type="button" onClick={logout}>
            Выйти
          </button>
        </nav>
      </header>

      <div className="container panel-shell">
        <aside className="sidebar">
          <div className="sidebar-head">
            <div className="sidebar-org">{me?.org?.name ?? "Панель"}</div>
            <div className="muted" style={{ fontSize: 12 }}>
              роль: {me?.role ?? "—"} · чатов: {me?.chats_count ?? 0}
            </div>
          </div>
          <nav className="sidebar-nav">
            {tabLabels.map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={tab === key ? "active" : ""}
                onClick={() => setTab(key)}
              >
                {label}
              </button>
            ))}
          </nav>
        </aside>

        <main className="panel-main">
          {me?.org?.status === "pending" && (
            <div className="banner">
              Заявка организации ожидает одобрения суперадмина платформы. Чаты можно подключать, но
              включение защиты начнётся после подтверждения.
            </div>
          )}
          {me?.org?.status === "rejected" && (
            <div className="banner">Заявка отклонена суперадмином. Свяжитесь с поддержкой.</div>
          )}
          {error && <div className="error-text">{error}</div>}

          {tab === "overview" && (
            <>
              <div className="panel-header">
                <h1>Обзор</h1>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  onClick={() => loadStats()}
                >
                  Обновить
                </button>
              </div>
              <div className="cards">
                <div className="metric-card">
                  <div className="metric-value">{stats?.messages_total ?? 0}</div>
                  <div className="metric-label">сообщений за {statsDays} дн.</div>
                </div>
                <div className="metric-card">
                  <div className="metric-value">{stats?.incidents_total ?? 0}</div>
                  <div className="metric-label">инцидентов за период</div>
                </div>
                <div className="metric-card">
                  <div className="metric-value">{stats?.tokens_saved ?? 0}</div>
                  <div className="metric-label">токенов LLM сэкономлено</div>
                </div>
                <div className="metric-card">
                  <div className="metric-value">{stats?.llm_calls ?? 0}</div>
                  <div className="metric-label">вызовов LLM-судьи</div>
                </div>
              </div>
              <div className="panel-section">
                <h3>Категории инцидентов</h3>
                {stats && Object.keys(stats.categories).length > 0 ? (
                  <CategoryBars categories={stats.categories} />
                ) : (
                  <div className="muted">Пока нет инцидентов.</div>
                )}
              </div>
              <div className="panel-section">
                <h3>Последние инциденты</h3>
                {incidents.length === 0 && <div className="muted">Инцидентов пока нет.</div>}
                {incidents.slice(0, 5).map((item) => (
                  <div className="incident-card" key={item.id}>
                    <div className="incident-top">
                      <span className={verdictClass(item.verdict)}>
                        {item.verdict} · {item.score}
                      </span>
                      <span className="muted mono">
                        #{item.id} · {new Date(item.created_at).toLocaleString("ru-RU")}
                      </span>
                    </div>
                    <div className="incident-text">{item.text}</div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      {categoryLabel(item.category)} · {item.username ?? item.user_id ?? "—"} ·{" "}
                      действие: {item.action_taken || "—"}
                    </div>
                  </div>
                ))}
              </div>
            </>
          )}

          {tab === "chats" && (
            <>
              <div className="panel-header">
                <h1>Чаты и настройки</h1>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  onClick={() => loadChats()}
                >
                  Обновить
                </button>
              </div>
              {chats.length === 0 && (
                <div className="panel-section">
                  <p className="muted">
                    Чатов пока нет. Подключите чат через бота-конфигуратора или нажмите «Создать код
                    приглашения» после первого появления чата.
                  </p>
                </div>
              )}
              {chats.length > 0 && (
                <div className="chat-grid">
                  <div className="chat-list">
                    {chats.map((chat) => (
                      <button
                        key={chat.id}
                        type="button"
                        className={chat.id === selectedChatId ? "active" : ""}
                        onClick={() => setSelectedChatId(chat.id)}
                      >
                        {chat.title || chat.external_id}
                        <small>
                          {chat.platform} · {chat.mode} · id {chat.external_id}
                        </small>
                      </button>
                    ))}
                  </div>
                  {selectedChat && chatForm && (
                    <div className="panel-section" style={{ marginTop: 0 }}>
                      <h3>{selectedChat.title || selectedChat.external_id}</h3>
                      <div className="form-grid">
                        <div>
                          <label className="field-label">Название</label>
                          <input
                            type="text"
                            value={chatForm.title}
                            onChange={(e) => setChatForm({ ...chatForm, title: e.target.value })}
                          />
                        </div>
                        <div>
                          <label className="field-label">Режим</label>
                          <select
                            value={chatForm.mode}
                            onChange={(e) => setChatForm({ ...chatForm, mode: e.target.value })}
                          >
                            <option value="off">off — выключено</option>
                            <option value="review">review — карантин и ревью</option>
                            <option value="auto">auto — авто-наказания</option>
                          </select>
                        </div>
                        <div>
                          <label className="field-label">Порог review</label>
                          <input
                            type="number"
                            min={0}
                            max={100}
                            value={chatForm.review_threshold}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, review_threshold: Number(e.target.value) })
                            }
                          />
                        </div>
                        <div>
                          <label className="field-label">Порог block</label>
                          <input
                            type="number"
                            min={0}
                            max={100}
                            value={chatForm.block_threshold}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, block_threshold: Number(e.target.value) })
                            }
                          />
                        </div>
                        <div className="full">
                          <label className="field-label">Категории</label>
                          <div className="checkbox-row">
                            {ALL_CATEGORIES.map((cat) => (
                              <label key={cat}>
                                <input
                                  type="checkbox"
                                  checked={chatForm.enabled_categories.includes(cat)}
                                  onChange={(e) => {
                                    const current = new Set(chatForm.enabled_categories);
                                    if (e.target.checked) current.add(cat);
                                    else current.delete(cat);
                                    setChatForm({ ...chatForm, enabled_categories: [...current] });
                                  }}
                                />
                                {categoryLabel(cat)}
                              </label>
                            ))}
                          </div>
                        </div>
                        <div className="full">
                          <label className="field-label">
                            Правила чата обычным текстом (для LLM-судьи)
                          </label>
                          <textarea
                            value={chatForm.custom_rules_text}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, custom_rules_text: e.target.value })
                            }
                            placeholder="Например: не обсуждать политику, не рекламировать другие чаты..."
                          />
                        </div>
                        <div className="full">
                          <label className="field-label">Правила для команды /rules</label>
                          <textarea
                            value={chatForm.rules_text}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, rules_text: e.target.value })
                            }
                          />
                        </div>
                        <div className="full">
                          <label className="field-label">Приветствие (можно {"{name}"})</label>
                          <textarea
                            value={chatForm.welcome_text}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, welcome_text: e.target.value })
                            }
                          />
                        </div>
                        <div className="full">
                          <label className="field-label">Стоп-слова (через запятую)</label>
                          <input
                            type="text"
                            value={chatForm.stop_words}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, stop_words: e.target.value })
                            }
                          />
                        </div>
                        <div>
                          <label className="field-label">Матрица наказаний (JSON)</label>
                          <textarea
                            value={chatForm.punishment_matrix}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, punishment_matrix: e.target.value })
                            }
                            rows={7}
                          />
                        </div>
                        <div>
                          <label className="field-label">Политика ссылок (JSON)</label>
                          <textarea
                            value={chatForm.link_policy}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, link_policy: e.target.value })
                            }
                            rows={3}
                          />
                          <label className="field-label" style={{ marginTop: 8 }}>
                            Анти-рейд (JSON)
                          </label>
                          <textarea
                            value={chatForm.antiraid}
                            onChange={(e) => setChatForm({ ...chatForm, antiraid: e.target.value })}
                            rows={3}
                          />
                        </div>
                        <div>
                          <label className="field-label">Админы бота (id/@username)</label>
                          <input
                            type="text"
                            value={chatForm.admins}
                            onChange={(e) => setChatForm({ ...chatForm, admins: e.target.value })}
                          />
                        </div>
                        <div>
                          <label className="field-label">Белый список (id/@username)</label>
                          <input
                            type="text"
                            value={chatForm.whitelist}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, whitelist: e.target.value })
                            }
                          />
                        </div>
                        <div>
                          <label className="field-label">Чат журнала модерации (id)</label>
                          <input
                            type="text"
                            value={chatForm.log_chat_id}
                            onChange={(e) =>
                              setChatForm({ ...chatForm, log_chat_id: e.target.value })
                            }
                          />
                        </div>
                        <div>
                          <label className="field-label">Режим атаки</label>
                          <div className="checkbox-row">
                            <label>
                              <input
                                type="checkbox"
                                checked={chatForm.lockdown}
                                onChange={(e) =>
                                  setChatForm({ ...chatForm, lockdown: e.target.checked })
                                }
                              />
                              запретить вход новым участникам
                            </label>
                          </div>
                        </div>
                      </div>
                      <div className="incident-actions" style={{ marginTop: 16 }}>
                        <button type="button" className="btn btn-primary" onClick={saveChat}>
                          Сохранить настройки
                        </button>
                        <button type="button" className="btn btn-ghost" onClick={createLinkCode}>
                          Создать код приглашения
                        </button>
                      </div>
                      {linkInfo && (
                        <div className="panel-section" style={{ marginTop: 12 }}>
                          <div>
                            Код: <strong className="mono">{linkInfo.code}</strong> (действует 24
                            часа)
                          </div>
                          <div className="muted" style={{ fontSize: 13 }}>
                            Команда в чате: <code className="mono">{linkInfo.command_hint}</code>
                          </div>
                          {linkInfo.deep_link && (
                            <div style={{ marginTop: 6 }}>
                              <a
                                className="btn btn-accent btn-small"
                                href={linkInfo.deep_link}
                                target="_blank"
                                rel="noreferrer"
                              >
                                Добавить бота в группу
                              </a>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </>
          )}

          {tab === "incidents" && (
            <>
              <div className="panel-header">
                <h1>Инциденты</h1>
                <div className="nav">
                  <select
                    value={incidentStatus}
                    onChange={(e) => setIncidentStatus(e.target.value)}
                    style={{ width: 170 }}
                  >
                    <option value="">все статусы</option>
                    <option value="review">review</option>
                    <option value="approved">approved</option>
                    <option value="rejected">rejected</option>
                    <option value="auto">auto</option>
                  </select>
                  <select
                    value={incidentCategory}
                    onChange={(e) => setIncidentCategory(e.target.value)}
                    style={{ width: 190 }}
                  >
                    <option value="">все категории</option>
                    {ALL_CATEGORIES.map((cat) => (
                      <option key={cat} value={cat}>
                        {categoryLabel(cat)}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="btn btn-ghost btn-small"
                    onClick={() => loadIncidents()}
                  >
                    Обновить
                  </button>
                </div>
              </div>
              <div className="muted" style={{ marginBottom: 10 }}>
                Найдено: {incidentTotal}
              </div>
              {incidents.length === 0 && <div className="panel-section muted">Инцидентов нет.</div>}
              {incidents.map((item) => (
                <div className="incident-card" key={item.id}>
                  <div className="incident-top">
                    <div>
                      <span className={verdictClass(item.verdict)}>{item.verdict}</span>{" "}
                      <strong>{categoryLabel(item.category)}</strong>{" "}
                      <span className="muted">score {item.score}</span>
                    </div>
                    <span className="muted mono">
                      #{item.id} · {item.platform} · чат {item.chat_id} ·{" "}
                      {new Date(item.created_at).toLocaleString("ru-RU")}
                    </span>
                  </div>
                  <div className="incident-text">{item.text}</div>
                  <div className="muted" style={{ fontSize: 12 }}>
                    пользователь: {item.username ?? item.user_id ?? "—"} · источник: {item.source} ·
                    статус: {item.status} · действие: {item.action_taken || "—"}
                  </div>
                  {item.findings.length > 0 && (
                    <div style={{ marginTop: 8 }}>
                      {item.findings.map((finding, index) => (
                        <div
                          className="finding-card"
                          key={`${item.id}-${finding.rule_id}-${index}`}
                        >
                          <strong>{finding.title}</strong>
                          <div className="finding-meta">
                            {finding.rule_id} · {finding.category} · score {finding.score} ·{" "}
                            {finding.detector}
                          </div>
                          {finding.explain && (
                            <div style={{ fontSize: 13, marginTop: 3 }}>{finding.explain}</div>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                  <details style={{ marginTop: 8 }}>
                    <summary className="muted" style={{ cursor: "pointer", fontSize: 12 }}>
                      Трассировка и действия (JSON)
                    </summary>
                    <pre className="json">
                      {JSON.stringify({ trace: item.trace, actions: item.actions }, null, 2)}
                    </pre>
                  </details>
                  {item.status === "review" && (
                    <div className="incident-actions">
                      <button
                        type="button"
                        className="btn btn-ghost btn-small"
                        onClick={() => patchIncident(item.id, "approved", "warn")}
                      >
                        Подтвердить (warn)
                      </button>
                      <button
                        type="button"
                        className="btn btn-accent btn-small"
                        onClick={() => patchIncident(item.id, "approved", "ban")}
                      >
                        Подтвердить и бан
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-small"
                        onClick={() => patchIncident(item.id, "rejected")}
                      >
                        Отклонить
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </>
          )}

          {tab === "stats" && (
            <>
              <div className="panel-header">
                <h1>Статистика</h1>
                <select
                  value={statsDays}
                  onChange={(e) => setStatsDays(Number(e.target.value))}
                  style={{ width: 150 }}
                >
                  <option value={1}>за 1 день</option>
                  <option value={7}>за 7 дней</option>
                  <option value={30}>за 30 дней</option>
                </select>
              </div>
              {stats && (
                <>
                  <div className="cards">
                    <div className="metric-card">
                      <div className="metric-value">{stats.messages_total}</div>
                      <div className="metric-label">сообщений</div>
                    </div>
                    <div className="metric-card">
                      <div className="metric-value">{stats.incidents_total}</div>
                      <div className="metric-label">инцидентов</div>
                    </div>
                    <div className="metric-card">
                      <div className="metric-value">{stats.tokens_saved}</div>
                      <div className="metric-label">токенов сэкономлено</div>
                    </div>
                    <div className="metric-card">
                      <div className="metric-value">{stats.all_time_incidents}</div>
                      <div className="metric-label">инцидентов всего</div>
                    </div>
                  </div>
                  <div className="panel-section">
                    <h3>Инциденты по категориям</h3>
                    <CategoryBars categories={stats.categories} />
                  </div>
                  <div className="split-2">
                    <div className="panel-section">
                      <h3>Топ нарушителей</h3>
                      <table className="simple">
                        <thead>
                          <tr>
                            <th>Пользователь</th>
                            <th>Инцидентов</th>
                          </tr>
                        </thead>
                        <tbody>
                          {stats.top_violators.map((row) => (
                            <tr key={row.user_id}>
                              <td>{row.username ?? row.user_id}</td>
                              <td>{row.incidents}</td>
                            </tr>
                          ))}
                          {stats.top_violators.length === 0 && (
                            <tr>
                              <td colSpan={2} className="muted">
                                Нет данных
                              </td>
                            </tr>
                          )}
                        </tbody>
                      </table>
                    </div>
                    <div className="panel-section">
                      <h3>Активность участников</h3>
                      <table className="simple">
                        <thead>
                          <tr>
                            <th>Пользователь</th>
                            <th>Сообщений</th>
                            <th>Последний раз</th>
                          </tr>
                        </thead>
                        <tbody>
                          {stats.top_active.map((row) => (
                            <tr key={row.user_id}>
                              <td>{row.username ?? row.user_id}</td>
                              <td>{row.messages}</td>
                              <td>{new Date(row.last_seen).toLocaleString("ru-RU")}</td>
                            </tr>
                          ))}
                          {stats.top_active.length === 0 && (
                            <tr>
                              <td colSpan={3} className="muted">
                                Нет данных
                              </td>
                            </tr>
                          )}
                        </tbody>
                      </table>
                    </div>
                  </div>
                  <div className="panel-section">
                    <h3>По дням</h3>
                    <table className="simple">
                      <thead>
                        <tr>
                          <th>День</th>
                          <th>Сообщений</th>
                          <th>Инцидентов</th>
                          <th>Токенов сэкономлено</th>
                        </tr>
                      </thead>
                      <tbody>
                        {Object.entries(stats.by_day)
                          .sort(([a], [b]) => a.localeCompare(b))
                          .map(([day, values]) => (
                            <tr key={day}>
                              <td>{day}</td>
                              <td>{values.messages}</td>
                              <td>{values.incidents}</td>
                              <td>{values.tokens_saved}</td>
                            </tr>
                          ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </>
          )}

          {tab === "api" && (
            <>
              <div className="panel-header">
                <h1>API и вебхуки</h1>
              </div>
              <div className="panel-section">
                <h3>API-ключи</h3>
                <div className="nav" style={{ marginBottom: 12 }}>
                  <input
                    type="text"
                    placeholder="Название ключа"
                    value={keyName}
                    onChange={(e) => setKeyName(e.target.value)}
                    style={{ width: 220 }}
                  />
                  <button
                    type="button"
                    className="btn btn-primary btn-small"
                    onClick={createApiKey}
                  >
                    Создать ключ
                  </button>
                </div>
                {newApiKey && (
                  <div className="panel-section" style={{ marginTop: 0 }}>
                    <div className="success-text">Сохраните ключ — он показывается один раз:</div>
                    <pre className="json">{newApiKey}</pre>
                  </div>
                )}
                <table className="simple">
                  <thead>
                    <tr>
                      <th>Название</th>
                      <th>Префикс</th>
                      <th>Создан</th>
                      <th>Статус</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {apiKeys.map((key) => (
                      <tr key={key.id}>
                        <td>{key.name}</td>
                        <td className="mono">{key.prefix}…</td>
                        <td>{new Date(key.created_at).toLocaleString("ru-RU")}</td>
                        <td>{key.revoked ? "отозван" : "активен"}</td>
                        <td>
                          {!key.revoked && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-small"
                              onClick={() => revokeKey(key.id)}
                            >
                              Отозвать
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                    {apiKeys.length === 0 && (
                      <tr>
                        <td colSpan={5} className="muted">
                          Ключей пока нет
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <div className="panel-section">
                <h3>Вебхуки (HMAC-SHA256)</h3>
                <div className="nav" style={{ marginBottom: 12 }}>
                  <input
                    type="url"
                    placeholder="https://example.com/webhook"
                    value={hookUrl}
                    onChange={(e) => setHookUrl(e.target.value)}
                    style={{ width: 360 }}
                  />
                  <button
                    type="button"
                    className="btn btn-primary btn-small"
                    onClick={createWebhook}
                  >
                    Добавить вебхук
                  </button>
                </div>
                {createdHookSecret && (
                  <div className="panel-section" style={{ marginTop: 0 }}>
                    <div className="success-text">Секрет вебхука (показывается один раз):</div>
                    <pre className="json">{createdHookSecret}</pre>
                  </div>
                )}
                <table className="simple">
                  <thead>
                    <tr>
                      <th>URL</th>
                      <th>События</th>
                      <th>Создан</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {webhooks.map((hook) => (
                      <tr key={hook.id}>
                        <td className="mono">{hook.url}</td>
                        <td>{hook.events.join(", ")}</td>
                        <td>{new Date(hook.created_at).toLocaleString("ru-RU")}</td>
                        <td>
                          <button
                            type="button"
                            className="btn btn-ghost btn-small"
                            onClick={() => deleteWebhook(hook.id)}
                          >
                            Удалить
                          </button>
                        </td>
                      </tr>
                    ))}
                    {webhooks.length === 0 && (
                      <tr>
                        <td colSpan={4} className="muted">
                          Вебхуков нет
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
                <p className="muted" style={{ fontSize: 13 }}>
                  Заголовок <code>X-Signature: sha256=...</code> — HMAC-SHA256 от тела запроса с
                  секретом вебхука.
                </p>
              </div>
            </>
          )}

          {tab === "llm" && (
            <>
              <div className="panel-header">
                <h1>LLM-судья</h1>
              </div>
              {llm && (
                <div className="panel-section" style={{ marginTop: 0 }}>
                  <h3>Действующая конфигурация</h3>
                  <div className="mono" style={{ lineHeight: 1.8 }}>
                    provider: {llm.effective.provider}
                    <br />
                    base_url: {llm.effective.base_url}
                    <br />
                    model: {llm.effective.model}
                    <br />
                    ключ:{" "}
                    {llm.effective.api_key_configured ? llm.effective.api_key_masked : "не задан"}
                    <br />
                    лимит вызовов в сутки: {llm.effective.daily_limit}
                    <br />
                    включён: {llm.effective.enabled ? "да" : "нет"}
                    <br />
                    переопределение организации: {llm.has_org_override ? "есть" : "нет"}
                  </div>
                </div>
              )}
              <div className="panel-section">
                <h3>Переопределение для организации</h3>
                <div className="form-grid">
                  <div>
                    <label className="field-label">Провайдер</label>
                    <input
                      type="text"
                      value={llmForm.provider}
                      onChange={(e) => setLlmForm({ ...llmForm, provider: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="field-label">Модель</label>
                    <input
                      type="text"
                      value={llmForm.model}
                      onChange={(e) => setLlmForm({ ...llmForm, model: e.target.value })}
                    />
                  </div>
                  <div className="full">
                    <label className="field-label">Base URL (OpenAI-совместимый)</label>
                    <input
                      type="url"
                      value={llmForm.base_url}
                      onChange={(e) => setLlmForm({ ...llmForm, base_url: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="field-label">API-ключ (пусто — не менять)</label>
                    <input
                      type="password"
                      value={llmForm.api_key}
                      onChange={(e) => setLlmForm({ ...llmForm, api_key: e.target.value })}
                      placeholder="хранится в БД в зашифрованном виде"
                    />
                  </div>
                  <div>
                    <label className="field-label">Лимит вызовов в сутки</label>
                    <input
                      type="number"
                      min={0}
                      value={llmForm.daily_limit}
                      onChange={(e) =>
                        setLlmForm({ ...llmForm, daily_limit: Number(e.target.value) })
                      }
                    />
                  </div>
                  <div>
                    <div className="checkbox-row">
                      <label>
                        <input
                          type="checkbox"
                          checked={llmForm.enabled}
                          onChange={(e) => setLlmForm({ ...llmForm, enabled: e.target.checked })}
                        />
                        LLM-судья включён
                      </label>
                    </div>
                  </div>
                </div>
                <div className="incident-actions" style={{ marginTop: 14 }}>
                  <button type="button" className="btn btn-primary" onClick={() => saveLlm(false)}>
                    Сохранить
                  </button>
                  <button type="button" className="btn btn-ghost" onClick={() => saveLlm(true)}>
                    Сбросить к настройкам платформы
                  </button>
                </div>
              </div>
            </>
          )}

          {tab === "integrations" && (
            <>
              <div className="panel-header">
                <h1>VK и Max</h1>
              </div>
              {integrations && (
                <div className="panel-section" style={{ marginTop: 0 }}>
                  <div className="split-2">
                    <div>
                      <h3>VK (бот сообщества)</h3>
                      <p className="muted" style={{ fontSize: 13 }}>
                        {integrations.notes.vk}
                      </p>
                      <label className="field-label">ID сообщества (group_id)</label>
                      <input
                        type="text"
                        value={vkGroupId}
                        onChange={(e) => setVkGroupId(e.target.value)}
                        placeholder="123456789"
                      />
                      <label className="field-label" style={{ marginTop: 10 }}>
                        Токен сообщества{" "}
                        {integrations.vk.token_configured ? "(уже сохранён)" : "(не задан)"}
                      </label>
                      <input
                        type="password"
                        value={vkToken}
                        onChange={(e) => setVkToken(e.target.value)}
                        placeholder="vk1.a..."
                      />
                    </div>
                    <div>
                      <h3>Max (бот-API)</h3>
                      <p className="muted" style={{ fontSize: 13 }}>
                        {integrations.notes.max}
                      </p>
                      <label className="field-label">
                        Токен бота Max{" "}
                        {integrations.max.token_configured ? "(уже сохранён)" : "(не задан)"}
                      </label>
                      <input
                        type="password"
                        value={maxToken}
                        onChange={(e) => setMaxToken(e.target.value)}
                      />
                    </div>
                  </div>
                  <div className="incident-actions">
                    <button type="button" className="btn btn-primary" onClick={saveIntegrations}>
                      Сохранить интеграции
                    </button>
                  </div>
                </div>
              )}
            </>
          )}

          {tab === "tickets" && (
            <>
              <div className="panel-header">
                <h1>Обращения и апелляции</h1>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  onClick={() => loadTickets()}
                >
                  Обновить
                </button>
              </div>
              {tickets.length === 0 && <div className="panel-section muted">Обращений нет.</div>}
              {tickets.map((ticket) => (
                <div className="panel-section" key={ticket.id}>
                  <div className="incident-top">
                    <strong>
                      #{ticket.id} · {ticket.subject}
                    </strong>
                    <span className="muted">
                      {ticket.username ?? ticket.platform_user_id ?? "—"} ·{" "}
                      {new Date(ticket.created_at).toLocaleString("ru-RU")} · статус:{" "}
                      {ticket.status}
                    </span>
                  </div>
                  <p>{ticket.text}</p>
                  {ticket.incident_id && (
                    <div className="muted" style={{ fontSize: 12 }}>
                      Привязан к инциденту #{ticket.incident_id}
                    </div>
                  )}
                  {ticket.answer && (
                    <div className="finding-card">
                      <strong>Ответ:</strong> {ticket.answer}
                    </div>
                  )}
                  {ticket.status !== "answered" && (
                    <>
                      <textarea
                        value={ticketAnswers[ticket.id] ?? ""}
                        onChange={(e) =>
                          setTicketAnswers((prev) => ({ ...prev, [ticket.id]: e.target.value }))
                        }
                        placeholder="Ответ пользователю..."
                        rows={3}
                      />
                      <div className="incident-actions">
                        <button
                          type="button"
                          className="btn btn-primary btn-small"
                          onClick={() => replyTicket(ticket.id)}
                        >
                          Отправить ответ
                        </button>
                      </div>
                    </>
                  )}
                </div>
              ))}
            </>
          )}

          {tab === "audit" && (
            <>
              <div className="panel-header">
                <h1>Аудит</h1>
              </div>
              <div className="panel-section" style={{ marginTop: 0 }}>
                <table className="simple">
                  <thead>
                    <tr>
                      <th>Время</th>
                      <th>Кто</th>
                      <th>Действие</th>
                      <th>Детали</th>
                    </tr>
                  </thead>
                  <tbody>
                    {audit.map((row) => (
                      <tr key={row.id}>
                        <td>{new Date(row.created_at).toLocaleString("ru-RU")}</td>
                        <td>
                          {row.actor_type}
                          {row.actor_user_id ? ` #${row.actor_user_id}` : ""}
                        </td>
                        <td className="mono">{row.action}</td>
                        <td className="mono">{JSON.stringify(row.details)}</td>
                      </tr>
                    ))}
                    {audit.length === 0 && (
                      <tr>
                        <td colSpan={4} className="muted">
                          Записей пока нет
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {tab === "privacy" && (
            <>
              <div className="panel-header">
                <h1>{privacy?.title ?? "Что и зачем мы храним"}</h1>
              </div>
              <div className="panel-section" style={{ marginTop: 0 }}>
                <ul>
                  {(privacy?.items ?? []).map((item) => (
                    <li key={item} style={{ marginBottom: 8 }}>
                      {item}
                    </li>
                  ))}
                </ul>
              </div>
            </>
          )}
        </main>
      </div>
      {toast && <div className="toast">{toast}</div>}
    </>
  );
}

function CategoryBars({ categories }: { categories: Record<string, number> }) {
  const entries = Object.entries(categories).sort(([, a], [, b]) => b - a);
  const max = Math.max(1, ...entries.map(([, value]) => value));
  if (entries.length === 0) return <div className="muted">Нет данных.</div>;
  return (
    <div className="cat-bars">
      {entries.map(([name, value]) => (
        <div className="cat-bar-row" key={name}>
          <span>{categoryLabel(name)}</span>
          <div className="cat-bar-track">
            <div
              className="cat-bar-fill"
              style={{ width: `${Math.round((value / max) * 100)}%` }}
            />
          </div>
          <span style={{ textAlign: "right" }}>{value}</span>
        </div>
      ))}
    </div>
  );
}
