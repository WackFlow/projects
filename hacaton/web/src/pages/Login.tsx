import type { FormEvent } from "react";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  ApiError,
  clearToken,
  getToken,
  loginDemo,
  loginEmail,
  loginMagic,
  registerEmail,
  setToken,
  submitTelegramCode,
} from "../api";
import { BrandMark } from "../components/BrandMark";
import { Shell } from "../components/Shell";
import { formatSeconds, useTelegramDeeplink } from "../hooks/useTelegramDeeplink";
import { useBrandLinks } from "../useBrand";

type AuthTab = "email" | "telegram" | "demo";

export function Login() {
  const navigate = useNavigate();
  const links = useBrandLinks();
  const [searchParams] = useSearchParams();
  const [tab, setTab] = useState<AuthTab>("email");
  const [mode, setMode] = useState<"login" | "register">("login");

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [emailError, setEmailError] = useState("");
  const [emailLoading, setEmailLoading] = useState(false);

  const [code, setCode] = useState("");
  const [codeError, setCodeError] = useState("");
  const [codeLoading, setCodeLoading] = useState(false);
  const [telegramError, setTelegramError] = useState("");

  const [demoError, setDemoError] = useState("");
  const [demoLoading, setDemoLoading] = useState(false);

  const [magicError, setMagicError] = useState("");
  const [magicLoading, setMagicLoading] = useState(false);

  const deeplink = useTelegramDeeplink({
    purpose: "login",
    skipAuth: true,
    onConfirmed: (data) => {
      const sessionToken = data.token ?? null;
      if (sessionToken) {
        setToken(sessionToken);
        navigate("/panel", { replace: true });
      } else {
        setTelegramError("Telegram подтвердил вход, но сервер не вернул токен сессии");
      }
    },
  });

  useEffect(() => {
    const magicToken = searchParams.get("token");
    if (!magicToken) return;
    let cancelled = false;
    setMagicLoading(true);
    setMagicError("");
    loginMagic(magicToken)
      .then((data) => {
        if (cancelled) return;
        setToken(data.token);
        navigate("/panel", { replace: true });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setMagicError(err instanceof Error ? err.message : "Ссылка недействительна или истекла");
      })
      .finally(() => {
        if (!cancelled) setMagicLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [searchParams, navigate]);

  useEffect(() => {
    if (searchParams.get("token")) return;
    if (getToken()) navigate("/panel", { replace: true });
  }, [searchParams, navigate]);

  async function onEmailSubmit(event: FormEvent) {
    event.preventDefault();
    setEmailError("");
    setEmailLoading(true);
    try {
      const response =
        mode === "login"
          ? await loginEmail(email, password)
          : await registerEmail({
              email,
              password,
              name: name.trim() || undefined,
              org_name: orgName.trim() || undefined,
            });
      setToken(response.token);
      navigate("/panel");
    } catch (err) {
      setEmailError(err instanceof Error ? err.message : "Не удалось войти");
    } finally {
      setEmailLoading(false);
    }
  }

  async function onCodeSubmit(event: FormEvent) {
    event.preventDefault();
    setCodeError("");
    if (!/^\d{6}$/.test(code)) {
      setCodeError("Введите ровно 6 цифр из сообщения бота");
      return;
    }
    setCodeLoading(true);
    try {
      const response = await submitTelegramCode(code, true);
      setToken(response.token);
      navigate("/panel");
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setCodeError("Код недействителен или истёк. Получите новый код в @EasyContur_app.");
        } else if (err.status === 429) {
          setCodeError("Слишком много попыток. Подождите немного и попробуйте снова.");
        } else {
          setCodeError(err.message || "Не удалось войти по коду");
        }
      } else {
        setCodeError("Не удалось войти по коду");
      }
    } finally {
      setCodeLoading(false);
    }
  }

  async function onDemo() {
    setDemoError("");
    setDemoLoading(true);
    try {
      const response = await loginDemo();
      setToken(response.token);
      navigate("/panel");
    } catch (err) {
      setDemoError(err instanceof Error ? err.message : "Не удалось открыть демо-режим");
    } finally {
      setDemoLoading(false);
    }
  }

  return (
    <Shell>
      <main className="container auth-wrap">
        <div className="auth-card">
          <div className="incident-top" style={{ marginBottom: 14 }}>
            <div>
              <span className="eyebrow">Вход в {links.brandName}</span>
              <h1 className="mt-12">Панель модерации</h1>
            </div>
            <BrandMark size="lg" decorative />
          </div>
          <p className="muted">
            Email с паролем, вход через @{links.configBot.username} по deep-link или 6-значному
            коду, либо демо без регистрации.
          </p>

          {(magicLoading || magicError) && (
            <div className={magicError ? "banner banner-danger" : "banner"}>
              {magicLoading ? "Входим по одноразовой ссылке..." : magicError}
            </div>
          )}

          <div className="tabs" role="tablist" aria-label="Способы входа">
            <button
              type="button"
              role="tab"
              aria-selected={tab === "email"}
              className={tab === "email" ? "active" : ""}
              onClick={() => setTab("email")}
            >
              Email
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "telegram"}
              className={tab === "telegram" ? "active" : ""}
              onClick={() => setTab("telegram")}
            >
              Telegram
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "demo"}
              className={tab === "demo" ? "active" : ""}
              onClick={() => setTab("demo")}
            >
              Демо
            </button>
          </div>

          {tab === "email" && (
            <form className="auth-section" onSubmit={onEmailSubmit}>
              <div className="tabs" style={{ marginBottom: 16 }}>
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
                      autoComplete="name"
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
                      autoComplete="organization"
                    />
                  </div>
                </>
              )}

              <button
                type="submit"
                className="btn btn-primary"
                disabled={emailLoading}
                style={{ width: "100%" }}
              >
                {emailLoading && <span className="spinner" />}
                {emailLoading ? "Подождите..." : mode === "login" ? "Войти" : "Создать организацию"}
              </button>
              {emailError && <div className="error-text">{emailError}</div>}
              <p className="muted mt-12" style={{ fontSize: 12 }}>
                Telegram можно привязать позже в профиле — это подтверждает владение аккаунтом @
                {links.configBot.username}.
              </p>
            </form>
          )}

          {tab === "telegram" && (
            <div className="auth-section">
              <div>
                <h3 style={{ marginBottom: 6 }}>Вход через @{links.configBot.username}</h3>
                <p className="muted" style={{ fontSize: 13 }}>
                  Нажмите «Войти через Telegram», откройте бота по появившейся ссылке и подтвердите
                  вход. Страница сама дождётся подтверждения.
                </p>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => {
                    setTelegramError("");
                    void deeplink.start();
                  }}
                  disabled={deeplink.phase === "starting" || deeplink.phase === "waiting"}
                  style={{ width: "100%" }}
                >
                  {deeplink.starting && <span className="spinner" />}
                  {deeplink.phase === "waiting"
                    ? "Ожидаем подтверждение..."
                    : deeplink.phase === "starting"
                      ? "Создаём ссылку..."
                      : "Войти через Telegram"}
                </button>

                {deeplink.phase === "waiting" && deeplink.deepLink && (
                  <div className="deeplink-box">
                    <p>
                      Откройте бота @{links.configBot.username}, подтвердите вход по ссылке — после
                      этого мы автоматически перейдём в панель.
                    </p>
                    <a
                      href={deeplink.deepLink}
                      target="_blank"
                      rel="noreferrer"
                      className="btn btn-accent"
                      style={{ width: "100%" }}
                    >
                      Открыть @{links.configBot.username}
                    </a>
                    <div className="timer-line">
                      <span className="pulse-dot" />
                      <span>
                        Ждём подтверждение · осталось {formatSeconds(deeplink.secondsLeft)}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="btn btn-quiet btn-small mt-12"
                      onClick={deeplink.reset}
                    >
                      Отменить и начать заново
                    </button>
                  </div>
                )}

                {(deeplink.error || telegramError) && (
                  <div className="error-text">{telegramError || deeplink.error}</div>
                )}
              </div>

              <div className="auth-divider">Или по 6-значному коду</div>

              <form onSubmit={onCodeSubmit}>
                <p className="muted" style={{ fontSize: 13 }}>
                  Откройте @{links.configBot.username}, отправьте команду <code>/code</code> или
                  нажмите кнопку получения кода, затем введите 6 цифр.
                </p>
                <div className="inline-actions" style={{ marginTop: 0, marginBottom: 12 }}>
                  <a
                    href={links.configBot.url}
                    target="_blank"
                    rel="noreferrer"
                    className="btn btn-ghost btn-small"
                  >
                    Открыть @{links.configBot.username}
                  </a>
                </div>
                <div className="form-row">
                  <label className="field-label" htmlFor="login-code">
                    6-значный код
                  </label>
                  <input
                    id="login-code"
                    type="text"
                    inputMode="numeric"
                    pattern="[0-9]{6}"
                    maxLength={6}
                    className="code-input"
                    value={code}
                    onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
                    placeholder="000000"
                    autoComplete="one-time-code"
                  />
                </div>
                <button
                  type="submit"
                  className="btn btn-accent"
                  disabled={codeLoading || code.length !== 6}
                  style={{ width: "100%" }}
                >
                  {codeLoading && <span className="spinner" />}
                  {codeLoading ? "Проверяем код..." : "Войти по коду"}
                </button>
                {codeError && <div className="error-text">{codeError}</div>}
              </form>
            </div>
          )}

          {tab === "demo" && (
            <div className="auth-section">
              <h3 style={{ marginBottom: 6 }}>Демо без регистрации</h3>
              <p className="muted" style={{ fontSize: 13 }}>
                Быстрый вход в изолированную демо-организацию: можно осмотреть панель, инциденты и
                статистику. Демо не подключает реальные чаты, не выдаёт API-ключи и не меняет ключи
                LLM-провайдера.
              </p>
              <button
                type="button"
                className="btn btn-accent"
                onClick={onDemo}
                disabled={demoLoading}
                style={{ width: "100%" }}
              >
                {demoLoading && <span className="spinner" />}
                {demoLoading ? "Создаём демо..." : "Демо без регистрации"}
              </button>
              {demoError && <div className="error-text">{demoError}</div>}
              <p className="muted mt-12" style={{ fontSize: 12 }}>
                Демо-данные отделены от других организаций. Позже можно выйти и зарегистрировать
                полноценный аккаунт.
              </p>
            </div>
          )}

          <div
            style={{
              marginTop: 20,
              paddingTop: 14,
              borderTop: "1px solid var(--color-line)",
              fontSize: 13,
            }}
          >
            <span className="muted">
              Нужна помощь? Напишите в{" "}
              <a href={links.supportBot.url} target="_blank" rel="noreferrer">
                @{links.supportBot.username}
              </a>
              . Уже вошли?{" "}
              <button
                type="button"
                className="btn btn-quiet btn-small"
                onClick={() => {
                  clearToken();
                  navigate("/");
                }}
              >
                Выйти из аккаунта
              </button>
            </span>
          </div>
        </div>
      </main>
    </Shell>
  );
}
