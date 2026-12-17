import { useEffect, useState } from "react";
import { ApiError, api, fetchIntegrations, saveIntegrations } from "../../api";

const endpoint = "/api/panel/byok";
const models = {
  text_model: "Модель модерации текста",
  vision_model: "Vision · изображения (необязательно)",
  stt_model: "Whisper / STT · голос (необязательно)",
};
type Model = keyof typeof models;
type Config = Record<Model, string | null> & {
  configured: boolean;
  provider: string | null;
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

export function ByokPanel({ onChanged }: { onChanged: () => void }) {
  const [saved, setSaved] = useState<Config | null>(null);
  const [provider, setProvider] = useState("openai");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void retry;
    api<Config>(endpoint, { signal: controller.signal, cache: "no-store" })
      .then((data) => {
        if (controller.signal.aborted) return;
        setProvider(data.provider || "openai");
        setSaved(data);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(failure(err));
      });
    return () => controller.abort();
  }, [retry]);

  const needsKey = !saved?.configured || saved.provider !== provider;
  async function submit(action: string, form: FormData) {
    if (busy || !saved) return;
    const remove = action === "remove";
    if (
      remove &&
      !window.confirm("Удалить ключ и модели BYOK? Организация вернётся к обычным настройкам LLM.")
    )
      return;
    setMessage("");
    setError("");
    setBusy(true);
    try {
      const body = JSON.stringify({
        provider,
        api_key: key || undefined,
        text_model: form.get("text_model"),
        vision_model: form.get("vision_model") || null,
        stt_model: form.get("stt_model") || null,
      });
      if (action === "test") {
        const result = await api<{ ok: boolean }>(`${endpoint}/test`, { method: "POST", body });
        if (result.ok)
          setMessage("Ключ принят провайдером. Модели не проверялись. Изменения не сохранены.");
        else setError("Проверка не пройдена. Проверьте ключ и провайдера.");
        return;
      }
      setKey("");
      const data = await api<Config>(
        endpoint,
        remove ? { method: "DELETE" } : { method: "PUT", body },
      );
      setSaved(data);
      setProvider(data.provider || "openai");
      setRevision((v) => v + 1);
      setMessage(remove ? "Ключ BYOK удалён." : "Настройки BYOK сохранены.");
      onChanged();
    } catch (err) {
      setError(failure(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel-section" aria-labelledby="byok-title">
      <h2 id="byok-title">Свой ключ ИИ · BYOK</h2>
      <p>
        Ключ используется для проверок организации. Проверка отправляет запрос провайдеру без данных
        чатов. Vision и STT сохраняются для обработки медиа, но не включают её.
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
          key={revision}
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
                ? `Подключён ${saved.provider} · ${mask(saved.key_masked)}`
                : "Ключ не подключён"}
            </legend>
            <label className="field-label" htmlFor="byok-provider">
              Провайдер
            </label>
            <select
              id="byok-provider"
              value={provider}
              onChange={(e) => {
                setProvider(e.target.value);
                setKey("");
              }}
            >
              <option value="openai">OpenAI</option>
              <option value="openrouter">OpenRouter</option>
              <option value="nanogpt">NanoGPT</option>
            </select>
            <label className="field-label" htmlFor="byok-key">
              API-ключ {needsKey ? "· обязателен" : "· оставьте пустым, чтобы сохранить текущий"}
            </label>
            <input
              id="byok-key"
              type="password"
              autoComplete="new-password"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              required={needsKey}
              pattern="[!-~]{8,512}"
              title="8–512 печатных символов ASCII без пробелов"
            />
            {(Object.keys(models) as Model[]).map((name) => (
              <div key={name}>
                <label className="field-label" htmlFor={`byok-${name}`}>
                  {models[name]}
                </label>
                <input
                  id={`byok-${name}`}
                  name={name}
                  defaultValue={saved[name] || ""}
                  required={name === "text_model"}
                  pattern={"[A-Za-z0-9][A-Za-z0-9._:\\/\\-]{0,119}"}
                  maxLength={120}
                  title="Идентификатор модели провайдера без пробелов"
                />
              </div>
            ))}
            <div className="inline-actions">
              <button className="btn btn-ghost" type="submit" value="test">
                Проверить ключ
              </button>
              <button className="btn btn-primary" type="submit" value="save">
                {saved.configured ? "Обновить BYOK" : "Подключить BYOK"}
              </button>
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
              {config.provider} · {mask(config.key_masked)} · {config.text_model} · Vision:{" "}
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
