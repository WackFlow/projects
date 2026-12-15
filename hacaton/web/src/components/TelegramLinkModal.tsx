import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api";
import { telegramUrl } from "../brand";
import type { LinkCodeResponse } from "../panel-types";
import { CopyButton } from "./CopyButton";

interface TelegramLinkModalProps {
  open: boolean;
  isDemo: boolean;
  onClose: () => void;
  onConnected: () => void;
}

function formatTtl(seconds: number): string {
  if (seconds >= 3600) return `${Math.round(seconds / 3600)} ч.`;
  return `${Math.max(1, Math.round(seconds / 60))} мин.`;
}

export function TelegramLinkModal({ open, isDemo, onClose, onConnected }: TelegramLinkModalProps) {
  const [step, setStep] = useState(1);
  const [code, setCode] = useState<LinkCodeResponse | null>(null);
  const [generating, setGenerating] = useState(false);
  const [generateError, setGenerateError] = useState("");
  const [checking, setChecking] = useState(false);
  const [statusMessage, setStatusMessage] = useState("");
  const [statusError, setStatusError] = useState("");
  const [success, setSuccess] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  const reset = useCallback(() => {
    setStep(1);
    setCode(null);
    setGenerating(false);
    setGenerateError("");
    setChecking(false);
    setStatusMessage("");
    setStatusError("");
    setSuccess(false);
  }, []);

  useEffect(() => {
    if (!open) {
      reset();
      return;
    }
    const previous = document.activeElement as HTMLElement | null;
    closeRef.current?.focus();
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      previous?.focus?.();
    };
  }, [open, onClose, reset]);

  const moderatorUsername = code?.moderator_bot_username || "EasyConturMod_bot";
  const moderatorHref = code?.deep_link || telegramUrl(moderatorUsername);

  async function generate() {
    setGenerateError("");
    setStatusMessage("");
    setStatusError("");
    setGenerating(true);
    try {
      const data = await api<LinkCodeResponse>("/api/panel/telegram/link-code", {
        method: "POST",
      });
      setCode(data);
      setStep(2);
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) {
        setGenerateError(
          err.message ||
            "Демо-организация не может подключать реальные чаты. Зарегистрируйте организацию, чтобы подключить Telegram-чат.",
        );
      } else {
        setGenerateError(err instanceof Error ? err.message : "Не удалось сгенерировать код");
      }
    } finally {
      setGenerating(false);
    }
  }

  async function checkStatus() {
    if (!code) return;
    setStatusError("");
    setStatusMessage("");
    setChecking(true);
    try {
      const data = await api<{ used: boolean; expired: boolean; chats_count: number }>(
        "/api/panel/telegram/link-status",
        {
          method: "POST",
          body: JSON.stringify({ code: code.code }),
        },
      );
      if (data.used) {
        setSuccess(true);
        setStatusMessage(`Чат подключён. Чатов в организации: ${data.chats_count}.`);
        onConnected();
      } else if (data.expired) {
        setStatusMessage("Срок действия кода истёк. Сгенерируйте новый код на шаге 2.");
      } else {
        setStatusMessage("Код ещё не использован — ожидаем подключение в Telegram.");
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setStatusError("Код не найден или истёк. Сгенерируйте новый код.");
      } else {
        setStatusError(err instanceof Error ? err.message : "Не удалось проверить статус");
      }
    } finally {
      setChecking(false);
    }
  }

  if (!open) return null;

  const commandText = code ? code.command_hint.replace("CODE", code.code) : "/link CODE";

  return (
    <div className="modal-layer">
      <button
        type="button"
        className="modal-backdrop"
        aria-label="Закрыть окно подключения"
        onClick={onClose}
      />
      <div
        className="modal-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="tg-link-title"
        ref={dialogRef}
      >
        <div className="modal-head">
          <div>
            <span className="eyebrow">Telegram</span>
            <h2 id="tg-link-title" className="mt-12">
              Подключить Telegram-чат
            </h2>
          </div>
          <button
            ref={closeRef}
            type="button"
            className="btn btn-quiet btn-small"
            onClick={onClose}
            aria-label="Закрыть окно подключения"
          >
            Закрыть
          </button>
        </div>

        <ol className="modal-steps" aria-label="Шаги подключения чата">
          <li className={step === 1 ? "active" : step > 1 ? "done" : ""}>1. Бот в чате</li>
          <li className={step === 2 ? "active" : step > 2 ? "done" : ""}>2. Код подключения</li>
          <li className={step === 3 ? "active" : success ? "done" : ""}>3. Проверка</li>
        </ol>

        {step === 1 && (
          <div className="modal-body">
            <p className="muted" style={{ fontSize: 14 }}>
              Добавьте воркера <strong>@{moderatorUsername}</strong> администратором в группу. Нужны
              права: удалять сообщения и ограничивать участников.
            </p>
            {isDemo && (
              <div className="banner banner-warn">
                Демо-организация: подключение реальных чатов недоступно, сервер вернёт 403.
              </div>
            )}
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => setStep(2)}
                disabled={isDemo}
              >
                Далее: получить код
              </button>
              <a href={moderatorHref} target="_blank" rel="noreferrer" className="btn btn-ghost">
                Открыть @{moderatorUsername}
              </a>
            </div>
          </div>
        )}

        {step === 2 && (
          <div className="modal-body">
            {!code && (
              <>
                <p className="muted" style={{ fontSize: 14 }}>
                  Сгенерируйте одноразовый код и отправьте его от имени администратора чата боту{" "}
                  <strong>@{moderatorUsername}</strong>.
                </p>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => void generate()}
                  disabled={generating || isDemo}
                >
                  {generating && <span className="spinner" />}
                  {generating ? "Создаём код..." : "Сгенерировать код"}
                </button>
                {generateError && <div className="error-text">{generateError}</div>}
              </>
            )}

            {code && (
              <>
                <div className="link-code-box">
                  <div className="field-label" style={{ marginBottom: 4 }}>
                    Одноразовый код подключения
                  </div>
                  <div className="code">{code.code}</div>
                  <div className="mt-12" style={{ fontSize: 13 }}>
                    Команда для администратора чата: <code>{commandText}</code>
                  </div>
                  <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                    Действует {formatTtl(code.expires_in)}. Код одноразовый.
                  </div>
                  <div className="inline-actions">
                    <CopyButton
                      value={code.code}
                      label="Скопировать код"
                      className="btn btn-ghost btn-small"
                    />
                    <CopyButton
                      value={commandText}
                      label="Скопировать команду"
                      className="btn btn-ghost btn-small"
                    />
                    {code.deep_link && (
                      <a
                        href={code.deep_link}
                        target="_blank"
                        rel="noreferrer"
                        className="btn btn-accent btn-small"
                      >
                        Добавить бота по ссылке
                      </a>
                    )}
                  </div>
                </div>
                <p className="muted" style={{ fontSize: 13 }}>
                  Администратор чата должен отправить команду <code>{commandText}</code> в чат с
                  ботом @{moderatorUsername} или добавить бота по deep-link. После этого переходите
                  к проверке статуса.
                </p>
                <div className="inline-actions">
                  <button type="button" className="btn btn-primary" onClick={() => setStep(3)}>
                    Далее: проверить статус
                  </button>
                  <button
                    type="button"
                    className="btn btn-quiet"
                    onClick={() => void generate()}
                    disabled={generating}
                  >
                    {generating ? "Создаём..." : "Сгенерировать новый код"}
                  </button>
                </div>
              </>
            )}
          </div>
        )}

        {step === 3 && (
          <div className="modal-body">
            {code ? (
              <>
                <p className="muted" style={{ fontSize: 14 }}>
                  Код <code>{code.code}</code> · команда <code>{commandText}</code>. Нажмите
                  «Проверить статус», когда администратор выполнит подключение.
                </p>
                <div className="inline-actions">
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => void checkStatus()}
                    disabled={checking}
                  >
                    {checking && <span className="spinner" />}
                    {checking ? "Проверяем..." : "Проверить статус"}
                  </button>
                  <button type="button" className="btn btn-ghost" onClick={() => setStep(2)}>
                    Назад к коду
                  </button>
                </div>
                {statusMessage && (
                  <div className={success ? "success-text" : "warning-text"}>{statusMessage}</div>
                )}
                {statusError && <div className="error-text">{statusError}</div>}
                {success && (
                  <div className="inline-actions">
                    <button type="button" className="btn btn-primary" onClick={onClose}>
                      Готово
                    </button>
                  </div>
                )}
              </>
            ) : (
              <p className="muted">Сначала сгенерируйте код на предыдущем шаге.</p>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
