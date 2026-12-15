import type { FormEvent } from "react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, submitTelegramCode } from "../api";
import { AccessTab } from "../components/panel/AccessTab";
import { formatSeconds, useTelegramDeeplink } from "../hooks/useTelegramDeeplink";
import { useConsole } from "../layouts/ConsoleLayout";
import { useBrandLinks } from "../useBrand";

export function Settings() {
  const { me, organizations, activeOrgId, reloadMe } = useConsole();
  const links = useBrandLinks();
  const [code, setCode] = useState("");
  const [codeError, setCodeError] = useState("");
  const [codeLoading, setCodeLoading] = useState(false);
  const [linkError, setLinkError] = useState("");
  const [linkSuccess, setLinkSuccess] = useState("");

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

  const telegramUsername = me.user.telegram_username || me.user.username || "";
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
              ? `Организация «${currentOrg.name}» отклонена. Привязка Telegram к аккаунту доступна, но рабочие разделы и API-ключи недоступны.`
              : `Организация «${currentOrg.name}» ещё не одобрена. Привязка Telegram к аккаунту доступна, чтобы получить решение по заявке; рабочие разделы и API-ключи откроются после одобрения.`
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
                  {currentOrg.name} <span className="muted">({currentOrg.slug})</span>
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
        </div>

        <div className="profile-card">
          <h2>Telegram-верификация</h2>
          {telegramVerified ? (
            <div className="banner banner-success">
              Telegram подтверждён
              {telegramUsername ? `: @${telegramUsername}` : ""}
              {me.user.telegram_id ? ` (ID ${me.user.telegram_id})` : ""}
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

      {orgActive && (
        <div className="mt-20">
          <AccessTab me={me} />
        </div>
      )}
    </>
  );
}
