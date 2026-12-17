import type { FormEvent } from "react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  ApiError,
  type AuthSessionItem,
  disableTotp,
  enableTotp,
  fetchAuthSessions,
  revokeAllAuthSessions,
  revokeAuthSession,
  setupTotp,
  submitTelegramCode,
} from "../api";
import { AccessTab } from "../components/panel/AccessTab";
import { IntegrationsPanel } from "../components/panel/IntegrationsPanel";
import { MembersPanel } from "../components/panel/MembersPanel";
import { maskedTelegram } from "../format";
import { formatSeconds, useTelegramDeeplink } from "../hooks/useTelegramDeeplink";
import { useConsole } from "../layouts/ConsoleLayout";
import { fullAccess, scopedModerator } from "../panel-access";
import { useBrandLinks } from "../useBrand";

export function Settings() {
  const { me, organizations, activeOrgId, reloadMe } = useConsole();
  const links = useBrandLinks();
  const [code, setCode] = useState("");
  const [codeError, setCodeError] = useState("");
  const [codeLoading, setCodeLoading] = useState(false);
  const [linkError, setLinkError] = useState("");
  const [linkSuccess, setLinkSuccess] = useState("");
  const [sessions, setSessions] = useState<AuthSessionItem[]>([]);
  const [revoking, setRevoking] = useState(false);
  const [sessionsError, setSessionsError] = useState("");
  const [totpSecret, setTotpSecret] = useState("");
  const [totpUri, setTotpUri] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [totpMessage, setTotpMessage] = useState("");
  const totpEnabled = Boolean(me.user.totp_enabled);

  async function reloadSessions() {
    try {
      setSessions(await fetchAuthSessions());
      setSessionsError("");
    } catch (err) {
      setSessionsError(err instanceof Error ? err.message : "Не удалось загрузить сессии");
    }
  }

  // biome-ignore lint/correctness/useExhaustiveDependencies: initial sessions load once on mount
  useEffect(() => {
    void reloadSessions();
  }, []);

  async function onRevokeSession(sessionId?: number) {
    setRevoking(true);
    try {
      if (sessionId === undefined) {
        await revokeAllAuthSessions();
        setSessions((items) => items.filter((item) => item.current));
      } else {
        await revokeAuthSession(sessionId);
        setSessions((items) => items.filter((item) => item.id !== sessionId));
      }
      await reloadSessions();
    } catch (err) {
      setSessionsError(err instanceof Error ? err.message : "Не удалось отозвать сессию");
    } finally {
      setRevoking(false);
    }
  }

  async function onTotpSetup() {
    setTotpMessage("");
    try {
      const data = await setupTotp();
      setTotpSecret(data.secret);
      setTotpUri(data.otpauth_uri);
    } catch (err) {
      setTotpMessage(err instanceof Error ? err.message : "Не удалось настроить 2FA");
    }
  }

  async function onTotpEnable() {
    setTotpMessage("");
    try {
      await enableTotp(totpCode);
      setTotpMessage("2FA включена");
      setTotpCode("");
      setTotpSecret("");
      setTotpUri("");
      await reloadMe();
    } catch (err) {
      setTotpMessage(err instanceof Error ? err.message : "Неверный код 2FA");
    }
  }

  async function onTotpDisable() {
    setTotpMessage("");
    try {
      await disableTotp(totpCode);
      setTotpMessage("2FA отключена");
      setTotpCode("");
      await reloadMe();
    } catch (err) {
      setTotpMessage(err instanceof Error ? err.message : "Неверный код 2FA");
    }
  }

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
      void reloadMe();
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
      await reloadMe();
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setCodeError(
            `Код недействителен или истёк. Получите новый код в @${links.configBot.username}.`,
          );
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

  const telegramVerified = Boolean(me.user.telegram_id || me.user.telegram_verified);
  const currentOrg = organizations.find((org) => org.id === activeOrgId) ?? me.org;
  const orgActive = currentOrg?.status === "approved" || currentOrg?.status === "demo";
  const isDemo = Boolean(currentOrg?.is_demo ?? me.org?.is_demo);

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Настройки</h1>
          <p>Аккаунт, Telegram-верификация и API-ключи организации.</p>
        </div>
        <div className="inline-actions" style={{ marginTop: 0 }}>
          {isDemo && <span className="badge badge-clay">DEMO</span>}
          {!orgActive && (
            <Link to="/app/overview" className="btn btn-ghost btn-small">
              К статусу заявки
            </Link>
          )}
        </div>
      </div>

      {isDemo && (
        <div className="banner banner-warn">
          Демо-организация: часть действий (API-ключи, Telegram-привязка) может быть ограничена
          сервером.
        </div>
      )}

      {!orgActive && (
        <div className="banner banner-warn">
          {currentOrg
            ? currentOrg.status === "rejected"
              ? `Организация «${currentOrg.name} #${currentOrg.id}» отклонена. Рабочие разделы и API-ключи недоступны.`
              : `Организация «${currentOrg.name} #${currentOrg.id}» ещё не одобрена. Рабочие разделы и API-ключи откроются после одобрения.`
            : "Организация ещё не создана. Привязка Telegram к аккаунту доступна; рабочие разделы и API-ключи появятся после создания и одобрения организации."}
        </div>
      )}

      <div className="profile-grid">
        <div className="profile-card">
          <div className="incident-top" style={{ marginBottom: 14 }}>
            <h2 style={{ margin: 0 }}>Аккаунт</h2>
            {isDemo && <span className="badge badge-clay">DEMO</span>}
          </div>
          <dl className="kv-list">
            <dt>Имя</dt>
            <dd>{me.user.name || "—"}</dd>
            <dt>Email</dt>
            <dd>{me.user.email || "не указан"}</dd>
            <dt>Организация</dt>
            <dd>
              {currentOrg ? (
                <>
                  {currentOrg.name} #{currentOrg.id}{" "}
                  <span className="muted">({currentOrg.slug})</span>
                </>
              ) : (
                "нет организации"
              )}
            </dd>
            <dt>Роль</dt>
            <dd>{me.role || "—"}</dd>
            <dt>Статус организации</dt>
            <dd>{currentOrg?.status || "—"}</dd>
            <dt>Чатов</dt>
            <dd>
              {me.chats_count}
              {orgActive && (
                <>
                  {me.recent_chats?.map((chat) => (
                    <div key={chat.id}>
                      {chat.title || `Чат #${chat.id}`} · {chat.platform}
                    </div>
                  ))}
                  <div>
                    <Link to="/app/chats">Открыть все чаты</Link>
                  </div>
                </>
              )}
            </dd>
            <dt>Telegram</dt>
            <dd>
              {telegramVerified ? (
                <span className="badge badge-ok">
                  подтверждён{maskedTelegram(me.user.telegram_id)}
                </span>
              ) : (
                <span className="badge">Telegram не привязан</span>
              )}
            </dd>
          </dl>
        </div>

        <div className="profile-card">
          <h2>Telegram-верификация</h2>
          {telegramVerified ? (
            <div className="banner banner-success">
              Telegram подтверждён{maskedTelegram(me.user.telegram_id)}
            </div>
          ) : (
            <>
              <p className="muted" style={{ fontSize: 13 }}>
                Привяжите Telegram к аккаунту через @{links.configBot.username}. После привязки бот
                сможет подтверждать владельца аккаунта и присылать вход по одноразовой ссылке.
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
                  disabled={linkDeeplink.phase === "starting" || linkDeeplink.phase === "waiting"}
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
                        Ждём подтверждение · осталось {formatSeconds(linkDeeplink.secondsLeft)}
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
                  Получите код в @{links.configBot.username} командой <code>/code</code> или кнопкой
                  «Получить код».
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
                  <label className="field-label" htmlFor="settings-code">
                    6-значный код
                  </label>
                  <input
                    id="settings-code"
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

      <div className="profile-grid mt-20">
        <div className="profile-card">
          <h2>Сессии и безопасность</h2>
          <p className="muted" style={{ fontSize: 13 }}>
            2FA (TOTP): {totpEnabled ? "включена" : "выключена"}. Cookie сессии HttpOnly + CSRF.
          </p>
          {!totpEnabled && !totpSecret && (
            <button
              type="button"
              className="btn btn-ghost btn-small"
              onClick={() => void onTotpSetup()}
            >
              Настроить 2FA
            </button>
          )}
          {totpSecret && (
            <div className="deeplink-box">
              <p>Добавьте секрет в TOTP-приложение:</p>
              <p className="mono">{totpSecret}</p>
              <p className="mono" style={{ wordBreak: "break-all", fontSize: 12 }}>
                {totpUri}
              </p>
              <input
                type="text"
                inputMode="numeric"
                maxLength={6}
                value={totpCode}
                onChange={(event) => setTotpCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
                placeholder="000000"
              />
              <button
                type="button"
                className="btn btn-primary btn-small"
                onClick={() => void onTotpEnable()}
              >
                Включить 2FA
              </button>
            </div>
          )}
          {totpEnabled && (
            <div className="inline-actions">
              <input
                type="text"
                inputMode="numeric"
                maxLength={6}
                value={totpCode}
                onChange={(event) => setTotpCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
                placeholder="000000"
              />
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => void onTotpDisable()}
              >
                Отключить 2FA
              </button>
            </div>
          )}
          {totpMessage && <div className="muted">{totpMessage}</div>}

          <h3 aria-live="polite">Активные сессии ({sessions.length})</h3>
          {sessionsError && <div className="error-text">{sessionsError}</div>}
          <ul aria-label="Активные сессии" style={{ listStyle: "none", padding: 0, margin: 0 }}>
            {sessions.map((item) => (
              <li key={item.id} style={{ marginBottom: 10 }}>
                <div className="mono" style={{ fontSize: 12 }}>
                  #{item.id} · {item.ip_address || "unknown"}
                </div>
                <div className="muted" style={{ fontSize: 12 }}>
                  {item.user_agent || "—"} {item.current ? "· текущая" : ""}
                </div>
                {!item.revoked && !item.current && (
                  <button
                    type="button"
                    className="btn btn-quiet btn-small"
                    disabled={revoking}
                    onClick={() => void onRevokeSession(item.id)}
                  >
                    Отозвать
                  </button>
                )}
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="btn btn-ghost btn-small"
            disabled={revoking || !sessions.some((item) => !item.current)}
            onClick={() => void onRevokeSession()}
          >
            Отозвать остальные сессии
          </button>
        </div>
      </div>

      {orgActive && !scopedModerator(me) && (
        <div className="mt-20">
          <MembersPanel />
        </div>
      )}

      {orgActive && !scopedModerator(me) && (
        <div className="mt-20">
          <IntegrationsPanel />
        </div>
      )}

      {orgActive && fullAccess(me) && (
        <div className="mt-20">
          <AccessTab me={me} />
        </div>
      )}
    </>
  );
}
