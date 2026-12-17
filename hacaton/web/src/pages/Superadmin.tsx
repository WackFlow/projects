import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api, clearToken } from "../api";
import { ByokOversight } from "../components/panel/ByokPanel";
import { OutboxPanel } from "../components/panel/OutboxPanel";
import { useConsole } from "../layouts/ConsoleLayout";
import type { SuperadminOverview, SuperadminTicket } from "../panel-types";

interface OrgItem {
  id: number;
  name: string;
  slug: string;
  status: string;
  is_demo: boolean;
  owner_user_id: number | null;
  chats_count: number;
  members_count: number;
  llm_enabled?: boolean;
  llm_key_configured?: boolean;
  incident_retention_days?: number;
  vk_connected?: boolean;
  tgstat_key_configured?: boolean;
  created_at: string;
}

interface RequestItem {
  id: number;
  name: string;
  slug: string;
  owner_user_id: number | null;
  created_at: string;
}

interface SettingsData {
  brand_name: string;
  llm: EffectiveLLM;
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

interface BlacklistItem {
  id: number;
  scope: string;
  org_id: number | null;
  kind: string;
  value: string;
  reason: string;
  created_at: string;
}

type Tab = "overview" | "tickets" | "requests" | "orgs" | "settings" | "llm" | "blacklist";

const TICKET_STATUSES = ["open", "in_progress", "resolved", "closed"];

function ticketStatusClass(status: string): string {
  if (status === "open") return "badge badge-warn";
  if (status === "in_progress") return "badge badge-clay";
  if (status === "resolved") return "badge badge-ok";
  return "badge";
}

export function Superadmin() {
  const { me } = useConsole();
  const navigate = useNavigate();
  const [tab, setTab] = useState<Tab>("overview");
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [overview, setOverview] = useState<SuperadminOverview | null>(null);
  const [tickets, setTickets] = useState<SuperadminTicket[]>([]);
  const [ticketFilter, setTicketFilter] = useState("");
  const [replyDrafts, setReplyDrafts] = useState<Record<number, string>>({});
  const [statusDrafts, setStatusDrafts] = useState<Record<number, string>>({});
  const [requests, setRequests] = useState<RequestItem[]>([]);
  const [requestNotice, setRequestNotice] = useState("");
  const [deciding, setDeciding] = useState<{
    id: number;
    decision: "approve" | "reject";
  } | null>(null);
  const [orgs, setOrgs] = useState<OrgItem[]>([]);
  const [settings, setSettings] = useState<SettingsData | null>(null);
  const [brandName, setBrandName] = useState("");
  const [llmForm, setLlmForm] = useState({
    provider: "",
    base_url: "",
    model: "",
    api_key: "",
    max_tokens: 400,
    timeout_seconds: 15,
    daily_limit: 2000,
    enabled: true,
  });
  const [blacklist, setBlacklist] = useState<BlacklistItem[]>([]);
  const [blKind, setBlKind] = useState("domain");
  const [blValue, setBlValue] = useState("");
  const [blReason, setBlReason] = useState("");

  const isSuperadmin = Boolean(me.user.is_superadmin);

  const flash = useCallback((message: string) => {
    setToast(message);
    window.setTimeout(() => setToast(""), 3000);
  }, []);

  const handleError = useCallback(
    (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login");
        return;
      }
      setError(err instanceof Error ? err.message : "Ошибка запроса");
    },
    [navigate],
  );

  const loadTickets = useCallback(
    async (statusFilter = ticketFilter) => {
      const suffix = statusFilter ? `?status=${encodeURIComponent(statusFilter)}` : "";
      const data = await api<{ items: SuperadminTicket[] }>(
        `/api/panel/superadmin/tickets${suffix}`,
      );
      setTickets(data.items);
      const nextStatuses: Record<number, string> = {};
      for (const ticket of data.items) {
        nextStatuses[ticket.id] = ticket.status;
      }
      setStatusDrafts(nextStatuses);
    },
    [ticketFilter],
  );

  const load = useCallback(async () => {
    try {
      const [overviewData, ticketsData, requestsData, orgsData, settingsData, blacklistData] =
        await Promise.all([
          api<SuperadminOverview>("/api/panel/superadmin/overview"),
          api<{ items: SuperadminTicket[] }>("/api/panel/superadmin/tickets"),
          api<{ items: RequestItem[] }>("/api/panel/superadmin/requests"),
          api<{ items: OrgItem[] }>("/api/panel/superadmin/organizations"),
          api<SettingsData>("/api/panel/superadmin/settings"),
          api<{ items: BlacklistItem[] }>("/api/panel/superadmin/blacklist"),
        ]);
      setOverview(overviewData);
      setTickets(ticketsData.items);
      setStatusDrafts(
        Object.fromEntries(ticketsData.items.map((ticket) => [ticket.id, ticket.status])),
      );
      setRequests(requestsData.items);
      setOrgs(orgsData.items);
      setSettings(settingsData);
      setBrandName(settingsData.brand_name);
      setLlmForm({
        provider: settingsData.llm.provider,
        base_url: settingsData.llm.base_url,
        model: settingsData.llm.model,
        api_key: "",
        max_tokens: settingsData.llm.max_tokens,
        timeout_seconds: settingsData.llm.timeout_seconds,
        daily_limit: settingsData.llm.daily_limit,
        enabled: settingsData.llm.enabled,
      });
      setBlacklist(blacklistData.items);
      setError("");
    } catch (err) {
      handleError(err);
    }
  }, [handleError]);

  useEffect(() => {
    if (!isSuperadmin) return;
    void load();
  }, [isSuperadmin, load]);

  if (!isSuperadmin) {
    return (
      <div className="panel-section" style={{ marginTop: 0 }}>
        <h2>Доступ только для суперадмина</h2>
        <p className="muted">Этот раздел недоступен для текущей роли.</p>
        <Link to="/app/overview" className="btn btn-ghost">
          В обзор
        </Link>
      </div>
    );
  }

  async function decide(orgId: number, decision: "approve" | "reject") {
    if (deciding !== null) return;
    setDeciding({ id: orgId, decision });
    setRequestNotice("");
    setError("");
    try {
      await api(`/api/panel/superadmin/organizations/${orgId}/decision`, {
        method: "POST",
        body: JSON.stringify({ decision }),
      });
      flash(decision === "approve" ? "Организация одобрена" : "Заявка отклонена");
      await load();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login");
        return;
      }
      if (err instanceof ApiError && (err.status === 409 || err.status === 404)) {
        setRequestNotice(
          err.status === 409
            ? `${err.message || "Заявка уже рассмотрена"} — список заявок обновлён.`
            : "Заявка уже неактуальна — список заявок обновлён.",
        );
        flash("Список заявок обновлён");
        await load();
        return;
      }
      handleError(err);
    } finally {
      setDeciding(null);
    }
  }

  async function savePlatformSettings() {
    try {
      await api("/api/panel/superadmin/settings", {
        method: "PUT",
        body: JSON.stringify({ brand_name: brandName }),
      });
      flash("Настройки платформы сохранены");
      await load();
    } catch (err) {
      handleError(err);
    }
  }

  async function savePlatformLlm() {
    try {
      await api("/api/panel/superadmin/llm", {
        method: "PUT",
        body: JSON.stringify({
          provider: llmForm.provider,
          base_url: llmForm.base_url,
          model: llmForm.model,
          api_key: llmForm.api_key || undefined,
          max_tokens: llmForm.max_tokens,
          timeout_seconds: llmForm.timeout_seconds,
          daily_limit: llmForm.daily_limit,
          enabled: llmForm.enabled,
        }),
      });
      flash("LLM платформы сохранён");
      await load();
    } catch (err) {
      handleError(err);
    }
  }

  async function addBlacklist() {
    if (!blValue.trim()) return;
    try {
      await api("/api/panel/superadmin/blacklist", {
        method: "POST",
        body: JSON.stringify({ kind: blKind, value: blValue, reason: blReason }),
      });
      setBlValue("");
      setBlReason("");
      flash("Запись добавлена в глобальный чёрный список");
      await load();
    } catch (err) {
      handleError(err);
    }
  }

  async function removeBlacklist(id: number) {
    try {
      await api(`/api/panel/superadmin/blacklist/${id}`, { method: "DELETE" });
      await load();
    } catch (err) {
      handleError(err);
    }
  }

  async function replyTicket(ticketId: number) {
    const answer = (replyDrafts[ticketId] ?? "").trim();
    if (!answer) {
      setError("Введите ответ на тикет");
      return;
    }
    try {
      await api(`/api/panel/superadmin/tickets/${ticketId}/reply`, {
        method: "POST",
        body: JSON.stringify({
          answer,
          status: statusDrafts[ticketId] || "resolved",
        }),
      });
      setReplyDrafts((prev) => ({ ...prev, [ticketId]: "" }));
      flash(`Ответ по тикету #${ticketId} сохранён`);
      await load();
    } catch (err) {
      handleError(err);
    }
  }

  async function updateTicketStatus(ticketId: number) {
    try {
      const status = statusDrafts[ticketId] || "open";
      await api(`/api/panel/superadmin/tickets/${ticketId}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      });
      flash(`Статус тикета #${ticketId}: ${status}`);
      await load();
    } catch (err) {
      handleError(err);
    }
  }

  async function applyTicketFilter(value: string) {
    setTicketFilter(value);
    try {
      await loadTickets(value);
    } catch (err) {
      handleError(err);
    }
  }

  const tabs: [Tab, string][] = [
    ["overview", "Обзор"],
    ["tickets", `Поддержка (${overview?.tickets.unanswered ?? tickets.length})`],
    ["requests", `Заявки (${requests.length})`],
    ["orgs", "Организации"],
    ["settings", "Платформа"],
    ["llm", "LLM платформы"],
    ["blacklist", "Чёрный список"],
  ];

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Суперадмин</h1>
          <p>
            Обзор платформы, демо-ограничения, тикеты поддержки @EasyConturHelp_bot, организации и
            операционные метрики без доступа к сырым секретам организаций.
          </p>
        </div>
        <div className="inline-actions" style={{ marginTop: 0 }}>
          <button type="button" className="btn btn-ghost btn-small" onClick={() => void load()}>
            Обновить
          </button>
          <Link to="/app/overview" className="btn btn-ghost btn-small">
            В обзор
          </Link>
        </div>
      </div>

      <div className="tab-toolbar" role="tablist" aria-label="Разделы суперадмина">
        {tabs.map(([key, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={tab === key}
            className={tab === key ? "btn btn-primary btn-small" : "btn btn-ghost btn-small"}
            onClick={() => setTab(key)}
          >
            {label}
          </button>
        ))}
      </div>

      {error && <div className="banner banner-danger">{error}</div>}

      {tab === "overview" && overview && (
        <>
          <div className="cards">
            <div className="metric-card">
              <div className="metric-value">{overview.organizations.total}</div>
              <div className="metric-label">организаций</div>
              <div className="metric-note">демо: {overview.organizations.demo}</div>
            </div>
            <div className="metric-card">
              <div className="metric-value">{overview.users_total}</div>
              <div className="metric-label">пользователей</div>
              <div className="metric-note">
                одобрено организаций: {overview.organizations.by_status.approved ?? 0}
              </div>
            </div>
            <div className="metric-card">
              <div className="metric-value">{overview.chats.total}</div>
              <div className="metric-label">чатов / сообществ</div>
              <div className="metric-note">
                {Object.entries(overview.chats.by_platform)
                  .map(([platform, count]) => `${platform}: ${count}`)
                  .join(" · ") || "нет чатов"}
              </div>
            </div>
            <div className="metric-card accent">
              <div className="metric-value">{overview.tickets.unanswered}</div>
              <div className="metric-label">тикетов ждут ответа</div>
              <div className="metric-note">всего тикетов: {overview.tickets.total}</div>
            </div>
          </div>

          <div className="split-2 mt-16">
            <div className="panel-section" style={{ marginTop: 0 }}>
              <h3>Операционные метрики за 7 дней</h3>
              <div className="table-wrap">
                <table className="simple">
                  <tbody>
                    <tr>
                      <td>Сообщений</td>
                      <td>{overview.last_7d.messages}</td>
                    </tr>
                    <tr>
                      <td>Инцидентов (в периоде / всего)</td>
                      <td>
                        {overview.last_7d.incidents} / {overview.incidents.total}
                      </td>
                    </tr>
                    <tr>
                      <td>Вызовов LLM</td>
                      <td>{overview.last_7d.llm_calls}</td>
                    </tr>
                    <tr>
                      <td>Расход LLM (микродоллары)</td>
                      <td>{overview.last_7d.llm_cost_micros}</td>
                    </tr>
                    <tr>
                      <td>Сэкономлено токенов</td>
                      <td>{overview.last_7d.tokens_saved}</td>
                    </tr>
                    <tr>
                      <td>События аудитории</td>
                      <td>
                        {Object.entries(overview.last_7d.audience_events)
                          .map(([type, count]) => `${type}: ${count}`)
                          .join(" · ") || "—"}
                      </td>
                    </tr>
                    <tr>
                      <td>LLM платформы</td>
                      <td>
                        {overview.platform_llm.configured ? "ключ задан" : "ключ не задан"} ·{" "}
                        {overview.platform_llm.model || "модель не задана"}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <div className="panel-section" style={{ marginTop: 0 }}>
              <h3>Демо-ограничения</h3>
              <div className="inline-actions" style={{ marginTop: 0, marginBottom: 10 }}>
                <span className="badge badge-warn">демо-организаций: {overview.demo.count}</span>
                <span className="badge">правовая изоляция включена</span>
              </div>
              <p className="muted" style={{ marginTop: 0 }}>
                {String(overview.demo.restrictions.note ?? "")}
              </p>
              <div className="table-wrap">
                <table className="simple">
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Демо-организация</th>
                      <th>LLM</th>
                      <th>TTL инцидентов</th>
                    </tr>
                  </thead>
                  <tbody>
                    {overview.demo.items.map((org) => (
                      <tr key={org.id}>
                        <td>#{org.id}</td>
                        <td>{org.name}</td>
                        <td>{org.llm_enabled ? "вкл" : "выкл"}</td>
                        <td>{org.incident_retention_days} дн.</td>
                      </tr>
                    ))}
                    {overview.demo.items.length === 0 && (
                      <tr>
                        <td colSpan={4} className="muted">
                          Демо-организаций нет
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          <div className="mt-16">
            <OutboxPanel mode="superadmin" />
          </div>
        </>
      )}

      {tab === "tickets" && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <div className="incident-top" style={{ marginBottom: 12 }}>
            <h2 style={{ margin: 0 }}>Тикеты поддержки @EasyConturHelp_bot</h2>
            <select
              aria-label="Фильтр статуса тикетов"
              value={ticketFilter}
              onChange={(event) => void applyTicketFilter(event.target.value)}
            >
              <option value="">Все статусы</option>
              {TICKET_STATUSES.map((status) => (
                <option key={status} value={status}>
                  {status}
                </option>
              ))}
            </select>
          </div>
          {tickets.length === 0 && <p className="muted">Тикетов нет.</p>}
          {tickets.map((ticket) => (
            <div
              key={ticket.id}
              style={{
                padding: "12px 0",
                borderBottom: "1px solid var(--color-line)",
              }}
            >
              <div className="incident-top">
                <div>
                  <strong>#{ticket.id}</strong> · {ticket.subject}{" "}
                  <span className={ticketStatusClass(ticket.status)}>{ticket.status}</span>
                </div>
                <span className="muted" style={{ fontSize: 12 }}>
                  {ticket.org_name || (ticket.org_id ? "орг" : "без орг.")}
                  {ticket.org_id ? ` #${ticket.org_id}` : ""} ·{" "}
                  {ticket.username ? `@${ticket.username}` : ticket.platform_user_id} ·{" "}
                  {new Date(ticket.created_at).toLocaleString("ru-RU")}
                </span>
              </div>
              <p style={{ margin: "8px 0" }}>{ticket.text}</p>
              {ticket.answer && (
                <p className="muted" style={{ margin: "0 0 8px" }}>
                  Ответ: {ticket.answer}{" "}
                  {ticket.answer_delivered ? "(доставлен)" : "(ожидает доставки в бот)"}
                </p>
              )}
              <div className="inline-actions" style={{ marginTop: 0 }}>
                <select
                  aria-label={`Статус тикета ${ticket.id}`}
                  value={statusDrafts[ticket.id] ?? ticket.status}
                  onChange={(event) =>
                    setStatusDrafts((prev) => ({
                      ...prev,
                      [ticket.id]: event.target.value,
                    }))
                  }
                >
                  {TICKET_STATUSES.map((status) => (
                    <option key={status} value={status}>
                      {status}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  onClick={() => void updateTicketStatus(ticket.id)}
                >
                  Обновить статус
                </button>
              </div>
              <div className="form-grid" style={{ marginTop: 8 }}>
                <div className="full">
                  <label className="field-label" htmlFor={`ticket-reply-${ticket.id}`}>
                    Ответ пользователю (не содержит чужих данных и секретов)
                  </label>
                  <textarea
                    id={`ticket-reply-${ticket.id}`}
                    rows={2}
                    value={replyDrafts[ticket.id] ?? ""}
                    onChange={(event) =>
                      setReplyDrafts((prev) => ({
                        ...prev,
                        [ticket.id]: event.target.value,
                      }))
                    }
                  />
                </div>
              </div>
              <button
                type="button"
                className="btn btn-primary btn-small"
                onClick={() => void replyTicket(ticket.id)}
              >
                Ответить
              </button>
            </div>
          ))}
        </div>
      )}

      {tab === "requests" && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <h2>Заявки на регистрацию</h2>
          {requestNotice && (
            <div className="banner banner-warn" role="status">
              {requestNotice}
            </div>
          )}
          <div className="table-wrap">
            <table className="simple">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Организация</th>
                  <th>Владелец</th>
                  <th>Создана</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {requests.map((item) => (
                  <tr key={item.id}>
                    <td>#{item.id}</td>
                    <td>
                      {item.name} <span className="muted">({item.slug})</span>
                    </td>
                    <td>{item.owner_user_id ?? "—"}</td>
                    <td>{new Date(item.created_at).toLocaleString("ru-RU")}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-primary btn-small"
                        onClick={() => void decide(item.id, "approve")}
                        disabled={deciding !== null}
                      >
                        {deciding?.id === item.id && deciding.decision === "approve"
                          ? "Одобряем..."
                          : "Одобрить"}
                      </button>{" "}
                      <button
                        type="button"
                        className="btn btn-ghost btn-small"
                        onClick={() => void decide(item.id, "reject")}
                        disabled={deciding !== null}
                      >
                        {deciding?.id === item.id && deciding.decision === "reject"
                          ? "Отклоняем..."
                          : "Отклонить"}
                      </button>
                    </td>
                  </tr>
                ))}
                {requests.length === 0 && (
                  <tr>
                    <td colSpan={5} className="muted">
                      Новых заявок нет
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "orgs" && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <h2>Организации</h2>
          <div className="table-wrap">
            <table className="simple">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Название</th>
                  <th>Slug</th>
                  <th>Статус</th>
                  <th>Демо/LLM/TTL</th>
                  <th>Чатов</th>
                  <th>Участников</th>
                  <th>Интеграции (статус)</th>
                  <th>Создана</th>
                </tr>
              </thead>
              <tbody>
                {orgs.map((org) => (
                  <tr key={org.id}>
                    <td>#{org.id}</td>
                    <td>{org.name}</td>
                    <td className="mono">{org.slug}</td>
                    <td>{org.status}</td>
                    <td>
                      {org.is_demo ? "демо" : "боевая"} ·{" "}
                      {org.llm_enabled === false ? "LLM off" : "LLM on"} ·{" "}
                      {org.incident_retention_days ?? 30} дн.
                    </td>
                    <td>{org.chats_count}</td>
                    <td>{org.members_count}</td>
                    <td>
                      LLM-ключ: {org.llm_key_configured ? "да" : "нет"} · VK:{" "}
                      {org.vk_connected ? "да" : "нет"} · TGStat:{" "}
                      {org.tgstat_key_configured ? "да" : "нет"}
                      {!org.is_demo && <ByokOversight orgId={org.id} />}
                    </td>
                    <td>{new Date(org.created_at).toLocaleString("ru-RU")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "settings" && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <h2>Настройки платформы</h2>
          <div className="form-row">
            <label className="field-label" htmlFor="sa-brand">
              Название бренда
            </label>
            <input
              id="sa-brand"
              type="text"
              value={brandName}
              onChange={(event) => setBrandName(event.target.value)}
            />
          </div>
          <div className="banner">
            Одобрение новых организаций обязательно: заявки из регистрации, панели и бота попадают в
            раздел «Заявки» и активируются только после решения суперадмина. Отключить обязательное
            одобрение нельзя.
          </div>
          <div className="inline-actions">
            <button type="button" className="btn btn-primary" onClick={savePlatformSettings}>
              Сохранить
            </button>
          </div>
        </div>
      )}

      {tab === "llm" && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <h2>LLM платформы</h2>
          {settings && (
            <div className="mono" style={{ marginBottom: 12 }}>
              ключ: {settings.llm.api_key_configured ? settings.llm.api_key_masked : "не задан"}
            </div>
          )}
          <div className="form-grid">
            <div>
              <label className="field-label" htmlFor="sa-llm-provider">
                Провайдер
              </label>
              <input
                id="sa-llm-provider"
                type="text"
                value={llmForm.provider}
                onChange={(event) => setLlmForm({ ...llmForm, provider: event.target.value })}
              />
            </div>
            <div>
              <label className="field-label" htmlFor="sa-llm-model">
                Модель
              </label>
              <input
                id="sa-llm-model"
                type="text"
                value={llmForm.model}
                onChange={(event) => setLlmForm({ ...llmForm, model: event.target.value })}
              />
            </div>
            <div className="full">
              <label className="field-label" htmlFor="sa-llm-base-url">
                Base URL
              </label>
              <input
                id="sa-llm-base-url"
                type="url"
                value={llmForm.base_url}
                onChange={(event) => setLlmForm({ ...llmForm, base_url: event.target.value })}
              />
            </div>
            <div>
              <label className="field-label" htmlFor="sa-llm-key">
                API-ключ (только запись, пусто — не менять)
              </label>
              <input
                id="sa-llm-key"
                type="password"
                autoComplete="new-password"
                value={llmForm.api_key}
                onChange={(event) => setLlmForm({ ...llmForm, api_key: event.target.value })}
              />
            </div>
            <div>
              <label className="field-label" htmlFor="sa-llm-max">
                Max tokens
              </label>
              <input
                id="sa-llm-max"
                type="number"
                value={llmForm.max_tokens}
                onChange={(event) =>
                  setLlmForm({ ...llmForm, max_tokens: Number(event.target.value) })
                }
              />
            </div>
            <div>
              <label className="field-label" htmlFor="sa-llm-timeout">
                Таймаут, сек
              </label>
              <input
                id="sa-llm-timeout"
                type="number"
                value={llmForm.timeout_seconds}
                onChange={(event) =>
                  setLlmForm({ ...llmForm, timeout_seconds: Number(event.target.value) })
                }
              />
            </div>
            <div>
              <label className="field-label" htmlFor="sa-llm-limit">
                Лимит вызовов на организацию в сутки
              </label>
              <input
                id="sa-llm-limit"
                type="number"
                value={llmForm.daily_limit}
                onChange={(event) =>
                  setLlmForm({ ...llmForm, daily_limit: Number(event.target.value) })
                }
              />
            </div>
            <div>
              <div className="checkbox-row">
                <label>
                  <input
                    type="checkbox"
                    checked={llmForm.enabled}
                    onChange={(event) => setLlmForm({ ...llmForm, enabled: event.target.checked })}
                  />
                  включён
                </label>
              </div>
            </div>
          </div>
          <div className="inline-actions">
            <button type="button" className="btn btn-primary" onClick={savePlatformLlm}>
              Сохранить
            </button>
          </div>
        </div>
      )}

      {tab === "blacklist" && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <h2>Глобальный чёрный список</h2>
          <div className="tab-toolbar">
            <select
              value={blKind}
              onChange={(event) => setBlKind(event.target.value)}
              className="inline-select"
              aria-label="Тип записи"
            >
              <option value="domain">домен</option>
              <option value="channel">канал</option>
              <option value="invite">инвайт</option>
              <option value="user">пользователь</option>
            </select>
            <input
              type="text"
              placeholder="значение"
              value={blValue}
              onChange={(event) => setBlValue(event.target.value)}
              style={{ maxWidth: 260 }}
            />
            <input
              type="text"
              placeholder="причина"
              value={blReason}
              onChange={(event) => setBlReason(event.target.value)}
              style={{ maxWidth: 260 }}
            />
            <button
              type="button"
              className="btn btn-primary btn-small"
              onClick={() => void addBlacklist()}
            >
              Добавить
            </button>
          </div>
          <div className="table-wrap">
            <table className="simple">
              <thead>
                <tr>
                  <th>Тип</th>
                  <th>Значение</th>
                  <th>Причина</th>
                  <th>Добавлено</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {blacklist.map((item) => (
                  <tr key={item.id}>
                    <td>{item.kind}</td>
                    <td className="mono">{item.value}</td>
                    <td>{item.reason}</td>
                    <td>{new Date(item.created_at).toLocaleString("ru-RU")}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-ghost btn-small"
                        onClick={() => void removeBlacklist(item.id)}
                      >
                        Удалить
                      </button>
                    </td>
                  </tr>
                ))}
                {blacklist.length === 0 && (
                  <tr>
                    <td colSpan={5} className="muted">
                      Список пуст
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {toast && <div className="toast">{toast}</div>}
    </>
  );
}
