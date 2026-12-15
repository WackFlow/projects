import type { ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import { getToken } from "../api";
import { useBrandLinks } from "../useBrand";
import { BrandMark } from "./BrandMark";

interface ShellProps {
  children: ReactNode;
}

export function Shell({ children }: ShellProps) {
  const links = useBrandLinks();
  const location = useLocation();
  // Пересчитываем наличие токена при смене маршрута, чтобы меню обновлялось после входа/выхода.
  void location.pathname;
  const hasToken = Boolean(getToken());

  return (
    <div className="site">
      <header className="topbar">
        <div className="container topbar-inner">
          <Link to="/" className="brand" aria-label={`${links.brandName} — на главную`}>
            <BrandMark size="md" decorative />
            <span className="brand-text">
              {links.brandName}
              <small>контур модерации</small>
            </span>
          </Link>
          <nav className="nav" aria-label="Основная навигация">
            <NavLink to="/playground" className={({ isActive }) => (isActive ? "active" : "")}>
              Playground
            </NavLink>
            <NavLink to="/panel" className={({ isActive }) => (isActive ? "active" : "")}>
              Панель
            </NavLink>
            {hasToken && (
              <NavLink to="/profile" className={({ isActive }) => (isActive ? "active" : "")}>
                Профиль
              </NavLink>
            )}
            <a className="nav-bot" href={links.moderatorBot.url} target="_blank" rel="noreferrer">
              @{links.moderatorBot.username}
            </a>
            <a className="nav-bot" href={links.configBot.url} target="_blank" rel="noreferrer">
              @{links.configBot.username}
            </a>
            {hasToken ? (
              <NavLink to="/panel" className="nav-cta">
                Открыть панель
              </NavLink>
            ) : (
              <NavLink to="/login" className="nav-cta">
                Войти
              </NavLink>
            )}
          </nav>
        </div>
      </header>

      <div className="site-main">{children}</div>

      <footer className="footer">
        <div className="container">
          <div className="footer-grid">
            <div className="footer-brand">
              <Link to="/" className="brand">
                <BrandMark size="sm" decorative />
                <span>{links.brandName}</span>
              </Link>
              <p>
                Спокойный редакционный подход к модерации чатов: понятные правила, прозрачная
                трассировка L0–L2 и бережное отношение к данным участников.
              </p>
            </div>
            <div className="footer-links">
              <a href={links.moderatorBot.url} target="_blank" rel="noreferrer">
                Модератор @{links.moderatorBot.username}
              </a>
              <a href={links.configBot.url} target="_blank" rel="noreferrer">
                Конфигуратор @{links.configBot.username}
              </a>
              <a href={links.supportBot.url} target="_blank" rel="noreferrer">
                Поддержка @{links.supportBot.username}
              </a>
              <Link to="/playground">Playground</Link>
              <Link to="/panel">Панель</Link>
            </div>
          </div>
          <div className="footer-bottom">
            <span>
              © {new Date().getFullYear()} {links.brandName}
            </span>
            <span>Чистые сообщения не сохраняются в базе · персональные данные маскируются</span>
          </div>
        </div>
      </footer>
    </div>
  );
}
