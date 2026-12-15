import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api, clearToken } from "../api";
import { useConsole } from "../layouts/ConsoleLayout";

interface OrgItem {
  id: number;
  name: string;
  slug: string;
  status: string;
  owner_user_id: number | null;
  chats_count: number;
  members_count: number;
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
  approval_required: boolean;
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

type Tab = "requests" | "orgs" | "settings" | "llm" | "blacklist";

export function Superadmin() {
  const { me } = useConsole();
  const navigate = useNavigate();
  const [tab, setTab] = useState<Tab>("requests");
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [requests, setRequests] = useState<RequestItem[]>([]);
  const [orgs, setOrgs] = useState<OrgItem[]>([]);
  const [settings, setSettings] = useState<SettingsData | null>(null);
  const [approvalRequired, setApprovalRequired] = useState(false);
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

  const load = useCallback(async () => {
    try {
      const [requestsData, orgsData, settingsData, blacklistData] = await Promise.all([
        api<{ items: RequestItem[] }>("/api/panel/superadmin/requests"),
        api<{ items: OrgItem[] }>("/api/panel/superadmin/organizations"),
        api<SettingsData>("/api/panel/superadmin/settings"),
        api<{ items: BlacklistItem[] }>("/api/panel/superadmin/blacklist"),
      ]);
      setRequests(requestsData.items);
      setOrgs(orgsData.items);
      setSettings(settingsData);
      setApprovalRequired(settingsData.approval_required);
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
    try {
      await api(`/api/panel/superadmin/organizations/${orgId}/decision`, {
        method: "POST",
        body: JSON.stringify({ decision }),
      });
      flash(decision === "approve" ? "Организация одобрена" : "Заявка отклонена");
      await load();
    } catch (err) {
      handleError(err);
    }
  }

  async function savePlatformSettings() {
    try {
      await api("/api/panel/superadmin/settings", {
        method: "PUT",
        body: JSON.stringify({ approval_required: approvalRequired, brand_name: brandName }),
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

  const tabs: [Tab, string][] = [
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
          <p>Заявки, организации, настройки платформы, LLM и глобальный чёрный список.</p>
        </div>
        <Link to="/app/overview" className="btn btn-ghost btn-small">
          В обзор
        </Link>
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

      {error && <div className="error-text">{error}</div>}

      {tab === "requests" && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <h2>Заявки на регистрацию</h2>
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
                      >
                        Одобрить
                      </button>{" "}
                      <button
                        type="button"
                        className="btn btn-ghost btn-small"
                        onClick={() => void decide(item.id, "reject")}
                      >
                        Отклонить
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
                  <th>Чатов</th>
                  <th>Участников</th>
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
                    <td>{org.chats_count}</td>
                    <td>{org.members_count}</td>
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
          <div className="checkbox-row">
            <label>
              <input
                type="checkbox"
                checked={approvalRequired}
                onChange={(event) => setApprovalRequired(event.target.checked)}
              />
              Требовать ручное одобрение новых организаций
            </label>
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
