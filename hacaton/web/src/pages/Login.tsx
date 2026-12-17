import type { FormEvent } from "react";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  ApiError,
  api,
  hasAuthSession,
  loginEmail,
  loginMagic,
  registerEmail,
  setToken,
  submitTelegramCode,
} from "../api";
import { BrandMark } from "../components/BrandMark";
import { EmailOtp } from "../components/EmailOtp";
import { formatSeconds, useTelegramDeeplink } from "../hooks/useTelegramDeeplink";
import { useBrandLinks } from "../useBrand";

type AuthTab = "email" | "telegram";

export function Login() {
  const navigate = useNavigate();
  const links = useBrandLinks();
  const [searchParams] = useSearchParams();
  const [tab, setTab] = useState<AuthTab>("email");
  const [mode, setMode] = useState<"login" | "register">("login");
  const [recovering, setRecovering] = useState(false);
  const [passwordChanged, setPasswordChanged] = useState(false);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [name, setName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [emailError, setEmailError] = useState("");
  const [emailLoading, setEmailLoading] = useState(false);

  const [code, setCode] = useState("");
  const [codeError, setCodeError] = useState("");
  const [codeLoading, setCodeLoading] = useState(false);
  const [telegramError, setTelegramError] = useState("");

  const [magicError, setMagicError] = useState("");
  const [magicLoading, setMagicLoading] = useState(false);
  const magicRequest = useRef<{ token: string; result: ReturnType<typeof loginMagic> } | null>(
    null,
  );

  const deeplink = useTelegramDeeplink({
    purpose: "login",
    skipAuth: true,
    onConfirmed: (data) => {
      const sessionToken = data.token ?? null;
      if (sessionToken) {
        setToken(sessionToken);
        navigate("/app/overview", { replace: true });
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
    // StrictMode can re-run the effect, but the server consumes the link exactly once.
    if (magicRequest.current?.token !== magicToken) {
      magicRequest.current = { token: magicToken, result: loginMagic(magicToken) };
    }
    magicRequest.current.result
      .then((data) => {
        if (cancelled) return;
        if (!data.token) throw new Error("Не удалось подтвердить вход по ссылке");
        setToken(data.token);
        navigate("/app/settings", { replace: true });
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
    if (searchParams.get("token") || !hasAuthSession()) return;
    let cancelled = false;
    api("/api/panel/me", { skipAuth: true })
      .then(() => {
        if (!cancelled) navigate("/app/overview", { replace: true });
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [searchParams, navigate]);

  async function onEmailSubmit(event: FormEvent) {
    event.preventDefault();
    setEmailError("");
    setEmailLoading(true);
    try {
      const response =
        mode === "login"
          ? await loginEmail(email, password, totpCode.trim() || undefined)
          : await registerEmail({
              email,
              password,
              name: name.trim() || undefined,
              org_name: orgName.trim() || undefined,
            });
      setToken(response.token);
      navigate("/app/overview");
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
      navigate("/app/overview");
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setCodeError(
            `Код недействителен или истёк. Получите новый код в @${links.configBot.username}.`,
          );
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

  return (
    <main className="container auth-wrap auth-wrap-stack">
      <div className="auth-card">
        <div className="incident-top" style={{ marginBottom: 14 }}>
          <div>
            <span className="eyebrow">Вход в {links.brandName}</span>
            <h1 className="mt-12">Вход в консоль</h1>
          </div>
          <BrandMark size="lg" decorative />
        </div>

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
            disabled={codeLoading || deeplink.starting}
            onClick={() => {
              deeplink.reset();
              setTab("email");
            }}
          >
            Почта и пароль
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "telegram"}
            className={tab === "telegram" ? "active" : ""}
            disabled={emailLoading || recovering}
            onClick={() => setTab("telegram")}
          >
            Через Telegram (@{links.configBot.username})
          </button>
        </div>

        {recovering && (
          <EmailOtp
            email={email}
            onCancel={() => setRecovering(false)}
            onComplete={(address) => {
              setEmail(address);
              setRecovering(false);
              setPasswordChanged(true);
            }}
          />
        )}
        {tab === "email" && !recovering && (
          <form className="auth-section" onSubmit={onEmailSubmit}>
            {passwordChanged && (
              <p role="status" className="success-text">
                Пароль изменён. Войдите с новым паролем.
              </p>
            )}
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
                Пароль (не короче 10 символов)
              </label>
              <input
                id="login-password"
                type="password"
                required
                minLength={10}
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                autoComplete={mode === "login" ? "current-password" : "new-password"}
              />
            </div>
            {mode === "login" && (
              <div className="form-row">
                <label className="field-label" htmlFor="login-totp">
                  Код 2FA (если включён)
                </label>
                <input
                  id="login-totp"
                  type="text"
                  inputMode="numeric"
                  maxLength={6}
                  value={totpCode}
                  onChange={(event) =>
                    setTotpCode(event.target.value.replace(/\D/g, "").slice(0, 6))
                  }
                  autoComplete="one-time-code"
                  placeholder="000000"
                />
              </div>
            )}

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
                <p className="muted" style={{ fontSize: 12, marginTop: 0 }}>
                  Заявка на организацию проходит обязательное одобрение администратором. После
                  регистрации вы сможете отслеживать статус в консоли — доступ откроется после
                  одобрения.
                </p>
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
            {emailError && (
              <div role="alert" className="error-text">
                {emailError}
              </div>
            )}
            {mode === "login" && (
              <button
                type="button"
                className="btn btn-quiet mt-12"
                disabled={emailLoading}
                onClick={() => {
                  setPassword("");
                  setTotpCode("");
                  setEmailError("");
                  setPasswordChanged(false);
                  setRecovering(true);
                }}
              >
                Забыли пароль?
              </button>
            )}
            <p className="muted mt-12" style={{ fontSize: 12 }}>
              Для доступа к консоли подтвердите почту кодом из письма и обязательно привяжите
              Telegram через @{links.configBot.username}.
            </p>
          </form>
        )}

        {tab === "telegram" && (
          <div className="auth-section">
            <div>
              <h3 style={{ marginBottom: 6 }}>Вход через @{links.configBot.username}</h3>
              <p className="muted" style={{ fontSize: 13 }}>
                Нажмите «Войти через Telegram», откройте бота по появившейся ссылке и подтвердите
                вход. Для регистрации нужен подтверждённый аккаунт Telegram.
              </p>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => {
                  setTelegramError("");
                  void deeplink.start();
                }}
                disabled={
                  codeLoading || deeplink.phase === "starting" || deeplink.phase === "waiting"
                }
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
                    этого мы автоматически перейдём в консоль.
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
                    <span>Ждём подтверждение · осталось {formatSeconds(deeplink.secondsLeft)}</span>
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
                disabled={
                  codeLoading ||
                  code.length !== 6 ||
                  deeplink.starting ||
                  deeplink.phase === "waiting"
                }
                style={{ width: "100%" }}
              >
                {codeLoading && <span className="spinner" />}
                {codeLoading ? "Проверяем код..." : "Войти по коду"}
              </button>
              {codeError && <div className="error-text">{codeError}</div>}
            </form>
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
            .
          </span>
        </div>
      </div>
    </main>
  );
}
