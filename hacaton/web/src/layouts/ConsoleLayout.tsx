import type { FormEvent } from "react";
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { Link, Navigate, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  ApiError,
  api,
  clearToken,
  fetchOrganizations,
  hasAuthSession,
  logoutPanel,
  requestOrganization,
  selectOrganization,
} from "../api";
import { BrandMark } from "../components/BrandMark";
import { IdentityGate, identityReady } from "../components/IdentityGate";
import { Onboarding } from "../components/panel/Onboarding";
import { maskedTelegram } from "../format";
import { getLang, type Lang, setLang, translate } from "../i18n";
import { scopedModerator, sectionAllowed } from "../panel-access";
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

const NAV_ITEMS: { to: string; label: string; key: string }[] = [
  { to: "/app/overview", label: "Обзор", key: "overview" },
  { to: "/app/chats", label: "Чаты", key: "chats" },
  { to: "/app/incidents", label: "Инциденты", key: "incidents" },
  { to: "/app/requests", label: "Заявки", key: "requests" },
  { to: "/app/audience", label: "Аудитория", key: "audience" },
  { to: "/app/analytics", label: "Аналитика", key: "analytics" },
  { to: "/app/rules", label: "Правила и санкции", key: "rules" },
  { to: "/app/grids", label: "Сетки чатов", key: "grids" },
  { to: "/app/webhooks", label: "Вебхуки", key: "webhooks" },
  { to: "/app/llm", label: "LLM-судья", key: "llm" },
  { to: "/app/playground", label: "Playground", key: "playground" },
  { to: "/app/settings", label: "Настройки", key: "settings" },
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
  const [newOrgOpen, setNewOrgOpen] = useState(false);
  const [newOrgName, setNewOrgName] = useState("");
  const [newOrgError, setNewOrgError] = useState("");
  const [newOrgSubmitting, setNewOrgSubmitting] = useState(false);
  const [lang, setLangState] = useState<Lang>(getLang());

  const toggleLang = useCallback(() => {
    const next: Lang = lang === "ru" ? "en" : "ru";
    setLang(next);
    setLangState(next);
  }, [lang]);

  const hasToken = hasAuthSession();

  const sessionRequest = useRef(0);
  const switching = useRef(false);
  const fetchSession = useCallback(async (expectedId?: number | null) => {
    if (switching.current && expectedId === undefined) return;
    const request = ++sessionRequest.current;
    const meData = await api<MeData>("/api/panel/me");
    if (request !== sessionRequest.current) return;
    if (!identityReady(meData)) {
      setMe(meData);
      setOrganizations([]);
      setActiveOrgId(null);
      return;
    }
    const orgsData = await fetchOrganizations();
    if (request !== sessionRequest.current) return;
    setMe(meData);
    setOrganizations(orgsData.organizations);
    setActiveOrgId(orgsData.active_org_id);
    if (expectedId != null && orgsData.active_org_id !== expectedId) {
      throw new Error("Выбранная организация не подтверждена. Обновите консоль.");
    }
  }, []);

  const loadAll = useCallback(async () => {
    if (!hasAuthSession()) return;
    setLoading(true);
    setError("");
    setOrgError("");
    try {
      await fetchSession();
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
  }, [fetchSession, navigate]);

  const logout = useCallback(() => {
    void logoutPanel().finally(() => {
      clearToken();
      navigate("/login", { replace: true });
    });
  }, [navigate]);

  const refreshOnboarding = useCallback(async () => {
    try {
      await fetchSession();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      throw err;
    }
  }, [fetchSession, navigate]);

  const reloadMe = useCallback(async () => {
    try {
      await fetchSession();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
      }
    }
  }, [fetchSession, navigate]);

  const switchOrganization = useCallback(
    async (nextId: number) => {
      if (switching.current) return;
      const target = organizations.find((org) => org.id === nextId);
      if (!target || (target.status !== "approved" && target.status !== "demo")) {
        throw new Error("Организация ещё не одобрена — переключение недоступно");
      }
      switching.current = true;
      ++sessionRequest.current;
      setOrgSwitching(true);
      setMenuOpen(false);
      try {
        await selectOrganization(nextId);
        await fetchSession(nextId);
        navigate("/app/overview");
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          clearToken();
          navigate("/login", { replace: true });
          return;
        }
        // A failed response does not imply the server kept the previous selection.
        setMe(null);
        setError(err instanceof Error ? err.message : "Не удалось подтвердить организацию");
        throw err;
      } finally {
        switching.current = false;
        setOrgSwitching(false);
      }
    },
    [fetchSession, organizations, navigate],
  );

  useEffect(() => {
    if (!hasAuthSession()) return;
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!hasToken || !me) return;
    const sync = () =>
      void refreshOnboarding().catch(() => {
        // Keep the current session if the background refresh fails offline.
      });
    window.addEventListener("focus", sync);
    return () => window.removeEventListener("focus", sync);
  }, [hasToken, me, refreshOnboarding]);

  const previousPath = useRef(pathname);
  useEffect(() => {
    if (previousPath.current !== pathname && pathname === "/app/settings") void reloadMe();
    previousPath.current = pathname;
    setMenuOpen(false);
  }, [pathname, reloadMe]);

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
  if (!identityReady(me)) {
    return (
      <IdentityGate key={me.user.id} me={me} onRefresh={refreshOnboarding} onLogout={logout} />
    );
  }

  const activeOrg = organizations.find((org) => org.id === activeOrgId) ?? null;
  const currentOrg = activeOrg ?? me.org;
  if (
    activeOrgId !== (me.org?.id ?? null) ||
    (activeOrgId !== null && !activeOrg) ||
    (activeOrg &&
      (activeOrg.status !== me.org?.status ||
        activeOrg.role !== me.role ||
        (activeOrg.panel_rank !== undefined && activeOrg.panel_rank !== me.panel_rank) ||
        (activeOrg.full_access !== undefined && activeOrg.full_access !== me.full_access)))
  ) {
    return (
      <div className="console-loading">
        <button type="button" className="btn btn-primary" onClick={() => void loadAll()}>
          Доступ изменился. Обновить консоль
        </button>
      </div>
    );
  }
  const orgActive = currentOrg?.status === "approved" || currentOrg?.status === "demo";
  const gatedRouteAllowed =
    pathname.startsWith("/app/settings") ||
    (Boolean(me.user.is_superadmin) && pathname.startsWith("/app/superadmin"));
  const approvedAlternatives = organizations.filter(
    (org) => org.id !== currentOrg?.id && (org.status === "approved" || org.status === "demo"),
  );

  if (!orgActive && !gatedRouteAllowed) {
    return (
      <Onboarding
        me={me}
        org={
          currentOrg
            ? {
                id: currentOrg.id,
                name: currentOrg.name,
                status: currentOrg.status,
                is_demo: currentOrg.is_demo,
              }
            : null
        }
        approvedOrganizations={approvedAlternatives}
        onSelectOrganization={switchOrganization}
        onRefresh={refreshOnboarding}
        onLogout={logout}
      />
    );
  }

  const gatedMode = !orgActive;
  const scoped = scopedModerator(me);
  const section = pathname.toLowerCase().replace(/\/+$/, "");
  const routeAllowed =
    NAV_ITEMS.some((item) => item.to === section) ||
    section === "/app/superadmin" ||
    section === "/app";
  if (orgActive && (!routeAllowed || !sectionAllowed(me, section))) {
    return <Navigate to="/app/chats" replace />;
  }
  const isActiveDemo = Boolean(activeOrg?.is_demo ?? me.org?.is_demo);
  const telegramVerified = Boolean(me.user.telegram_id || me.user.telegram_verified);

  async function onOrgChange(nextId: number) {
    if (nextId === activeOrgId) return;
    setOrgError("");
    try {
      await switchOrganization(nextId);
    } catch (err) {
      setOrgError(err instanceof Error ? err.message : "Не удалось переключить организацию");
    }
  }

  async function onCreateOrg(event: FormEvent) {
    event.preventDefault();
    const trimmed = newOrgName.trim();
    if (!trimmed) {
      setNewOrgError("Укажите название организации.");
      return;
    }
    if (trimmed.length > 100) {
      setNewOrgError("Название организации слишком длинное — максимум 100 символов.");
      return;
    }
    setNewOrgError("");
    setNewOrgSubmitting(true);
    switching.current = true;
    ++sessionRequest.current;
    try {
      await requestOrganization(trimmed);
      setNewOrgName("");
      setNewOrgOpen(false);
      try {
        await fetchSession(null);
      } catch (err) {
        setMe(null);
        setError("Заявка отправлена. Обновите консоль для проверки активной организации.");
        throw err;
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      if (err instanceof ApiError && (err.status === 400 || err.status === 422)) {
        setNewOrgError(err.message || "Проверьте название организации и попробуйте снова.");
        return;
      }
      setNewOrgError(err instanceof Error ? err.message : "Не удалось отправить заявку");
    } finally {
      switching.current = false;
      setNewOrgSubmitting(false);
    }
  }

  const contextValue: ConsoleContextValue = {
    me,
    organizations,
    activeOrgId,
    reloadMe,
    reloadOrganizations: reloadMe,
  };

  return (
    <ConsoleContext.Provider value={contextValue}>
      <div className="console">
        <a className="skip-link" href="#app-main">
          {lang === "en" ? "Skip to content" : "К содержимому"}
        </a>
        <div className="console-mobile-bar">
          <Link to="/app/overview" className="brand">
            <BrandMark size="sm" decorative />
            <span className="brand-text">{links.brandName}</span>
          </Link>
          <div className="inline-actions" style={{ marginTop: 0 }}>
            <button
              type="button"
              className="btn btn-quiet btn-small"
              onClick={toggleLang}
              aria-label={translate(lang, "language")}
            >
              {lang.toUpperCase()}
            </button>
            <button
              type="button"
              className="nav-toggle"
              onClick={() => setMenuOpen((value) => !value)}
              aria-expanded={menuOpen}
              aria-controls="console-sidebar"
              aria-label={translate(lang, "menu")}
            >
              {menuOpen ? (lang === "en" ? "Close" : "Закрыть") : translate(lang, "menu")}
            </button>
          </div>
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
              disabled={orgSwitching || newOrgSubmitting || organizations.length === 0}
            >
              {activeOrgId === null && (
                <option value="" disabled>
                  Без организации
                </option>
              )}
              {organizations.map((org) => {
                const selectable = org.status === "approved" || org.status === "demo";
                const suffix =
                  org.status === "pending"
                    ? " — на одобрении"
                    : org.status === "rejected"
                      ? " — отклонена"
                      : "";
                return (
                  <option key={org.id} value={org.id} disabled={!selectable}>
                    {org.name} #{org.id}
                    {suffix}
                  </option>
                );
              })}
            </select>
            <div className="console-org-meta">
              {activeOrg && <span className="badge">#{activeOrg.id}</span>}
              {isActiveDemo && <span className="badge badge-clay org-demo-badge">DEMO</span>}
              {gatedMode && (
                <span
                  className={
                    currentOrg?.status === "rejected" ? "badge badge-danger" : "badge badge-warn"
                  }
                >
                  {currentOrg
                    ? currentOrg.status === "pending"
                      ? "НА ОДОБРЕНИИ"
                      : currentOrg.status === "rejected"
                        ? "ОТКЛОНЕНА"
                        : (currentOrg.status || "НЕТ ДОСТУПА").toUpperCase()
                    : "НЕТ ОРГАНИЗАЦИИ"}
                </span>
              )}
              <span className="badge">
                {me.role === "chat_moderator"
                  ? `Ранг ${me.panel_rank}`
                  : (activeOrg?.role || me.role || "роль").toUpperCase()}
              </span>
              {orgSwitching && <span className="spinner" />}
            </div>
            {orgError && <div className="error-text">{orgError}</div>}
            {!scoped && (
              <button
                type="button"
                className="btn btn-quiet btn-small"
                style={{ marginTop: 8 }}
                onClick={() => {
                  setNewOrgError("");
                  setNewOrgOpen((value) => !value);
                }}
                aria-expanded={newOrgOpen}
                aria-controls="console-new-org-form"
              >
                {newOrgOpen ? "Отмена" : "Новая организация"}
              </button>
            )}
            {!scoped && newOrgOpen && !orgSwitching && (
              <form id="console-new-org-form" className="console-new-org" onSubmit={onCreateOrg}>
                <label className="field-label" htmlFor="console-new-org-name">
                  Название новой организации
                </label>
                <input
                  id="console-new-org-name"
                  type="text"
                  value={newOrgName}
                  onChange={(event) => setNewOrgName(event.target.value)}
                  maxLength={100}
                  required
                  disabled={newOrgSubmitting}
                  placeholder="Например, «Новый проект»"
                />
                <button
                  type="submit"
                  className="btn btn-primary btn-small"
                  disabled={newOrgSubmitting}
                >
                  {newOrgSubmitting && <span className="spinner" />}
                  {newOrgSubmitting ? "Отправляем..." : "Отправить заявку"}
                </button>
                {newOrgError && <div className="error-text">{newOrgError}</div>}
              </form>
            )}
          </div>

          {gatedMode ? (
            <nav className="console-nav" aria-label="Разделы консоли">
              <NavLink to="/app/overview" className={({ isActive }) => (isActive ? "active" : "")}>
                Статус заявки
              </NavLink>
              <NavLink to="/app/settings" className={({ isActive }) => (isActive ? "active" : "")}>
                Настройки и Telegram
              </NavLink>
              {me.user.is_superadmin && (
                <NavLink
                  to="/app/superadmin"
                  className={({ isActive }) => (isActive ? "active" : "")}
                >
                  Суперадмин
                </NavLink>
              )}
            </nav>
          ) : (
            <nav className="console-nav" aria-label="Разделы консоли">
              {NAV_ITEMS.filter(
                (item) => sectionAllowed(me, item.to) && !(scoped && item.key === "settings"),
              ).map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  className={({ isActive }) => (isActive ? "active" : "")}
                >
                  {translate(lang, item.key)}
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
          )}

          <div className="console-sidebar-foot">
            <div className="console-user">
              <strong>{me.user.name || me.user.email || "Пользователь"}</strong>
              {me.user.email && <span className="muted">{me.user.email}</span>}
            </div>
            <div className="console-tg">
              {telegramVerified ? (
                <span className="badge badge-ok">
                  Telegram подтверждён{maskedTelegram(me.user.telegram_id)}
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
            <div className="inline-actions" style={{ marginTop: 8 }}>
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={toggleLang}
                aria-label={translate(lang, "language")}
              >
                {lang === "ru" ? "EN" : "RU"}
              </button>
              <button type="button" className="btn btn-ghost btn-small" onClick={logout}>
                {translate(lang, "logout")}
              </button>
            </div>
          </div>
        </aside>

        <main id="app-main" className="console-main" tabIndex={-1}>
          {!orgSwitching && !newOrgSubmitting && (
            <Outlet
              key={`${me.user.id}:${activeOrgId}:${me.role}:${me.panel_rank}:${me.full_access}`}
            />
          )}
        </main>
      </div>
    </ConsoleContext.Provider>
  );
}
