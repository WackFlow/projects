import { useCallback, useEffect, useState } from "react";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { api, clearToken, getToken } from "../api";

interface MeResponse {
  user: { is_superadmin: boolean; name: string };
  brand: string;
}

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
  const navigate = useNavigate();
  const [me, setMe] = useState<MeResponse | null>(null);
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

  const flash = useCallback((message: string) => {
    setToast(message);
    window.setTimeout(() => setToast(""), 3000);
  }, []);

  const handleError = useCallback(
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
    if (!getToken()) return;
    api<MeResponse>("/api/panel/me")
      .then((data) => {
        setMe(data);
        return load();
      })
      .catch(handleError);
  }, [load, handleError]);

  if (!getToken()) return <Navigate to="/login" replace />;
  if (me && !me.user.is_superadmin) {
    return (
      <div className="container auth-wrap">
        <div className="glass-card">
          <h2>Доступ только для суперадмина</h2>
          <Link to="/panel" className="btn btn-ghost">
            В панель
          </Link>
        </div>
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
      <header className="container topbar">
        <Link to="/" className="brand">
          <span className="brand-mark" />
          {me?.brand ?? "ChatShield"} · суперадминка
        </Link>
        <nav className="nav">
          <Link to="/panel">Панель</Link>
          <button
            type="button"
            className="link"
            onClick={() => {
              clearToken();
              navigate("/login");
            }}
          >
            Выйти
          </button>
        </nav>
      </header>
      <div className="container panel-shell">
        <aside className="sidebar">
          <div className="sidebar-head">
            <div className="sidebar-org">Платформа</div>
            <div className="muted" style={{ fontSize: 12 }}>
              {me?.user.name}
            </div>
          </div>
          <nav className="sidebar-nav">
            {tabs.map(([key, label]) => (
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
          {error && <div className="error-text">{error}</div>}
          {tab === "requests" && (
            <>
              <div className="panel-header">
                <h1>Заявки на регистрацию</h1>
              </div>
              <div className="panel-section" style={{ marginTop: 0 }}>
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
                            onClick={() => decide(item.id, "approve")}
                          >
                            Одобрить
                          </button>{" "}
                          <button
                            type="button"
                            className="btn btn-ghost btn-small"
                            onClick={() => decide(item.id, "reject")}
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
            </>
          )}
          {tab === "orgs" && (
            <>
              <div className="panel-header">
                <h1>Организации</h1>
              </div>
              <div className="panel-section" style={{ marginTop: 0 }}>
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
            </>
          )}
          {tab === "settings" && (
            <>
              <div className="panel-header">
                <h1>Настройки платформы</h1>
              </div>
              <div className="panel-section" style={{ marginTop: 0 }}>
                <div className="form-row">
                  <label className="field-label">Название бренда (BRAND_NAME)</label>
                  <input
                    type="text"
                    value={brandName}
                    onChange={(e) => setBrandName(e.target.value)}
                  />
                </div>
                <div className="checkbox-row">
                  <label>
                    <input
                      type="checkbox"
                      checked={approvalRequired}
                      onChange={(e) => setApprovalRequired(e.target.checked)}
                    />
                    Требовать ручное одобрение новых организаций
                  </label>
                </div>
                <div className="incident-actions">
                  <button type="button" className="btn btn-primary" onClick={savePlatformSettings}>
                    Сохранить
                  </button>
                </div>
              </div>
            </>
          )}
          {tab === "llm" && (
            <>
              <div className="panel-header">
                <h1>LLM платформы</h1>
              </div>
              {settings && (
                <div className="panel-section" style={{ marginTop: 0 }}>
                  <div className="mono">
                    ключ:{" "}
                    {settings.llm.api_key_configured ? settings.llm.api_key_masked : "не задан"}
                  </div>
                </div>
              )}
              <div className="panel-section">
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
                    <label className="field-label">Base URL</label>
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
                    />
                  </div>
                  <div>
                    <label className="field-label">Max tokens</label>
                    <input
                      type="number"
                      value={llmForm.max_tokens}
                      onChange={(e) =>
                        setLlmForm({ ...llmForm, max_tokens: Number(e.target.value) })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label">Таймаут, сек</label>
                    <input
                      type="number"
                      value={llmForm.timeout_seconds}
                      onChange={(e) =>
                        setLlmForm({ ...llmForm, timeout_seconds: Number(e.target.value) })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label">Лимит вызовов на организацию в сутки</label>
                    <input
                      type="number"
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
                        включён
                      </label>
                    </div>
                  </div>
                </div>
                <div className="incident-actions">
                  <button type="button" className="btn btn-primary" onClick={savePlatformLlm}>
                    Сохранить
                  </button>
                </div>
              </div>
            </>
          )}
          {tab === "blacklist" && (
            <>
              <div className="panel-header">
                <h1>Глобальный чёрный список</h1>
              </div>
              <div className="panel-section" style={{ marginTop: 0 }}>
                <div className="nav" style={{ marginBottom: 12 }}>
                  <select
                    value={blKind}
                    onChange={(e) => setBlKind(e.target.value)}
                    style={{ width: 150 }}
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
                    onChange={(e) => setBlValue(e.target.value)}
                    style={{ width: 260 }}
                  />
                  <input
                    type="text"
                    placeholder="причина"
                    value={blReason}
                    onChange={(e) => setBlReason(e.target.value)}
                    style={{ width: 260 }}
                  />
                  <button
                    type="button"
                    className="btn btn-primary btn-small"
                    onClick={addBlacklist}
                  >
                    Добавить
                  </button>
                </div>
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
                            onClick={() => removeBlacklist(item.id)}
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
            </>
          )}
        </main>
      </div>
      {toast && <div className="toast">{toast}</div>}
    </>
  );
}
