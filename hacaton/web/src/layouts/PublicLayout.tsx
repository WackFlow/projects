import { useState } from "react";
import { Link, NavLink, Outlet, useNavigate } from "react-router-dom";
import { loginDemo, setToken } from "../api";
import { BrandMark } from "../components/BrandMark";
import { useBrandLinks } from "../useBrand";

export interface PublicLayoutContext {
  openDemo: () => Promise<void>;
  demoLoading: boolean;
}

export function PublicLayout() {
  const navigate = useNavigate();
  const links = useBrandLinks();
  const [demoLoading, setDemoLoading] = useState(false);
  const [demoError, setDemoError] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);

  async function openDemo() {
    setDemoError("");
    setDemoLoading(true);
    try {
      const response = await loginDemo();
      setToken(response.token);
      navigate("/app/overview");
    } catch (err) {
      setDemoError(
        err instanceof Error
          ? err.message
          : "Не удалось открыть демо. Попробуйте войти через /login.",
      );
      navigate("/login");
    } finally {
      setDemoLoading(false);
    }
  }

  return (
    <div className="site">
      <header className="topbar">
        <div className="container topbar-inner">
          <Link to="/" className="brand" aria-label={`${links.brandName} — на главную`}>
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
            <div className="public-nav-actions">
              <Link to="/login" className="nav-link-plain" onClick={() => setMenuOpen(false)}>
                Войти
              </Link>
              <button
                type="button"
                className="btn btn-accent btn-small"
                onClick={() => void openDemo()}
                disabled={demoLoading}
              >
                {demoLoading && <span className="spinner" />}
                {demoLoading ? "Открываем..." : "Открыть демо"}
              </button>
            </div>
          </div>
        </div>
        {demoError && (
          <div className="container">
            <div className="banner banner-danger mt-12" style={{ marginBottom: 0 }}>
              {demoError}
            </div>
          </div>
        )}
      </header>

      <div className="site-main">
        <Outlet context={{ openDemo, demoLoading } satisfies PublicLayoutContext} />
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
