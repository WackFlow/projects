import type { FormEvent } from "react";
import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api, clearToken, getToken, submitTelegramCode } from "../api";
import { BrandMark } from "../components/BrandMark";
import { Shell } from "../components/Shell";
import { formatSeconds, useTelegramDeeplink } from "../hooks/useTelegramDeeplink";
import { useBrandLinks } from "../useBrand";

interface MeUser {
  id: number;
  email?: string | null;
  name?: string | null;
  telegram_id?: number | null;
  telegram_username?: string | null;
  username?: string | null;
  telegram_verified?: boolean;
  is_superadmin?: boolean;
}

interface MeOrg {
  id: number;
  name: string;
  slug: string;
  status: string;
  is_demo: boolean;
}

interface MeResponse {
  user: MeUser;
  org: MeOrg | null;
  role: string;
  brand: string;
  chats_count: number;
  public_url: string;
}

export function Profile() {
  const navigate = useNavigate();
  const links = useBrandLinks();
  const [me, setMe] = useState<MeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [code, setCode] = useState("");
  const [codeError, setCodeError] = useState("");
  const [codeLoading, setCodeLoading] = useState(false);
  const [linkError, setLinkError] = useState("");
  const [linkSuccess, setLinkSuccess] = useState("");

  const loadMe = useCallback(async () => {
    try {
      const data = await api<MeResponse>("/api/panel/me");
      setMe(data);
      setError("");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setError(err instanceof Error ? err.message : "Не удалось загрузить профиль");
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

  const linkDeeplink = useTelegramDeeplink({
    purpose: "link",
    skipAuth: false,
    onConfirmed: (data) => {
      if (data.linked === false) {
        setLinkError("Telegram подтверждён, но привязка не завершилась. Обновите профиль.");
        return;
      }
      setLinkError("");
      setLinkSuccess("Telegram подтверждён и привязан к аккаунту.");
      void loadMe();
    },
  });

  async function onLinkCode(event: FormEvent) {
    event.preventDefault();
    setCodeError("");
    setLinkSuccess("");
    if (!/^\d{6}$/.test(code)) {
      setCodeError("Введите ровно 6 цифр");
      return;
    }
    setCodeLoading(true);
    try {
      await submitTelegramCode(code, false);
      setCode("");
      setLinkSuccess("Telegram подтверждён и привязан к аккаунту.");
      await loadMe();
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setCodeError("Код недействителен или истёк. Получите новый код в @EasyContur_app.");
        } else if (err.status === 409) {
          setCodeError("Этот Telegram уже привязан к другому аккаунту или код уже использован.");
        } else if (err.status === 429) {
          setCodeError("Слишком много попыток. Подождите немного и попробуйте снова.");
        } else {
          setCodeError(err.message || "Не удалось привязать Telegram");
        }
      } else {
        setCodeError("Не удалось привязать Telegram");
      }
    } finally {
      setCodeLoading(false);
    }
  }

  const telegramUsername = me?.user.telegram_username || me?.user.username || "";
  const telegramVerified = Boolean(me?.user.telegram_id || me?.user.telegram_verified);

  return (
    <Shell>
      <main>
        <section className="container page-head">
          <span className="eyebrow">Профиль</span>
          <h1>Аккаунт и Telegram</h1>
          <p>
            Здесь видно организацию, роль и статус подтверждения Telegram. Привязка через @
            {links.configBot.username} подтверждает, что этот аккаунт принадлежит вам.
          </p>
        </section>

        <section className="container" style={{ paddingBottom: 48 }}>
          {loading && (
            <div className="banner">
              <span className="spinner" /> Загружаем профиль...
            </div>
          )}
          {error && !loading && (
            <div className="banner banner-danger">
              {error}{" "}
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => void loadMe()}
              >
                Повторить
              </button>
            </div>
          )}

          {me && !loading && (
            <div className="profile-grid">
              <div className="profile-card">
                <div className="incident-top" style={{ marginBottom: 14 }}>
                  <h2 style={{ margin: 0 }}>Аккаунт</h2>
                  {me.org?.is_demo && <span className="badge badge-clay">демо</span>}
                </div>
                <dl className="kv-list">
                  <dt>Имя</dt>
                  <dd>{me.user.name || "—"}</dd>
                  <dt>Email</dt>
                  <dd>{me.user.email || "не указан"}</dd>
                  <dt>Организация</dt>
                  <dd>
                    {me.org ? (
                      <>
                        {me.org.name} <span className="muted">({me.org.slug})</span>
                      </>
                    ) : (
                      "нет организации"
                    )}
                  </dd>
                  <dt>Роль</dt>
                  <dd>{me.role || "—"}</dd>
                  <dt>Статус организации</dt>
                  <dd>{me.org?.status || "—"}</dd>
                  <dt>Чатов</dt>
                  <dd>{me.chats_count}</dd>
                  <dt>Telegram</dt>
                  <dd>
                    {telegramVerified ? (
                      <span className="badge badge-ok">
                        подтверждён{telegramUsername ? `: @${telegramUsername}` : ""}
                        {me.user.telegram_id ? ` (ID ${me.user.telegram_id})` : ""}
                      </span>
                    ) : (
                      <span className="badge">Telegram не привязан</span>
                    )}
                  </dd>
                </dl>
                <div className="inline-actions">
                  <Link to="/panel" className="btn btn-primary btn-small">
                    В панель
                  </Link>
                  <Link to="/playground" className="btn btn-ghost btn-small">
                    Открыть Playground
                  </Link>
                  {me.user.is_superadmin && (
                    <Link to="/superadmin" className="btn btn-ghost btn-small">
                      Суперадминка
                    </Link>
                  )}
                  <button
                    type="button"
                    className="btn btn-danger btn-small"
                    onClick={() => {
                      clearToken();
                      navigate("/");
                    }}
                  >
                    Выйти
                  </button>
                </div>
              </div>

              <div className="profile-card">
                <h2>Telegram-верификация</h2>
                {telegramVerified ? (
                  <div className="banner banner-success" style={{ marginBottom: 0 }}>
                    Telegram подтверждён
                    {telegramUsername ? `: @${telegramUsername}` : ""}
                    {me.user.telegram_id ? ` (ID ${me.user.telegram_id})` : ""}
                  </div>
                ) : (
                  <>
                    {me.org?.is_demo && (
                      <div className="banner banner-warn">
                        Демо-организация: привязка Telegram может быть ограничена сервером.
                      </div>
                    )}
                    <p className="muted" style={{ fontSize: 13 }}>
                      Привяжите Telegram к email-аккаунту через @{links.configBot.username}. После
                      привязки бот сможет узнавать владельца аккаунта и присылать вход по
                      одноразовой ссылке.
                    </p>

                    <div>
                      <h3>Способ 1 · Deep-link</h3>
                      <button
                        type="button"
                        className="btn btn-primary"
                        onClick={() => {
                          setLinkError("");
                          setLinkSuccess("");
                          void linkDeeplink.start();
                        }}
                        disabled={
                          linkDeeplink.phase === "starting" || linkDeeplink.phase === "waiting"
                        }
                      >
                        {linkDeeplink.starting && <span className="spinner" />}
                        {linkDeeplink.phase === "waiting"
                          ? "Ожидаем подтверждение..."
                          : linkDeeplink.phase === "starting"
                            ? "Создаём ссылку..."
                            : "Привязать Telegram"}
                      </button>
                      {linkDeeplink.phase === "waiting" && linkDeeplink.deepLink && (
                        <div className="deeplink-box">
                          <p>
                            Откройте @{links.configBot.username} по ссылке и подтвердите привязку к
                            текущему аккаунту.
                          </p>
                          <a
                            href={linkDeeplink.deepLink}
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
                              Ждём подтверждение · осталось{" "}
                              {formatSeconds(linkDeeplink.secondsLeft)}
                            </span>
                          </div>
                          <button
                            type="button"
                            className="btn btn-quiet btn-small mt-12"
                            onClick={linkDeeplink.reset}
                          >
                            Отменить
                          </button>
                        </div>
                      )}
                      {linkDeeplink.error && <div className="error-text">{linkDeeplink.error}</div>}
                    </div>

                    <div className="auth-divider">или 6-значным кодом</div>

                    <form onSubmit={onLinkCode}>
                      <p className="muted" style={{ fontSize: 13 }}>
                        Получите код в @{links.configBot.username} командой <code>/code</code> или
                        кнопкой «Получить код».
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
                        <label className="field-label" htmlFor="profile-code">
                          6-значный код
                        </label>
                        <input
                          id="profile-code"
                          type="text"
                          inputMode="numeric"
                          pattern="[0-9]{6}"
                          maxLength={6}
                          className="code-input"
                          value={code}
                          onChange={(event) =>
                            setCode(event.target.value.replace(/\D/g, "").slice(0, 6))
                          }
                          placeholder="000000"
                          autoComplete="one-time-code"
                        />
                      </div>
                      <button
                        type="submit"
                        className="btn btn-accent"
                        disabled={codeLoading || code.length !== 6}
                      >
                        {codeLoading && <span className="spinner" />}
                        {codeLoading ? "Привязываем..." : "Привязать"}
                      </button>
                      {codeError && <div className="error-text">{codeError}</div>}
                    </form>
                  </>
                )}
                {linkSuccess && <div className="success-text">{linkSuccess}</div>}
                {linkError && <div className="error-text">{linkError}</div>}
              </div>
            </div>
          )}

          {!me && !loading && !error && (
            <div className="empty-state">
              <BrandMark size="lg" decorative />
              <h3>Профиль недоступен</h3>
              <p>Войдите заново, чтобы увидеть данные аккаунта.</p>
              <Link to="/login" className="btn btn-primary btn-small">
                Ко входу
              </Link>
            </div>
          )}
        </section>
      </main>
    </Shell>
  );
}
