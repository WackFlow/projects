import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api, clearToken, getToken } from "../api";
import { AccessTab } from "../components/panel/AccessTab";
import { ChatsTab } from "../components/panel/ChatsTab";
import { IncidentsTab } from "../components/panel/IncidentsTab";
import { LlmTab } from "../components/panel/LlmTab";
import { OverviewTab } from "../components/panel/OverviewTab";
import { StatsTab } from "../components/panel/StatsTab";
import { Shell } from "../components/Shell";
import type { MeData, PanelTab } from "../panel-types";

const TABS: { key: PanelTab; label: string }[] = [
  { key: "overview", label: "Обзор" },
  { key: "chats", label: "Чаты и правила" },
  { key: "incidents", label: "Инциденты" },
  { key: "stats", label: "Статистика" },
  { key: "llm", label: "LLM-судья" },
  { key: "access", label: "Доступ · API-ключи" },
];

export function Panel() {
  const navigate = useNavigate();
  const [me, setMe] = useState<MeData | null>(null);
  const [tab, setTab] = useState<PanelTab>("overview");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadMe = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await api<MeData>("/api/panel/me");
      setMe(data);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setError(err instanceof Error ? err.message : "Не удалось загрузить панель");
    } finally {
      setLoading(false);
    }
  }, [navigate]);

  useEffect(() => {
    if (!getToken()) {
      navigate("/login", { replace: true });
      return;
    }
    void loadMe();
  }, [loadMe, navigate]);

  function logout() {
    clearToken();
    navigate("/");
  }

  return (
    <Shell>
      {loading && !me && (
        <div className="container page-head">
          <span className="eyebrow">Панель</span>
          <h1>Загружаем организацию</h1>
          <p>
            <span className="spinner" /> Проверяем сессию и права доступа...
          </p>
        </div>
      )}

      {error && !me && !loading && (
        <div className="container page-head">
          <span className="eyebrow">Панель</span>
          <h1>Не удалось открыть панель</h1>
          <div className="banner banner-danger">
            {error}{" "}
            <button type="button" className="btn btn-ghost btn-small" onClick={() => void loadMe()}>
              Повторить
            </button>
            <button
              type="button"
              className="btn btn-quiet btn-small"
              onClick={() => navigate("/login")}
            >
              Ко входу
            </button>
          </div>
        </div>
      )}

      {me && (
        <div className="container panel-shell">
          <aside className="sidebar">
            <div className="sidebar-head">
              <div className="sidebar-org">{me.org?.name ?? "Без организации"}</div>
              <div className="tag-row mt-12">
                {me.org?.is_demo && <span className="badge badge-clay">демо</span>}
                <span className="badge">{me.role || "роль"}</span>
              </div>
              <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
                {me.user.name || "—"}
                {me.user.email ? ` · ${me.user.email}` : ""}
              </div>
            </div>
            <nav className="sidebar-nav" aria-label="Разделы панели">
              {TABS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  className={tab === item.key ? "active" : ""}
                  onClick={() => setTab(item.key)}
                >
                  {item.label}
                </button>
              ))}
            </nav>
          </aside>

          <main className="panel-main">
            <div className="incident-top" style={{ marginBottom: 12 }}>
              <div className="tag-row">
                <span className="badge">{me.org?.name ?? "Без организации"}</span>
                {me.org?.is_demo && <span className="badge badge-clay">демо</span>}
                <span className="badge">{me.role || "роль"}</span>
              </div>
              <div className="tag-row">
                <Link to="/profile" className="btn btn-ghost btn-small">
                  Профиль
                </Link>
                <Link to="/playground" className="btn btn-ghost btn-small">
                  Playground
                </Link>
                {me.user.is_superadmin && (
                  <Link to="/superadmin" className="btn btn-ghost btn-small">
                    Суперадминка
                  </Link>
                )}
                <button type="button" className="btn btn-quiet btn-small" onClick={logout}>
                  Выйти
                </button>
              </div>
            </div>

            {tab === "overview" && <OverviewTab me={me} onSelectTab={setTab} />}
            {tab === "chats" && <ChatsTab me={me} />}
            {tab === "incidents" && <IncidentsTab />}
            {tab === "stats" && <StatsTab />}
            {tab === "llm" && <LlmTab me={me} />}
            {tab === "access" && <AccessTab me={me} />}
          </main>
        </div>
      )}
    </Shell>
  );
}
