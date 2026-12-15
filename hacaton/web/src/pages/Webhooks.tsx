import type { FormEvent } from "react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  ApiError,
  clearToken,
  createWebhook,
  deleteWebhook,
  fetchGrids,
  fetchWebhookDeliveries,
  fetchWebhooks,
  requeueWebhookDelivery,
  updateWebhook,
} from "../api";
import { formatDateTime } from "../format";
import { useConsole } from "../layouts/ConsoleLayout";
import type { ChatGrid, WebhookDeliveryItem, WebhookItem } from "../panel-types";

const EVENT_OPTIONS: { value: string; label: string; hint: string }[] = [
  { value: "incident", label: "incident", hint: "Инциденты модерации" },
  { value: "antiraid", label: "antiraid", hint: "Анти-рейд и всплески входов" },
  { value: "join_request", label: "join_request", hint: "Решение по заявке на вход" },
];

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return err.message || `Ошибка ${err.status}`;
  }
  return err instanceof Error ? err.message : "Не удалось выполнить запрос";
}

function statusBadgeClass(status: string): string {
  if (status === "delivered") return "badge badge-ok";
  if (status === "failed") return "badge badge-danger";
  return "badge badge-warn";
}

export function Webhooks() {
  const navigate = useNavigate();
  const { me } = useConsole();
  const isDemo = Boolean(me.org?.is_demo);

  const [webhooks, setWebhooks] = useState<WebhookItem[]>([]);
  const [grids, setGrids] = useState<ChatGrid[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [busy, setBusy] = useState(false);

  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [secret, setSecret] = useState("");
  const [secretSecondary, setSecretSecondary] = useState("");
  const [preset, setPreset] = useState("generic");
  const [events, setEvents] = useState<string[]>(["incident"]);
  const [networkId, setNetworkId] = useState("");

  const [deliveriesFor, setDeliveriesFor] = useState<number | null>(null);
  const [deliveries, setDeliveries] = useState<WebhookDeliveryItem[]>([]);
  const [deliveriesLoading, setDeliveriesLoading] = useState(false);

  const handleAuth = useCallback(
    (err: unknown): string => {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return "";
      }
      return errorMessage(err);
    },
    [navigate],
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [hooks, gridsData] = await Promise.all([fetchWebhooks(), fetchGrids()]);
      setWebhooks(hooks);
      setGrids(gridsData);
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setLoading(false);
    }
  }, [handleAuth]);

  useEffect(() => {
    void load();
  }, [load]);

  const gridNames = useMemo(() => new Map(grids.map((grid) => [grid.id, grid.name])), [grids]);

  function toggleEvent(value: string) {
    setEvents((current) =>
      current.includes(value) ? current.filter((item) => item !== value) : [...current, value],
    );
  }

  async function onCreate(event: FormEvent) {
    event.preventDefault();
    setError("");
    setSuccess("");
    if (!url.trim() || !secret.trim()) {
      setError("Укажите URL вебхука и секрет подписи (минимум 8 символов)");
      return;
    }
    if (events.length === 0) {
      setError("Выберите хотя бы одно событие");
      return;
    }
    setBusy(true);
    try {
      const created = await createWebhook({
        name: name.trim(),
        url: url.trim(),
        secret: secret.trim(),
        secret_secondary: secretSecondary.trim() || undefined,
        events,
        network_id: networkId ? Number(networkId) : null,
        preset,
        schema_version: "1.0",
      });
      setSuccess(`Вебхук «${created.name || created.id}» создан, секрет сохранён на запись`);
      setName("");
      setUrl("");
      setSecret("");
      setSecretSecondary("");
      setPreset("generic");
      setEvents(["incident"]);
      setNetworkId("");
      await load();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function onToggle(item: WebhookItem) {
    setError("");
    setSuccess("");
    setBusy(true);
    try {
      const updated = await updateWebhook(item.id, { enabled: !item.enabled });
      setSuccess(`Вебхук #${item.id} ${updated.enabled ? "включён" : "выключен"}`);
      await load();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function onDelete(item: WebhookItem) {
    if (!window.confirm(`Удалить вебхук «${item.name || item.id}» и журнал доставок?`)) return;
    setError("");
    setSuccess("");
    setBusy(true);
    try {
      await deleteWebhook(item.id);
      if (deliveriesFor === item.id) {
        setDeliveriesFor(null);
        setDeliveries([]);
      }
      setSuccess(`Вебхук #${item.id} удалён`);
      await load();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function onRequeueDelivery(deliveryId: number, webhookId: number) {
    setError("");
    try {
      await requeueWebhookDelivery(deliveryId);
      setSuccess(`Доставка #${deliveryId} поставлена в очередь повторно`);
      await onShowDeliveries(webhookId);
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    }
  }

  async function onShowDeliveries(webhookId: number) {
    setDeliveriesFor(webhookId);
    setDeliveriesLoading(true);
    setError("");
    try {
      const items = await fetchWebhookDeliveries(webhookId, 50);
      setDeliveries(items);
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setDeliveriesLoading(false);
    }
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Исходящие вебхуки</h1>
          <p>
            HMAC-SHA256 подпись каждого запроса, ретраи с backoff, SSRF-защита и журнал доставок.
            Секрет подписи доступен только на запись.
          </p>
        </div>
        <button type="button" className="btn btn-ghost btn-small" onClick={() => void load()}>
          Обновить
        </button>
      </div>

      {isDemo && (
        <div className="banner banner-warn">
          Демо-организация: просмотр журнала доставок доступен, но создание вебхуков вернёт 403.
        </div>
      )}
      {error && <div className="banner banner-danger">{error}</div>}
      {success && <div className="banner banner-success">{success}</div>}
      {loading && (
        <div className="banner">
          <span className="spinner" /> Загружаем вебхуки...
        </div>
      )}

      <div className="profile-grid">
        <div className="glass-card">
          <h2>Новый вебхук</h2>
          <form onSubmit={(event) => void onCreate(event)}>
            <div className="form-row">
              <label className="field-label" htmlFor="wh-name">
                Название
              </label>
              <input
                id="wh-name"
                type="text"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="Например, SIEM или дежурный чат"
                maxLength={200}
              />
            </div>
            <div className="form-row">
              <label className="field-label" htmlFor="wh-url">
                URL получателя
              </label>
              <input
                id="wh-url"
                type="url"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                placeholder="https://hooks.example.com/easycontur"
                maxLength={500}
              />
              <p className="muted" style={{ margin: "6px 0 0" }}>
                Только публичные http/https адреса. Приватные и локальные IP, localhost и metadata
                блокируются.
              </p>
            </div>
            <div className="form-row">
              <label className="field-label" htmlFor="wh-secret">
                Секрет подписи (только на запись)
              </label>
              <input
                id="wh-secret"
                type="password"
                autoComplete="new-password"
                value={secret}
                onChange={(event) => setSecret(event.target.value)}
                placeholder="Минимум 8 символов; после сохранения не отображается"
                maxLength={200}
              />
            </div>
            <div className="form-row">
              <label className="field-label" htmlFor="wh-secondary">
                Вторичный секрет подписи (ротация, опционально)
              </label>
              <input
                id="wh-secondary"
                type="password"
                autoComplete="new-password"
                value={secretSecondary}
                onChange={(event) => setSecretSecondary(event.target.value)}
                placeholder="Старый секрет продолжает подписывать до ротации"
                maxLength={200}
              />
            </div>
            <div className="form-row">
              <label className="field-label" htmlFor="wh-preset">
                Формат получателя
              </label>
              <select
                id="wh-preset"
                value={preset}
                onChange={(event) => setPreset(event.target.value)}
              >
                <option value="generic">Generic JSON (schema_version 1.0)</option>
                <option value="slack">Slack alert preset</option>
                <option value="discord">Discord alert preset</option>
              </select>
            </div>
            <div className="form-row">
              <label className="field-label" htmlFor="wh-scope">
                Область
              </label>
              <select
                id="wh-scope"
                value={networkId}
                onChange={(event) => setNetworkId(event.target.value)}
              >
                <option value="">Вся организация</option>
                {grids.map((grid) => (
                  <option key={grid.id} value={grid.id}>
                    Сетка чатов: {grid.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="form-row">
              <span className="field-label">События</span>
              <div className="cat-check-grid">
                {EVENT_OPTIONS.map((option) => (
                  <label key={option.value}>
                    <input
                      type="checkbox"
                      checked={events.includes(option.value)}
                      onChange={() => toggleEvent(option.value)}
                    />
                    {option.label} — {option.hint}
                  </label>
                ))}
              </div>
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy || isDemo}>
              Создать вебхук
            </button>
          </form>
        </div>

        <div className="glass-card">
          <h2>Подключённые вебхуки</h2>
          {webhooks.length === 0 ? (
            <p className="muted">Вебхуков пока нет.</p>
          ) : (
            <div style={{ display: "grid", gap: 12 }}>
              {webhooks.map((item) => (
                <div key={item.id} className="glass-card" style={{ padding: 14 }}>
                  <div className="incident-top" style={{ marginBottom: 8 }}>
                    <div>
                      <strong>{item.name || `Вебхук #${item.id}`}</strong>
                      <div className="muted" style={{ wordBreak: "break-all" }}>
                        {item.url}
                      </div>
                    </div>
                    <span className={item.enabled ? "badge badge-ok" : "badge"}>
                      {item.enabled ? "включён" : "выключен"}
                    </span>
                  </div>
                  <div className="inline-actions" style={{ justifyContent: "flex-start" }}>
                    <span className="badge">
                      {item.network_id
                        ? `сетка: ${item.network_name || gridNames.get(item.network_id) || item.network_id}`
                        : "организация"}
                    </span>
                    {item.events.map((event) => (
                      <span key={event} className="badge badge-sage">
                        {event}
                      </span>
                    ))}
                    <span className="badge">секрет: {item.secret_masked || "не задан"}</span>
                    <span className="badge">доставок: {item.deliveries_total ?? 0}</span>
                    {(item.deliveries_failed ?? 0) > 0 && (
                      <span className="badge badge-danger">ошибок: {item.deliveries_failed}</span>
                    )}
                  </div>
                  <div className="inline-actions" style={{ justifyContent: "flex-start" }}>
                    <button
                      type="button"
                      className="btn btn-ghost btn-small"
                      onClick={() => void onShowDeliveries(item.id)}
                    >
                      Журнал доставок
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-small"
                      onClick={() => void onToggle(item)}
                      disabled={busy || isDemo}
                    >
                      {item.enabled ? "Выключить" : "Включить"}
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-small"
                      onClick={() => void onDelete(item)}
                      disabled={busy || isDemo}
                    >
                      Удалить
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {deliveriesFor !== null && (
            <div className="mt-20">
              <h3>Журнал доставок вебхука #{deliveriesFor}</h3>
              {deliveriesLoading ? (
                <p className="muted">
                  <span className="spinner" /> Загружаем журнал...
                </p>
              ) : deliveries.length === 0 ? (
                <p className="muted">Доставок пока нет.</p>
              ) : (
                <div style={{ overflowX: "auto" }}>
                  <table className="exec-table">
                    <thead>
                      <tr>
                        <th>ID</th>
                        <th>Событие</th>
                        <th>Хост</th>
                        <th>Статус</th>
                        <th>Попытки</th>
                        <th>HTTP</th>
                        <th>Ошибка</th>
                        <th>Создано</th>
                        <th>Следующая</th>
                        <th>Действие</th>
                      </tr>
                    </thead>
                    <tbody>
                      {deliveries.map((item) => (
                        <tr key={item.id}>
                          <td>{item.id}</td>
                          <td>{item.event}</td>
                          <td>{item.target_host}</td>
                          <td>
                            <span className={statusBadgeClass(item.status)}>{item.status}</span>
                          </td>
                          <td>
                            {item.attempts}/{item.max_attempts}
                          </td>
                          <td>{item.http_status ?? "—"}</td>
                          <td>{item.error || "—"}</td>
                          <td>{formatDateTime(item.created_at)}</td>
                          <td>{formatDateTime(item.next_attempt_at)}</td>
                          <td>
                            {item.status === "failed" && (
                              <button
                                type="button"
                                className="btn btn-ghost btn-small"
                                onClick={() =>
                                  void onRequeueDelivery(item.id, deliveriesFor ?? item.webhook_id)
                                }
                              >
                                Повторить
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </>
  );
}
