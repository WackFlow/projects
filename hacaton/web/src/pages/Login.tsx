import type { FormEvent } from "react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, fetchPublicConfig, type PublicConfig, setToken } from "../api";

interface AuthResponse {
  token: string;
}

export function Login() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");
  const [loading, setLoading] = useState(false);
  const [config, setConfig] = useState<PublicConfig | null>(null);

  useEffect(() => {
    fetchPublicConfig().then(setConfig);
  }, []);

  useEffect(() => {
    const magicToken = searchParams.get("token");
    if (!magicToken) return;
    let cancelled = false;
    setLoading(true);
    setInfo("Входим по одноразовой ссылке...");
    api<AuthResponse>("/api/panel/auth/magic", {
      method: "POST",
      body: JSON.stringify({ token: magicToken }),
    })
      .then((data) => {
        if (cancelled) return;
        setToken(data.token);
        navigate("/panel", { replace: true });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Ссылка недействительна");
        setInfo("");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [searchParams, navigate]);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setInfo("");
    setLoading(true);
    try {
      const response =
        mode === "login"
          ? await api<AuthResponse>("/api/panel/auth/login", {
              method: "POST",
              body: JSON.stringify({ email, password }),
            })
          : await api<AuthResponse>("/api/panel/auth/register", {
              method: "POST",
              body: JSON.stringify({ email, password, name, org_name: orgName }),
            });
      setToken(response.token);
      navigate("/panel");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось войти");
    } finally {
      setLoading(false);
    }
  }

  const brand = config?.brand_name ?? "ChatShield";

  return (
    <>
      <header className="container topbar">
        <Link to="/" className="brand">
          <span className="brand-mark" />
          {brand}
        </Link>
        <nav className="nav">
          <Link to="/">Главная</Link>
          <Link to="/playground">Playground</Link>
        </nav>
      </header>

      <main className="container auth-wrap">
        <form className="glass-card auth-card" onSubmit={onSubmit}>
          <h1 style={{ fontFamily: "Georgia, serif", fontWeight: 500, marginTop: 0 }}>
            Вход в панель
          </h1>
          <p className="muted" style={{ marginTop: 0, fontSize: 14 }}>
            Одноразовая ссылка из Конфигуратора, Telegram Login или email с паролем.
          </p>
          <div className="tabs">
            <button
              type="button"
              className={mode === "login" ? "active" : ""}
              onClick={() => setMode("login")}
            >
              Вход
            </button>
            <button
              type="button"
              className={mode === "register" ? "active" : ""}
              onClick={() => setMode("register")}
            >
              Регистрация
            </button>
          </div>

          <div className="form-row">
            <label className="field-label" htmlFor="login-email">
              Email
            </label>
            <input
              id="login-email"
              type="email"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              autoComplete="email"
            />
          </div>
          <div className="form-row">
            <label className="field-label" htmlFor="login-password">
              Пароль (не короче 8 символов)
            </label>
            <input
              id="login-password"
              type="password"
              required
              minLength={8}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
            />
          </div>

          {mode === "register" && (
            <>
              <div className="form-row">
                <label className="field-label" htmlFor="login-name">
                  Ваше имя
                </label>
                <input
                  id="login-name"
                  type="text"
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                />
              </div>
              <div className="form-row">
                <label className="field-label" htmlFor="login-org">
                  Организация
                </label>
                <input
                  id="login-org"
                  type="text"
                  value={orgName}
                  onChange={(event) => setOrgName(event.target.value)}
                />
              </div>
            </>
          )}

          <button
            type="submit"
            className="btn btn-primary"
            disabled={loading}
            style={{ width: "100%" }}
          >
            {loading ? "Подождите..." : mode === "login" ? "Войти" : "Создать организацию"}
          </button>
          {error && <div className="error-text">{error}</div>}
          {info && <div className="success-text">{info}</div>}

          <div
            style={{
              marginTop: 18,
              paddingTop: 14,
              borderTop: "1px solid var(--line)",
              fontSize: 13,
            }}
          >
            <div className="muted">
              Telegram Login:{" "}
              {config?.config_bot_username ? (
                <a
                  href={`https://t.me/${config.config_bot_username}`}
                  target="_blank"
                  rel="noreferrer"
                >
                  откройте @{config.config_bot_username}
                </a>
              ) : (
                "настройте TELEGRAM_CONFIG_BOT_TOKEN и username в .env"
              )}
              , затем /start — бот пришлёт одноразовую ссылку в панель.
            </div>
          </div>
        </form>
      </main>
    </>
  );
}
