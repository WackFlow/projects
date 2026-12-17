import { useEffect, useRef, useState } from "react";
import { ApiError, api, checkTelegramLinkStatus } from "../api";
import { normalizeUsername, telegramUrl } from "../brand";
import type { LinkCodeResponse } from "../panel-types";
import { useBrandLinks } from "../useBrand";
import { CopyButton } from "./CopyButton";

interface TelegramLinkModalProps {
  isDemo: boolean;
  onClose: () => void;
  onConnected: () => void;
}

function formatTtl(seconds: number): string {
  if (seconds >= 3600) return `${Math.round(seconds / 3600)} ч.`;
  return `${Math.max(1, Math.round(seconds / 60))} мин.`;
}

export function TelegramLinkModal({ isDemo, onClose, onConnected }: TelegramLinkModalProps) {
  const [step, setStep] = useState(1);
  const [code, setCode] = useState<LinkCodeResponse | null>(null);
  const [generating, setGenerating] = useState(false);
  const [generateError, setGenerateError] = useState("");
  const [checking, setChecking] = useState(false);
  const [statusMessage, setStatusMessage] = useState("Ожидаем подключение в Telegram.");
  const [statusError, setStatusError] = useState("");
  const [success, setSuccess] = useState(false);
  const [expired, setExpired] = useState(false);
  const [checkNow, setCheckNow] = useState(false);
  const connected = useRef(onConnected);
  useEffect(() => {
    connected.current = onConnected;
  }, [onConnected]);

  const { moderatorBot } = useBrandLinks();
  const moderatorUsername = normalizeUsername(
    code?.moderator_bot_username || moderatorBot.username,
  );
  const moderatorHref = telegramUrl(moderatorUsername);

  async function generate() {
    setGenerateError("");
    setStatusMessage("Ожидаем подключение в Telegram.");
    setExpired(false);
    setCode(null);
    setStep(2);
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

  useEffect(() => {
    if (step !== 3 || !code || success || expired) return;
    let active = true;
    let timer: number;
    async function poll(value: string) {
      setChecking(true);
      setStatusError("");
      try {
        const data = await checkTelegramLinkStatus(value);
        if (!active) return;
        if (data.used) {
          setSuccess(true);
          setStatusMessage(`Чат подключён. Чатов в организации: ${data.chats_count}.`);
          connected.current();
        } else if (data.expired) {
          setExpired(true);
          setStatusMessage("Срок действия кода истёк. Сгенерируйте новый код.");
        } else {
          setStatusMessage(
            data.conflict === true
              ? "Чат уже привязан к другой организации (HTTP 409). Проверьте личные сообщения бота-модератора. Пока код действует, можно повторить /link после отвязки."
              : "Код ещё не использован — ожидаем подключение в Telegram.",
          );
        }
      } catch (err) {
        if (!active) return;
        if (err instanceof ApiError && err.status === 404) {
          setExpired(true);
          setStatusMessage("Код не найден или истёк. Сгенерируйте новый код.");
        } else {
          setStatusError("Не удалось проверить статус. Повторите проверку.");
        }
      } finally {
        if (active) {
          setChecking(false);
          setCheckNow(false);
          timer = window.setTimeout(() => void poll(value), 5000);
        }
      }
    }
    timer = window.setTimeout(() => void poll(code.code), checkNow ? 0 : 5000);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [checkNow, code, expired, step, success]);

  const commandText = `/link@${moderatorUsername} ${code?.code ?? "CODE"}`;

  return (
    <div className="panel-section">
      <div className="modal-head">
        <div>
          <span className="eyebrow">Telegram</span>
          <h2 id="tg-link-title" className="mt-12">
            Подключить Telegram-чат
          </h2>
        </div>
        <button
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
            Откройте <strong>@{moderatorUsername}</strong> и нажмите «Старт» для получения ответов.
            Добавьте бота администратором группы с правом удалять сообщения и ограничивать
            участников. Само добавление не подключает чат.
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
                Сгенерируйте одноразовый код для команды <code>{commandText}</code>.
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
                </div>
              </div>
              <p className="muted" style={{ fontSize: 13 }}>
                Администратор должен отправить команду целиком в нужную группу, не в личные
                сообщения. Затем проверьте статус.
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
              {!success && !expired && (
                <>
                  <p className="muted" style={{ fontSize: 14 }}>
                    Команда: <code>{commandText}</code>. Статус обновляется автоматически. Проверьте
                    личные сообщения от @{moderatorUsername}: не все ошибки видны в панели.
                  </p>
                  <div className="inline-actions">
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => setCheckNow(true)}
                      disabled={checking}
                    >
                      {checking && <span className="spinner" />}
                      {checking ? "Проверяем..." : "Проверить статус"}
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost"
                      disabled={checking}
                      onClick={() => setStep(2)}
                    >
                      Назад к коду
                    </button>
                  </div>
                </>
              )}
              <div role="status" className={success ? "success-text" : "warning-text"}>
                {statusMessage}
              </div>
              {expired && (
                <button type="button" className="btn btn-primary" onClick={() => void generate()}>
                  Сгенерировать новый код
                </button>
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
  );
}
