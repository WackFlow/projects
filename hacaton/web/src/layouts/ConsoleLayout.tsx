import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { Link, Navigate, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  ApiError,
  api,
  clearToken,
  fetchOrganizations,
  getToken,
  selectOrganization,
} from "../api";
import { BrandMark } from "../components/BrandMark";
import type { MeData, OrganizationItem } from "../panel-types";
import { useBrandLinks } from "../useBrand";

export interface ConsoleContextValue {
  me: MeData;
  organizations: OrganizationItem[];
  activeOrgId: number | null;
  reloadMe: () => Promise<void>;
  reloadOrganizations: () => Promise<void>;
}

const ConsoleContext = createContext<ConsoleContextValue | null>(null);

export function useConsole(): ConsoleContextValue {
  const value = useContext(ConsoleContext);
  if (!value) {
    throw new Error("useConsole должен использоваться внутри ConsoleLayout");
  }
  return value;
}

const NAV_ITEMS: { to: string; label: string }[] = [
  { to: "/app/overview", label: "Обзор" },
  { to: "/app/chats", label: "Чаты" },
  { to: "/app/incidents", label: "Инциденты" },
  { to: "/app/requests", label: "Заявки" },
  { to: "/app/audience", label: "Аудитория" },
  { to: "/app/analytics", label: "Аналитика" },
  { to: "/app/rules", label: "Правила" },
  { to: "/app/grids", label: "Сетки чатов" },
  { to: "/app/webhooks", label: "Вебхуки" },
  { to: "/app/llm", label: "LLM-судья" },
  { to: "/app/playground", label: "Playground" },
  { to: "/app/settings", label: "Настройки" },
];

export function ConsoleLayout() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const links = useBrandLinks();
  const [me, setMe] = useState<MeData | null>(null);
  const [organizations, setOrganizations] = useState<OrganizationItem[]>([]);
  const [activeOrgId, setActiveOrgId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [orgSwitching, setOrgSwitching] = useState(false);
  const [orgError, setOrgError] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);

  const hasToken = Boolean(getToken());

  const loadAll = useCallback(async () => {
    if (!getToken()) return;
    setLoading(true);
    setError("");
    try {
      const [meData, orgsData] = await Promise.all([
        api<MeData>("/api/panel/me"),
        fetchOrganizations(),
      ]);
      setMe(meData);
      setOrganizations(orgsData.organizations);
      setActiveOrgId(orgsData.active_org_id ?? meData.org?.id ?? null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setError(err instanceof Error ? err.message : "Не удалось загрузить консоль");
    } finally {
      setLoading(false);
    }
  }, [navigate]);

  const reloadMe = useCallback(async () => {
    try {
      const data = await api<MeData>("/api/panel/me");
      setMe(data);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
      }
    }
  }, [navigate]);

  const reloadOrganizations = useCallback(async () => {
    try {
      const data = await fetchOrganizations();
      setOrganizations(data.organizations);
      setActiveOrgId(data.active_org_id ?? null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
      }
    }
  }, [navigate]);

  useEffect(() => {
    if (!getToken()) return;
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    void pathname;
    setMenuOpen(false);
  }, [pathname]);

  if (!hasToken) {
    return <Navigate to="/login" replace />;
  }

  if (loading && !me) {
    return (
      <div className="console-loading">
        <div className="glass-card" style={{ textAlign: "center" }}>
          <BrandMark size="lg" decorative />
          <h2 className="mt-12">Загружаем консоль</h2>
          <p className="muted">
            <span className="spinner" /> Проверяем сессию и организацию...
          </p>
        </div>
      </div>
    );
  }

  if (error && !me) {
    return (
      <div className="console-loading">
        <div className="glass-card">
          <h2>Не удалось открыть консоль</h2>
          <div className="banner banner-danger">{error}</div>
          <div className="inline-actions">
            <button type="button" className="btn btn-primary" onClick={() => void loadAll()}>
              Повторить
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => {
                clearToken();
                navigate("/login");
              }}
            >
              Ко входу
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (!me) return null;

  const activeOrg = organizations.find((org) => org.id === activeOrgId) ?? null;
  const isActiveDemo = Boolean(activeOrg?.is_demo ?? me.org?.is_demo);
  const telegramVerified = Boolean(me.user.telegram_id || me.user.telegram_verified);
  const telegramUsername = me.user.telegram_username || me.user.username || "";

  async function onOrgChange(nextId: number) {
    if (nextId === activeOrgId) return;
    setOrgError("");
    setOrgSwitching(true);
    try {
      const data = await selectOrganization(nextId);
      setOrganizations(data.organizations);
      setActiveOrgId(data.active_org_id ?? nextId);
      navigate("/app/overview");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setOrgError(err instanceof Error ? err.message : "Не удалось переключить организацию");
    } finally {
      setOrgSwitching(false);
    }
  }

  function logout() {
    clearToken();
    navigate("/login", { replace: true });
  }

  const contextValue: ConsoleContextValue = {
    me,
    organizations,
    activeOrgId,
    reloadMe,
    reloadOrganizations,
  };

  return (
    <ConsoleContext.Provider value={contextValue}>
      <div className="console">
        <div className="console-mobile-bar">
          <Link to="/app/overview" className="brand">
            <BrandMark size="sm" decorative />
            <span className="brand-text">{links.brandName}</span>
          </Link>
          <button
            type="button"
            className="nav-toggle"
            onClick={() => setMenuOpen((value) => !value)}
            aria-expanded={menuOpen}
            aria-controls="console-sidebar"
            aria-label="Меню консоли"
          >
            {menuOpen ? "Закрыть" : "Меню"}
          </button>
        </div>

        {menuOpen && (
          <button
            type="button"
            className="console-backdrop"
            aria-label="Закрыть меню"
            onClick={() => setMenuOpen(false)}
          />
        )}

        <aside
          id="console-sidebar"
          className={menuOpen ? "console-sidebar open" : "console-sidebar"}
        >
          <div className="console-brand">
            <Link to="/app/overview" className="brand">
              <BrandMark size="md" decorative />
              <span className="brand-text">{links.brandName}</span>
            </Link>
          </div>

          <div className="console-org">
            <label className="field-label" htmlFor="console-org-select">
              Организация
            </label>
            <select
              id="console-org-select"
              value={activeOrgId ?? ""}
              onChange={(event) => void onOrgChange(Number(event.target.value))}
              disabled={orgSwitching || organizations.length === 0}
            >
              {organizations.length === 0 && (
                <option value="">{me.org?.name ?? "Без организации"}</option>
              )}
              {organizations.map((org) => (
                <option key={org.id} value={org.id}>
                  {org.name}
                </option>
              ))}
            </select>
            <div className="console-org-meta">
              {isActiveDemo && <span className="badge badge-clay org-demo-badge">DEMO</span>}
              <span className="badge">{(activeOrg?.role || me.role || "роль").toUpperCase()}</span>
              {orgSwitching && <span className="spinner" />}
            </div>
            {orgError && <div className="error-text">{orgError}</div>}
          </div>

          <nav className="console-nav" aria-label="Разделы консоли">
            {NAV_ITEMS.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) => (isActive ? "active" : "")}
              >
                {item.label}
              </NavLink>
            ))}
            {me.user.is_superadmin && (
              <NavLink
                to="/app/superadmin"
                className={({ isActive }) => (isActive ? "active" : "")}
              >
                Суперадмин
              </NavLink>
            )}
          </nav>

          <div className="console-sidebar-foot">
            <div className="console-user">
              <strong>{me.user.name || me.user.email || "Пользователь"}</strong>
              {me.user.email && <span className="muted">{me.user.email}</span>}
            </div>
            <div className="console-tg">
              {telegramVerified ? (
                <span className="badge badge-ok">
                  Telegram подтверждён{telegramUsername ? `: @${telegramUsername}` : ""}
                </span>
              ) : (
                <Link to="/app/settings" className="badge badge-warn">
                  Telegram не привязан
                </Link>
              )}
              <Link to="/app/settings" className="console-handle-link">
                Настройки аккаунта
              </Link>
            </div>
            <button type="button" className="btn btn-ghost btn-small" onClick={logout}>
              Выйти
            </button>
          </div>
        </aside>

        <main className="console-main">
          <Outlet />
        </main>
      </div>
    </ConsoleContext.Provider>
  );
}
