import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, api, clearToken } from "../../api";
import { formatDateTime } from "../../format";
import type { ApiKeyCreated, ApiKeyItem, MeData } from "../../panel-types";

interface AccessTabProps {
  me: MeData;
}

export function AccessTab({ me }: AccessTabProps) {
  const navigate = useNavigate();
  const isDemo = Boolean(me.org?.is_demo);
  const [keys, setKeys] = useState<ApiKeyItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState("");
  const [createdKey, setCreatedKey] = useState<ApiKeyCreated | null>(null);
  const [revokingId, setRevokingId] = useState<number | null>(null);

  const loadKeys = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await api<{ items: ApiKeyItem[] }>("/api/panel/api-keys");
      setKeys(data.items);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setError(err instanceof Error ? err.message : "Не удалось загрузить API-ключи");
    } finally {
      setLoading(false);
    }
  }, [navigate]);

  useEffect(() => {
    void loadKeys();
  }, [loadKeys]);

  async function createKey() {
    setCreateError("");
    setCreating(true);
    try {
      const data = await api<ApiKeyCreated>("/api/panel/api-keys", {
        method: "POST",
        body: JSON.stringify({ name: name.trim() || "Ключ" }),
      });
      setCreatedKey(data);
      setName("");
      await loadKeys();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      if (err instanceof ApiError && err.status === 403) {
        setCreateError(err.message || "Демо-организация не может создавать API-ключи (403)");
      } else {
        setCreateError(err instanceof Error ? err.message : "Не удалось создать ключ");
      }
    } finally {
      setCreating(false);
    }
  }

  async function revokeKey(keyId: number) {
    if (!window.confirm("Отозвать API-ключ? Запросы с ним перестанут работать.")) return;
    setRevokingId(keyId);
    setCreateError("");
    try {
      await api<{ ok: boolean }>(`/api/panel/api-keys/${keyId}`, { method: "DELETE" });
      setKeys((prev) =>
        prev.map((item) => (item.id === keyId ? { ...item, revoked: true } : item)),
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      if (err instanceof ApiError && err.status === 403) {
        setCreateError(err.message || "Демо-организация не может отзывать API-ключи (403)");
      } else {
        setCreateError(err instanceof Error ? err.message : "Не удалось отозвать ключ");
      }
    } finally {
      setRevokingId(null);
    }
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Доступ и API-ключи</h1>
          <p>
            Ключи используются для <code>POST /api/v1/check</code> и{" "}
            <code>POST /api/v1/ingest</code>. Новый ключ показывается один раз.
          </p>
        </div>
        <button type="button" className="btn btn-ghost btn-small" onClick={() => void loadKeys()}>
          Обновить
        </button>
      </div>

      {isDemo && (
        <div className="banner banner-warn">
          Демо-организация: создание и отзыв API-ключей недоступны — кнопки заблокированы, сервер
          также вернёт 403.
        </div>
      )}
      {error && <div className="banner banner-danger">{error}</div>}
      {loading && (
        <div className="banner">
          <span className="spinner" /> Загружаем ключи...
        </div>
      )}

      <div className="panel-section" style={{ marginTop: 0 }}>
        <h3>Создать API-ключ</h3>
        <div className="tab-toolbar">
          <input
            type="text"
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="Название ключа, например «Интеграция с CRM»"
            style={{ maxWidth: 380 }}
            disabled={isDemo}
          />
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => void createKey()}
            disabled={creating || isDemo}
          >
            {creating && <span className="spinner" />}
            {creating ? "Создаём..." : "Создать ключ"}
          </button>
        </div>
        {createError && <div className="error-text">{createError}</div>}
        {createdKey && (
          <div className="key-reveal">
            <strong>Ключ «{createdKey.name}» создан</strong>
            <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
              Сохраните ключ сейчас — после закрытия он больше не будет показан. Префикс:{" "}
              <span className="mono">{createdKey.prefix}</span>
            </div>
            <code>{createdKey.api_key}</code>
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => void navigator.clipboard?.writeText(createdKey.api_key)}
              >
                Скопировать
              </button>
              <button
                type="button"
                className="btn btn-quiet btn-small"
                onClick={() => setCreatedKey(null)}
              >
                Я сохранил, скрыть
              </button>
            </div>
          </div>
        )}
      </div>

      <div className="panel-section">
        <h3>Ключи организации</h3>
        {keys.length === 0 ? (
          <p className="muted" style={{ fontSize: 13, margin: 0 }}>
            API-ключей пока нет.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="simple">
              <thead>
                <tr>
                  <th>Название</th>
                  <th>Префикс</th>
                  <th>Scopes</th>
                  <th>Статус</th>
                  <th>Последнее использование</th>
                  <th>Создан</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {keys.map((item) => (
                  <tr key={item.id}>
                    <td>{item.name}</td>
                    <td className="mono">{item.prefix}…</td>
                    <td>{(item.scopes ?? []).join(", ") || "—"}</td>
                    <td>
                      {item.revoked ? (
                        <span className="badge badge-danger">отозван</span>
                      ) : (
                        <span className="badge badge-ok">активен</span>
                      )}
                    </td>
                    <td>{formatDateTime(item.last_used_at)}</td>
                    <td>{formatDateTime(item.created_at)}</td>
                    <td>
                      {!item.revoked && (
                        <button
                          type="button"
                          className="btn btn-danger btn-small"
                          onClick={() => void revokeKey(item.id)}
                          disabled={revokingId === item.id || isDemo}
                        >
                          {revokingId === item.id ? "Отзываем..." : "Отозвать"}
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
    </>
  );
}
