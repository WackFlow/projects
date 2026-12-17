import { useCallback, useEffect, useLayoutEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, api, clearToken, fetchIntegrations, saveIntegrations } from "../../api";

const endpoint = "/api/panel/byok";
const models = {
  text_model: "Модель модерации текста",
  vision_model: "Vision · изображения (необязательно)",
  stt_model: "Whisper / STT · голос (необязательно)",
};
type Model = keyof typeof models;
type Protocol = "openai" | "anthropic";
type Config = Record<Model, string | null> & {
  configured: boolean;
  enabled: boolean;
  protocol: Protocol | null;
  base_url: string | null;
  key_masked: string | null;
};

function mask(value: string | null) {
  return value && /[*•]{3,}/.test(value) ? `••••${value.slice(-4)}` : "••••";
}

function failure(error: unknown) {
  // Never reflect a provider error or validation input into the page.
  if (error instanceof ApiError) {
    if (error.status === 403) return "Нет прав на управление ключом.";
    if (error.status === 401) return "Войдите в аккаунт повторно.";
    if (error.status === 422) return "Проверьте формат ключа и идентификаторы моделей.";
    if (error.status === 429) return "Слишком много попыток. Повторите позже.";
  }
  return "Не удалось выполнить запрос. Проверьте настройки и повторите попытку.";
}

// Client-side completeness check only. DNS and destination policy belong to the server.
function validBase(value: string) {
  if (!/^https:\/\/[^\s@?#\\]+\/v1\/?$/.test(value)) return false;
  try {
    const { hostname } = new URL(value);
    return (
      /^[a-z0-9-]+(?:\.[a-z0-9-]+)+$/.test(hostname) &&
      !/\.(?:\d+|localhost|local|internal|lan)$/.test(hostname)
    );
  } catch {
    return false;
  }
}

export function ByokPanel() {
  const navigate = useNavigate();
  const requestError = useCallback(
    (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
      }
      return failure(err);
    },
    [navigate],
  );
  const [saved, setSaved] = useState<Config | null>(null);
  const [protocol, setProtocol] = useState<Protocol>("openai");
  const [base, setBase] = useState("");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [catalog, setCatalog] = useState<string[]>([]);
  const [catalogError, setCatalogError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void retry;
    api<Config>(endpoint, { signal: controller.signal, cache: "no-store" })
      .then((data) => {
        if (controller.signal.aborted) return;
        setProtocol(data.protocol || "openai");
        setBase(data.base_url || "");
        setSaved(data);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(requestError(err));
      });
    return () => controller.abort();
  }, [retry, requestError]);

  const same = saved?.configured && saved.protocol === protocol && saved.base_url === base;
  const complete = validBase(base) && (key ? /^[!-~]{8,512}$/.test(key) : !!same);
  const credentials = JSON.stringify({ protocol, base_url: base, api_key: key || undefined });

  function invalidate() {
    setCatalog([]);
    setCatalogError("");
    setRefresh((n) => n + 1);
  }

  // Cancel the previous timer/request synchronously when the destination changes.
  useLayoutEffect(() => {
    void refresh;
    if (!complete || busy) return;
    const controller = new AbortController();
    const { signal } = controller;
    const timer = window.setTimeout(async () => {
      try {
        const data = await api<{ models: string[] }>(`${endpoint}/models`, {
          method: "POST",
          body: credentials,
          signal,
        });
        if (signal.aborted) return;
        if (data.models.length) setCatalog(data.models);
        else setCatalogError("В каталоге нет доступных моделей.");
      } catch (err) {
        if (!signal.aborted) setCatalogError(requestError(err));
      }
    }, 550);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [busy, complete, credentials, refresh, requestError]);

  async function submit(action: string, form: FormData) {
    if (busy || !saved) return;
    const remove = action === "remove";
    const pause = action === "pause";
    if (remove && !window.confirm("Удалить ключ и модели BYOK? ИИ организации будет отключён."))
      return;
    if (!remove && !pause && (!complete || !catalog.includes(String(form.get("text_model")))))
      return;
    setMessage("");
    setError("");
    setBusy(true);
    invalidate();
    try {
      // Pausing always targets the persisted configuration, never an unsaved draft.
      const body = JSON.stringify({
        protocol: pause ? saved.protocol : protocol,
        base_url: pause ? saved.base_url : base,
        api_key: pause ? undefined : key || undefined,
        text_model: pause ? saved.text_model : form.get("text_model"),
        vision_model: pause ? saved.vision_model : form.get("vision_model") || null,
        stt_model: pause ? saved.stt_model : form.get("stt_model") || null,
        enabled: !pause,
      });
      const data = await api<Config>(
        endpoint,
        remove ? { method: "DELETE" } : { method: "PUT", body },
      );
      setSaved(data);
      setKey("");
      setProtocol(data.protocol || "openai");
      setBase(data.base_url || "");
      setMessage(
        remove ? "Ключ BYOK удалён." : pause ? "ИИ приостановлен." : "Настройки BYOK сохранены.",
      );
    } catch (err) {
      setError(requestError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel-section" aria-labelledby="byok-title">
      <h2 id="byok-title">Свой ключ ИИ · BYOK</h2>
      <p>
        Укажите доверенный публичный адрес API по HTTPS с путём /v1. После ввода ключа сервер
        автоматически запросит каталог по этому адресу без данных чатов. Список моделей не проверяет
        их возможности: уточните поддержку текста, изображений и голоса у поставщика.
      </p>
      {!saved &&
        (error ? (
          <button
            className="btn btn-ghost"
            type="button"
            onClick={() => {
              setError("");
              setRetry((v) => v + 1);
            }}
          >
            Повторить загрузку BYOK
          </button>
        ) : (
          <p>Загружаем настройки BYOK…</p>
        ))}
      {saved && (
        <form
          autoComplete="off"
          onChange={() => {
            setError("");
            setMessage("");
          }}
          onSubmit={(event) => {
            event.preventDefault();
            const submitter = (event.nativeEvent as SubmitEvent).submitter;
            void submit(
              submitter instanceof HTMLButtonElement ? submitter.value : "save",
              new FormData(event.currentTarget),
            );
          }}
        >
          <fieldset disabled={busy} className="chat-staff-fields">
            <legend>
              {saved.configured
                ? `${saved.enabled ? "ИИ включён" : "ИИ выключен"} · ${mask(saved.key_masked)}`
                : "Ключ не подключён"}
            </legend>
            {saved.configured && !saved.enabled && (
              <p>
                Ключ сохранён, но ИИ не работает: включена пауза или действует ограничение
                платформы.
              </p>
            )}
            {saved.configured && (
              <p style={{ overflowWrap: "anywhere" }}>
                {saved.protocol && saved.base_url
                  ? `Сохранено: ${saved.protocol === "openai" ? "OpenAI" : "Anthropic"} · ${saved.base_url} · Текст: ${saved.text_model} · Vision: ${saved.vision_model || "—"} · STT: ${saved.stt_model || "—"}`
                  : "Старая конфигурация. Настройте подключение заново или удалите ключ."}
              </p>
            )}
            <label className="field-label" htmlFor="byok-protocol">
              Протокол
            </label>
            <select
              id="byok-protocol"
              value={protocol}
              onChange={(e) => {
                invalidate();
                setProtocol(e.target.value as Protocol);
                setKey("");
                setBase("");
              }}
            >
              <option value="openai">OpenAI</option>
              <option value="anthropic">Anthropic</option>
            </select>
            <label className="field-label" htmlFor="byok-base-url">
              Базовый URL API
            </label>
            <input
              id="byok-base-url"
              type="url"
              required
              value={base}
              spellCheck={false}
              placeholder={
                protocol === "openai" ? "https://api.openai.com/v1" : "https://api.anthropic.com/v1"
              }
              onChange={(e) => {
                invalidate();
                setKey("");
                setBase(e.target.value);
              }}
            />
            {base && !validBase(base) && (
              <p>Нужен публичный HTTPS-адрес с окончанием /v1 без параметров.</p>
            )}
            <label className="field-label" htmlFor="byok-key">
              API-ключ{" "}
              {same ? "· оставьте пустым для использования сохранённого ключа" : "· обязателен"}
            </label>
            <input
              id="byok-key"
              type="password"
              autoComplete="new-password"
              value={key}
              onChange={(e) => {
                invalidate();
                setKey(e.target.value);
              }}
              required={!same}
              pattern="[!-~]{8,512}"
              title="8–512 печатных символов ASCII без пробелов"
            />
            {key && !/^[!-~]{8,512}$/.test(key) && (
              <p>Введите 8–512 символов ASCII без пробелов.</p>
            )}
            <button
              type="button"
              className="btn btn-ghost"
              disabled={!complete}
              onClick={invalidate}
            >
              {catalogError ? "Повторить загрузку моделей" : "Обновить модели"}
            </button>
            {catalogError && (
              <p role="alert" className="error-text">
                {catalogError}
              </p>
            )}
            {complete && !busy && !catalog.length && !catalogError && (
              <p role="status">Загружаем модели…</p>
            )}
            {(Object.keys(models) as Model[])
              .filter((name) => name !== "stt_model" || protocol === "openai")
              .map((name) => (
                <div key={name}>
                  <label className="field-label" htmlFor={`byok-${name}`}>
                    {models[name]}
                  </label>
                  <select
                    key={catalog.length}
                    id={`byok-${name}`}
                    name={name}
                    disabled={!catalog.length}
                    defaultValue={
                      same && saved[name] && catalog.includes(saved[name]) ? saved[name] : ""
                    }
                    required={name === "text_model"}
                  >
                    <option value="">
                      {name === "text_model" ? "Выберите модель" : "Не использовать"}
                    </option>
                    {catalog.map((model) => (
                      <option key={model} value={model}>
                        {model}
                      </option>
                    ))}
                  </select>
                </div>
              ))}
            <div className="inline-actions">
              <button
                className="btn btn-primary"
                type="submit"
                value="save"
                disabled={!complete || !catalog.length}
              >
                Сохранить и включить ИИ
              </button>
              {saved.enabled && saved.protocol && saved.base_url && saved.text_model && (
                <button className="btn btn-ghost" type="submit" formNoValidate value="pause">
                  Приостановить ИИ
                </button>
              )}
              {saved.configured && (
                <button className="btn btn-danger" type="submit" formNoValidate value="remove">
                  Удалить ключ BYOK
                </button>
              )}
            </div>
          </fieldset>
        </form>
      )}
      <p role="status">{busy ? "Выполняем запрос…" : message}</p>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
    </section>
  );
}

export function VirusTotalPanel() {
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    void retry;
    fetchIntegrations()
      .then((data) => {
        if (!active) return;
        if (typeof data.virustotal?.key_configured === "boolean")
          setConfigured(data.virustotal.key_configured);
        else setError("Настройки VirusTotal недоступны.");
      })
      .catch(() => {
        if (active) setError("Не удалось загрузить настройки VirusTotal.");
      });
    return () => {
      active = false;
    };
  }, [retry]);

  async function save(form: HTMLFormElement, remove: boolean) {
    if (busy || configured === null) return;
    if (remove && (!configured || !window.confirm("Удалить ключ VirusTotal организации?"))) return;
    const key = remove ? "" : String(new FormData(form).get("vt"));
    form.reset();
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const data = await saveIntegrations({ virustotal_api_key: key });
      if (data.virustotal?.key_configured !== !remove) throw new Error();
      setConfigured(!remove);
      setMessage(remove ? "Ключ VirusTotal удалён." : "Ключ VirusTotal сохранён.");
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 422
          ? "Проверьте формат ключа VirusTotal."
          : failure(err),
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel-section" aria-labelledby="vt-title">
      <h2 id="vt-title">Антивирус · VirusTotal</h2>
      <p>
        Для проверки в VirusTotal отправляется хеш файла, а не сам файл. Ключ действует для всей
        организации.
      </p>
      {configured === null ? (
        error ? (
          <button
            className="btn btn-ghost"
            type="button"
            onClick={() => {
              setError("");
              setRetry((v) => v + 1);
            }}
          >
            Повторить загрузку VirusTotal
          </button>
        ) : (
          <p>Загружаем настройки VirusTotal…</p>
        )
      ) : (
        <form
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            const button = (e.nativeEvent as SubmitEvent).submitter;
            void save(
              e.currentTarget,
              button instanceof HTMLButtonElement && button.value === "remove",
            );
          }}
        >
          <fieldset disabled={busy} className="chat-staff-fields">
            <legend>{configured ? "VirusTotal подключён" : "Ключ VirusTotal не задан"}</legend>
            <label className="field-label" htmlFor="vt-key">
              API-ключ VirusTotal · 64 символа (0–9, a–f)
            </label>
            <input
              id="vt-key"
              name="vt"
              type="password"
              autoComplete="new-password"
              required
              pattern="[0-9a-fA-F]{64}"
            />
            <div className="inline-actions">
              <button className="btn btn-primary" type="submit">
                {configured ? "Заменить ключ VirusTotal" : "Подключить VirusTotal"}
              </button>
              {configured && (
                <button className="btn btn-danger" type="submit" formNoValidate value="remove">
                  Удалить ключ VirusTotal
                </button>
              )}
            </div>
          </fieldset>
        </form>
      )}
      <p role="status">{busy ? "Сохраняем…" : message}</p>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
    </section>
  );
}

export function ByokOversight({ orgId }: { orgId: number }) {
  const [config, setConfig] = useState<Config | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function request(method: "GET" | "DELETE") {
    if (method === "DELETE" && !window.confirm(`Удалить ключ BYOK организации #${orgId}?`)) return;
    setBusy(true);
    setError("");
    try {
      setConfig(
        await api<Config>(`/api/panel/admin/organizations/${orgId}/byok`, {
          method,
          cache: "no-store",
        }),
      );
    } catch (err) {
      setError(failure(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div>
      <button
        type="button"
        disabled={busy}
        className="btn btn-ghost btn-small"
        onClick={() => void request("GET")}
      >
        Показать BYOK
      </button>
      {config &&
        (config.configured ? (
          <>
            <p>
              {config.protocol || "Старая конфигурация"} · {config.enabled ? "включён" : "выключен"}{" "}
              · {mask(config.key_masked)} · {config.text_model} · Vision:{" "}
              {config.vision_model || "—"} · STT: {config.stt_model || "—"}
            </p>
            <button
              type="button"
              className="btn btn-danger btn-small"
              disabled={busy}
              onClick={() => void request("DELETE")}
            >
              Удалить BYOK
            </button>
          </>
        ) : (
          "BYOK не подключён"
        ))}
      {error && <span role="alert">{error}</span>}
    </div>
  );
}
