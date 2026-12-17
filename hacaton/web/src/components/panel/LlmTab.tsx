import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, api, clearToken } from "../../api";
import type { EffectiveLLM, LLMResponse, MeData } from "../../panel-types";
import { ByokPanel, VirusTotalPanel } from "./ByokPanel";

interface LlmTabProps {
  me: MeData;
}

interface LlmForm {
  provider: string;
  base_url: string;
  model: string;
  api_key: string;
  max_tokens: number;
  timeout_seconds: number;
  daily_limit: number;
  daily_token_limit: number;
  enabled: boolean;
}

function formFromEffective(effective: EffectiveLLM): LlmForm {
  return {
    provider: effective.provider ?? "",
    base_url: effective.base_url ?? "",
    model: effective.model ?? "",
    api_key: "",
    max_tokens: effective.max_tokens ?? 400,
    timeout_seconds: effective.timeout_seconds ?? 15,
    daily_limit: effective.daily_limit ?? 2000,
    daily_token_limit: effective.daily_token_limit ?? 0,
    enabled: effective.enabled,
  };
}

export function LlmTab({ me }: LlmTabProps) {
  const navigate = useNavigate();
  const [effective, setEffective] = useState<EffectiveLLM | null>(null);
  const [hasOverride, setHasOverride] = useState(false);
  const [form, setForm] = useState<LlmForm | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [success, setSuccess] = useState("");
  const [saving, setSaving] = useState(false);

  const loadLlm = useCallback(
    async (showSpinner = true) => {
      if (showSpinner) setLoading(true);
      setError("");
      try {
        const data = await api<LLMResponse>("/api/panel/llm");
        setEffective(data.effective);
        setHasOverride(Boolean(data.has_org_override));
        setForm(formFromEffective(data.effective));
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          clearToken();
          navigate("/login", { replace: true });
          return;
        }
        setError(err instanceof Error ? err.message : "Не удалось загрузить настройки LLM");
      } finally {
        if (showSpinner) setLoading(false);
      }
    },
    [navigate],
  );

  useEffect(() => {
    void loadLlm();
  }, [loadLlm]);

  async function saveLlm() {
    if (!form) return;
    setSaveError("");
    setSuccess("");
    setSaving(true);
    try {
      const payload: Record<string, unknown> = {
        provider: form.provider.trim(),
        base_url: form.base_url.trim(),
        model: form.model.trim(),
        max_tokens: Number(form.max_tokens),
        timeout_seconds: Number(form.timeout_seconds),
        daily_limit: Number(form.daily_limit),
        daily_token_limit: Number(form.daily_token_limit),
        enabled: form.enabled,
      };
      const apiKey = form.api_key.trim();
      if (apiKey) payload.api_key = apiKey;
      await api<LLMResponse>("/api/panel/llm", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      setSuccess("Настройки LLM сохранены. Ключ больше не показывается и не подставляется в поле.");
      await loadLlm(false);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      if (err instanceof ApiError && err.status === 403) {
        setSaveError(err.message || "Демо-организация не может изменять настройки LLM (403)");
      } else {
        setSaveError(err instanceof Error ? err.message : "Не удалось сохранить настройки LLM");
      }
    } finally {
      setSaving(false);
    }
  }

  async function resetLlm() {
    if (!window.confirm("Сбросить настройки LLM организации к параметрам платформы?")) return;
    setSaveError("");
    setSuccess("");
    setSaving(true);
    try {
      await api<LLMResponse>("/api/panel/llm", {
        method: "PUT",
        body: JSON.stringify({ reset: true }),
      });
      setSuccess("Настройки LLM сброшены к параметрам платформы.");
      await loadLlm(false);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      if (err instanceof ApiError && err.status === 403) {
        setSaveError(err.message || "Демо-организация не может изменять настройки LLM (403)");
      } else {
        setSaveError(err instanceof Error ? err.message : "Не удалось сбросить настройки LLM");
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>LLM-судья</h1>
          <p>
            Модель включается только для пограничных случаев и текстовых правил чата. Сохранённый
            API-ключ никогда не возвращается в интерфейс — показывается только маска с сервера.
          </p>
        </div>
        <button type="button" className="btn btn-ghost btn-small" onClick={() => void loadLlm()}>
          Обновить
        </button>
      </div>

      {!me.org?.is_demo && <ByokPanel onChanged={() => void loadLlm(false)} />}
      {!me.org?.is_demo && <VirusTotalPanel />}
      {me.org?.is_demo && (
        <div className="banner banner-warn">
          Демо-организация: изменение настроек LLM недоступно — сервер вернёт 403.
        </div>
      )}
      {error && <div className="banner banner-danger">{error}</div>}
      {loading && !effective && (
        <div className="banner">
          <span className="spinner" /> Загружаем настройки LLM...
        </div>
      )}

      {effective && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <div className="incident-top" style={{ marginBottom: 12 }}>
            <h3 style={{ margin: 0 }}>Действующая конфигурация (effective)</h3>
            <span className={hasOverride ? "badge badge-clay" : "badge"}>
              {hasOverride ? "есть override организации" : "настройки платформы"}
            </span>
          </div>
          <dl className="llm-summary">
            <div>
              <dt>Провайдер</dt>
              <dd>{effective.provider || "—"}</dd>
            </div>
            <div>
              <dt>Модель</dt>
              <dd>{effective.model || "—"}</dd>
            </div>
            <div>
              <dt>Base URL</dt>
              <dd className="mono">{effective.base_url || "—"}</dd>
            </div>
            <div>
              <dt>API-ключ</dt>
              <dd>
                {effective.api_key_configured ? (
                  <span className="badge badge-sage">настроен · {effective.api_key_masked}</span>
                ) : (
                  <span className="badge">не задан</span>
                )}
              </dd>
            </div>
            <div>
              <dt>max_tokens / timeout</dt>
              <dd>
                {effective.max_tokens} / {effective.timeout_seconds} сек
              </dd>
            </div>
            <div>
              <dt>Суточные лимиты</dt>
              <dd>
                вызовов: {effective.daily_limit} · токенов: {effective.daily_token_limit}
              </dd>
            </div>
            <div>
              <dt>Статус</dt>
              <dd>
                {effective.enabled ? (
                  <span className="badge badge-ok">включена</span>
                ) : (
                  <span className="badge badge-warn">выключена</span>
                )}
              </dd>
            </div>
          </dl>
        </div>
      )}

      {form && (
        <div className="panel-section">
          <h3>Базовые настройки организации</h3>
          <p className="muted">
            Подключённый BYOK имеет приоритет. Сброс базовых настроек не удаляет ключ BYOK.
          </p>
          <div className="form-grid">
            <div>
              <label className="field-label" htmlFor="llm-provider">
                provider
              </label>
              <input
                id="llm-provider"
                type="text"
                value={form.provider}
                onChange={(event) => setForm({ ...form, provider: event.target.value })}
                placeholder="openai-compatible"
              />
            </div>
            <div>
              <label className="field-label" htmlFor="llm-model">
                model
              </label>
              <input
                id="llm-model"
                type="text"
                value={form.model}
                onChange={(event) => setForm({ ...form, model: event.target.value })}
                placeholder="например, gpt-4o-mini"
              />
            </div>
            <div className="full">
              <label className="field-label" htmlFor="llm-base-url">
                base_url
              </label>
              <input
                id="llm-base-url"
                type="url"
                value={form.base_url}
                onChange={(event) => setForm({ ...form, base_url: event.target.value })}
                placeholder="https://api.example.com/v1"
              />
            </div>
            <div className="full">
              <label className="field-label" htmlFor="llm-api-key">
                API-ключ (только на запись)
              </label>
              <input
                id="llm-api-key"
                type="password"
                value={form.api_key}
                onChange={(event) => setForm({ ...form, api_key: event.target.value })}
                placeholder="оставьте пустым, чтобы не менять"
                autoComplete="new-password"
                spellCheck={false}
              />
              <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                Сохранённый ключ не отображается и не подставляется в значение. Пустое поле при
                сохранении оставляет текущий ключ без изменений.
              </div>
            </div>
            <div>
              <label className="field-label" htmlFor="llm-max-tokens">
                max_tokens
              </label>
              <input
                id="llm-max-tokens"
                type="number"
                min={50}
                max={4000}
                value={form.max_tokens}
                onChange={(event) => setForm({ ...form, max_tokens: Number(event.target.value) })}
              />
            </div>
            <div>
              <label className="field-label" htmlFor="llm-timeout">
                timeout_seconds
              </label>
              <input
                id="llm-timeout"
                type="number"
                min={1}
                max={120}
                step={0.5}
                value={form.timeout_seconds}
                onChange={(event) =>
                  setForm({ ...form, timeout_seconds: Number(event.target.value) })
                }
              />
            </div>
            <div>
              <label className="field-label" htmlFor="llm-daily-limit">
                daily_limit — вызовов в сутки
              </label>
              <input
                id="llm-daily-limit"
                type="number"
                min={0}
                value={form.daily_limit}
                onChange={(event) => setForm({ ...form, daily_limit: Number(event.target.value) })}
              />
            </div>
            <div>
              <label className="field-label" htmlFor="llm-daily-tokens">
                daily_token_limit — токенов в сутки
              </label>
              <input
                id="llm-daily-tokens"
                type="number"
                min={0}
                value={form.daily_token_limit}
                onChange={(event) =>
                  setForm({ ...form, daily_token_limit: Number(event.target.value) })
                }
              />
            </div>
            <div className="full">
              <div className="checkbox-row">
                <label>
                  <input
                    type="checkbox"
                    checked={form.enabled}
                    onChange={(event) => setForm({ ...form, enabled: event.target.checked })}
                  />
                  enabled — разрешить LLM-судью
                </label>
              </div>
            </div>
          </div>

          {saveError && <div className="error-text">{saveError}</div>}
          {success && <div className="success-text">{success}</div>}
          <div className="inline-actions">
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void saveLlm()}
              disabled={saving}
            >
              {saving && <span className="spinner" />}
              {saving ? "Сохраняем..." : "Сохранить настройки LLM"}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => void resetLlm()}
              disabled={saving}
            >
              Сбросить к настройкам платформы
            </button>
          </div>
        </div>
      )}
    </>
  );
}
