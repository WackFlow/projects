import { useState } from "react";
import { Link, NavLink, Outlet, useMatch } from "react-router-dom";
import { BrandMark } from "../components/BrandMark";
import { useBrandLinks } from "../useBrand";

export function PublicLayout() {
  const isLogin = useMatch("/login");
  const links = useBrandLinks();
  const [menuOpen, setMenuOpen] = useState(false);

  return (
    <div className="site">
      <header className="topbar">
        <div className="container topbar-inner">
          <Link
            to="/"
            className="brand"
            aria-label={`${links.brandName} — на главную`}
            onClick={() => setMenuOpen(false)}
          >
            <BrandMark size="md" decorative />
            <span className="brand-text">{links.brandName}</span>
          </Link>

          <button
            type="button"
            className="nav-toggle"
            onClick={() => setMenuOpen((value) => !value)}
            aria-expanded={menuOpen}
            aria-controls="public-nav"
            aria-label="Меню навигации"
          >
            Меню
          </button>

          <div id="public-nav" className={menuOpen ? "public-nav-wrap open" : "public-nav-wrap"}>
            <nav className="nav" aria-label="Основная навигация">
              <NavLink
                to="/"
                end
                className={({ isActive }) => (isActive ? "active" : "")}
                onClick={() => setMenuOpen(false)}
              >
                Платформа
              </NavLink>
              <NavLink
                to="/playground"
                className={({ isActive }) => (isActive ? "active" : "")}
                onClick={() => setMenuOpen(false)}
              >
                Playground
              </NavLink>
              <NavLink
                to="/security"
                className={({ isActive }) => (isActive ? "active" : "")}
                onClick={() => setMenuOpen(false)}
              >
                Безопасность
              </NavLink>
              <NavLink
                to="/api"
                className={({ isActive }) => (isActive ? "active" : "")}
                onClick={() => setMenuOpen(false)}
              >
                API
              </NavLink>
            </nav>
            {!isLogin && (
              <Link to="/login" className="nav-link-plain" onClick={() => setMenuOpen(false)}>
                Войти
              </Link>
            )}
          </div>
        </div>
      </header>

      <div className="site-main">
        <Outlet />
      </div>

      <footer className="footer">
        <div className="container">
          <div className="footer-grid">
            <div className="footer-brand">
              <Link to="/" className="brand">
                <BrandMark size="sm" decorative />
                <span>{links.brandName}</span>
              </Link>
              <p>
                Цифровая безопасность сообществ: модерация, защита участников и управляемый доступ к
                данным.
              </p>
            </div>
            <div className="footer-links">
              <Link to="/">Платформа</Link>
              <Link to="/playground">Playground</Link>
              <Link to="/security">Безопасность</Link>
              <Link to="/api">API</Link>
              <a href={links.supportBot.url} target="_blank" rel="noreferrer">
                Поддержка (@{links.supportBot.username})
              </a>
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
