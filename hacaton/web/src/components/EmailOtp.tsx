import { type FormEvent, useEffect, useState } from "react";
import {
  ApiError,
  requestEmailVerification,
  requestPasswordReset,
  resetPassword,
  verifyEmail,
} from "../api";

type Props = {
  email: string;
  onComplete: (email: string) => Promise<void> | void;
  onCancel?: () => void;
};

function otpError(error: unknown, sending: boolean) {
  if (error instanceof ApiError) {
    if (error.status === 503) {
      return "Отправка писем недоступна (SMTP). Повторите позже или обратитесь в поддержку.";
    }
    if (error.status === 429) return "Слишком много попыток. Подождите и повторите позже.";
    if (error.status === 401) {
      return sending
        ? "Сессия истекла. Войдите заново."
        : "Код неверный или истёк. Запросите новый код.";
    }
    if (error.status === 400) return error.message;
    if (error.status === 422) return "Проверьте адрес, код и длину пароля.";
  }
  return "Не удалось выполнить запрос. Проверьте соединение и повторите попытку.";
}

export function EmailOtp({ email: initialEmail, onComplete, onCancel }: Props) {
  const recovery = Boolean(onCancel);
  const id = recovery ? "reset" : "verify";
  const [email, setEmail] = useState(initialEmail);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    if (!seconds) return;
    const timer = window.setTimeout(() => setSeconds(seconds - 1), 1000);
    return () => window.clearTimeout(timer);
  }, [seconds]);

  async function send(event: FormEvent) {
    event.preventDefault();
    if (busy || seconds) return;
    setBusy(true);
    setError("");
    try {
      const success = recovery
        ? (await requestPasswordReset(email)).ok
        : (await requestEmailVerification()).sent;
      if (!success) throw new ApiError(503, "");
      setCode("");
      setSent(true);
      setSeconds(60);
    } catch (err) {
      setError(otpError(err, true));
    } finally {
      setBusy(false);
    }
  }

  async function confirm(event: FormEvent) {
    event.preventDefault();
    if (busy || code.length !== 6) return;
    setBusy(true);
    setError("");
    try {
      const success = recovery
        ? (await resetPassword(email, code, password)).ok
        : (await verifyEmail(code)).verified;
      if (!success) throw new ApiError(401, "");
      setPassword("");
      setCode("");
      await onComplete(email);
    } catch (err) {
      setError(otpError(err, false));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="auth-section">
      <h2>{recovery ? "Восстановление пароля" : "Подтвердите почту"}</h2>
      <form onSubmit={send}>
        {recovery ? (
          <div className="form-row">
            <label htmlFor="reset-email" className="field-label">
              Email аккаунта
            </label>
            <input
              id="reset-email"
              type="email"
              autoComplete="email"
              maxLength={255}
              required
              value={email}
              readOnly={sent || busy}
              onChange={(event) => setEmail(event.target.value)}
            />
          </div>
        ) : (
          <p>
            Адрес для подтверждения: <strong>{email}</strong>
          </p>
        )}
        <button
          id={`${id}-request`}
          type="submit"
          className="btn btn-ghost"
          disabled={busy || seconds > 0}
        >
          {seconds
            ? `Повторить через ${seconds} с`
            : sent
              ? "Отправить код повторно"
              : "Получить код на почту"}
        </button>
      </form>
      {sent && (
        <p role="status" className="success-text">
          {recovery
            ? "Если адрес зарегистрирован и подтверждён, мы отправили код."
            : "Код отправлен на почту."}{" "}
          Код действует 10 минут. Проверьте папку «Спам».
        </p>
      )}
      {(sent || !recovery) && (
        <form className="mt-12" onSubmit={confirm}>
          <div className="form-row">
            <label htmlFor={`${id}-code`} className="field-label">
              Код из письма (6 цифр)
            </label>
            <input
              id={`${id}-code`}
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
          {recovery && (
            <div className="form-row">
              <label htmlFor="reset-password" className="field-label">
                Новый пароль (от 10 символов)
              </label>
              <input
                id="reset-password"
                type="password"
                autoComplete="new-password"
                minLength={10}
                maxLength={200}
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </div>
          )}
          <button
            id={`${id}-submit`}
            type="submit"
            className="btn btn-primary"
            disabled={busy || code.length !== 6}
          >
            {recovery ? "Изменить пароль" : "Подтвердить почту"}
          </button>
        </form>
      )}
      {busy && <p role="status">Подождите...</p>}
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      {onCancel && (
        <button className="btn btn-quiet mt-12" type="button" disabled={busy} onClick={onCancel}>
          Вернуться ко входу
        </button>
      )}
    </section>
  );
}
