import { type FormEvent, useState } from "react";
import { ApiError, submitTelegramCode } from "../api";
import { formatSeconds, useTelegramDeeplink } from "../hooks/useTelegramDeeplink";
import type { MeData } from "../panel-types";
import { useBrandLinks } from "../useBrand";
import { EmailOtp } from "./EmailOtp";

function linked(user: MeData["user"]) {
  return user.telegram_verified === true && (user.telegram_id ?? 0) > 0;
}

export function identityReady({ onboarding_complete, user, org }: MeData) {
  return (
    onboarding_complete === true &&
    (org?.is_demo === true || (linked(user) && (!user.email || user.email_verified === true)))
  );
}

interface Props {
  me: MeData;
  onRefresh: () => Promise<void>;
  onLogout: () => void;
}

export function IdentityGate({ me, onRefresh, onLogout }: Props) {
  const { configBot, supportBot } = useBrandLinks();
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const link = useTelegramDeeplink({
    purpose: "link",
    skipAuth: false,
    onConfirmed: (data) => {
      if (data.linked === false) setError("Привязка не завершена. Повторите попытку.");
      else void refresh("Telegram подтверждён. Проверяем профиль.");
    },
  });
  const waiting = link.phase === "waiting";

  async function refresh(message: string) {
    setError("");
    setNotice(message);
    setBusy(true);
    try {
      await onRefresh();
    } catch {
      setError("Не удалось обновить профиль. Проверьте статус ещё раз.");
    } finally {
      setBusy(false);
    }
  }

  async function bind(event: FormEvent) {
    event.preventDefault();
    if (busy || waiting || link.starting || code.length !== 6) return;
    link.reset();
    setBusy(true);
    setNotice("");
    setError("");
    try {
      await submitTelegramCode(code, false);
      setCode("");
      await refresh("Код принят. Проверяем привязку Telegram.");
    } catch (err) {
      const status = err instanceof ApiError ? err.status : 0;
      if (status === 401) setError("Код недействителен или истёк. Получите новый код в боте.");
      else if (status === 409)
        setError("Telegram уже привязан к другому аккаунту или код использован.");
      else if (status === 429) setError("Слишком много попыток. Повторите позже.");
      else setError("Не удалось привязать Telegram. Повторите попытку.");
    } finally {
      setBusy(false);
    }
  }

  const { user } = me;
  return (
    <main className="container auth-wrap auth-wrap-stack">
      <div className="auth-card">
        <h1>Завершите регистрацию</h1>
        <p className="muted">Для доступа к консоли нужна подтверждённая привязка Telegram.</p>
        {notice && (
          <p role="status" className="success-text">
            {notice}
          </p>
        )}
        {user.email && !user.email_verified ? (
          <EmailOtp email={user.email} onComplete={() => refresh("Почта подтверждена.")} />
        ) : !linked(user) ? (
          <section className="auth-section">
            <h2>Привяжите Telegram</h2>
            <p>Откройте личный чат с @{configBot.username} и подтвердите привязку по ссылке.</p>
            {waiting ? (
              <div className="deeplink-box">
                <a className="btn btn-accent" href={link.deepLink} target="_blank" rel="noreferrer">
                  Открыть @{configBot.username}
                </a>
                <p>Ждём подтверждение · осталось {formatSeconds(link.secondsLeft)}</p>
                <button type="button" className="btn btn-quiet" onClick={link.reset}>
                  Отменить
                </button>
              </div>
            ) : (
              <button
                type="button"
                className="btn btn-primary"
                disabled={busy || link.starting}
                onClick={() => {
                  setError("");
                  setNotice("");
                  void link.start();
                }}
              >
                {link.starting ? "Создаём ссылку..." : "Привязать Telegram"}
              </button>
            )}
            <div className="auth-divider">или</div>
            <form onSubmit={bind}>
              <p>
                Отправьте <code>/code</code> боту{" "}
                <a href={configBot.url} target="_blank" rel="noreferrer">
                  @{configBot.username}
                </a>
                .
              </p>
              <div className="form-row">
                <label className="field-label" htmlFor="bind-code">
                  Код Telegram (6 цифр)
                </label>
                <input
                  id="bind-code"
                  className="code-input"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  required
                  pattern="[0-9]{6}"
                  maxLength={6}
                  value={code}
                  onChange={(event) => setCode(event.target.value.replace(/\D/g, ""))}
                />
              </div>
              <button
                type="submit"
                id="bind-submit"
                className="btn btn-accent"
                disabled={busy || waiting || link.starting || code.length !== 6}
              >
                Привязать по коду
              </button>
            </form>
          </section>
        ) : (
          <p>Профиль ещё не подтверждён сервером. Обновите статус.</p>
        )}
        {(error || link.error) && (
          <p role="alert" className="error-text">
            {error || link.error}
          </p>
        )}
        <div className="inline-actions">
          <button
            type="button"
            className="btn btn-ghost"
            disabled={busy}
            onClick={() => void refresh("")}
          >
            Обновить статус
          </button>
          <button type="button" className="btn btn-quiet" onClick={onLogout}>
            Выйти
          </button>
          <a href={supportBot.url} target="_blank" rel="noreferrer">
            Поддержка
          </a>
        </div>
      </div>
    </main>
  );
}
