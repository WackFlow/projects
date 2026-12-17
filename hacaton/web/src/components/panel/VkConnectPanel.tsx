import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, clearToken, fetchIntegrations, saveIntegrations } from "../../api";
import type { IntegrationsResponse, MeData } from "../../panel-types";

interface VkConnectPanelProps {
  me: MeData;
  open: boolean;
  onClose: () => void;
  onConnected: () => void;
}

export function VkConnectPanel({ me, open, onClose, onConnected }: VkConnectPanelProps) {
  const navigate = useNavigate();
  const [data, setData] = useState<IntegrationsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [groupId, setGroupId] = useState("");
  const [groupTitle, setGroupTitle] = useState("");
  const [token, setToken] = useState("");
  const [callbackSecret, setCallbackSecret] = useState("");
  const [confirmationCode, setConfirmationCode] = useState("");
  const [clearTokenFlag, setClearTokenFlag] = useState(false);
  const [clearSecret, setClearSecret] = useState(false);
  const [clearCode, setClearCode] = useState(false);

  const handleError = useCallback(
    (err: unknown, fallback: string) => {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return "";
      }
      return fallback;
    },
    [navigate],
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const response = await fetchIntegrations();
      setData(response);
      setGroupId(response.vk.group_id ?? "");
    } catch (err) {
      const message = handleError(err, "Не удалось загрузить интеграции");
      if (message) setError(message);
    } finally {
      setLoading(false);
    }
  }, [handleError]);

  useEffect(() => {
    if (open) void load();
  }, [open, load]);

  if (!open) return null;

  async function save() {
    setError("");
    setSuccess("");
    setSaving(true);
    try {
      const result = await saveIntegrations({
        vk_group_id: groupId.trim(),
        vk_group_title: groupTitle.trim() || undefined,
        vk_group_token: token.trim() || undefined,
        clear_vk_token: clearTokenFlag,
        vk_callback_secret: callbackSecret.trim() || undefined,
        clear_vk_callback_secret: clearSecret,
        vk_confirmation_code: confirmationCode.trim() || undefined,
        clear_vk_confirmation_code: clearCode,
      });
      setData(result);
      setToken("");
      setCallbackSecret("");
      setConfirmationCode("");
      setClearTokenFlag(false);
      setClearSecret(false);
      setClearCode(false);
      setSuccess(
        result.vk.connected_chat_id && result.vk.token_configured
          ? `VK-сообщество подключено (чат #${result.vk.connected_chat_id}).`
          : "Настройки VK сохранены. Добавьте токен сообщества, чтобы привязать чат.",
      );
      onConnected();
    } catch (err) {
      const message = handleError(err, "Не удалось сохранить настройки VK");
      if (message) setError(message);
    } finally {
      setSaving(false);
    }
  }

  const isDemo = Boolean(me.org?.is_demo);

  return (
    <div className="panel-section" style={{ marginTop: 12 }}>
      <div className="incident-top" style={{ marginBottom: 12 }}>
        <h3 style={{ margin: 0 }}>ВКонтакте: сообщество и Callback API</h3>
        <button type="button" className="btn btn-ghost btn-small" onClick={onClose}>
          Скрыть
        </button>
      </div>
      {isDemo && (
        <div className="banner banner-warn">
          Демо-организация не может подключать VK-сообщество — сервер вернёт 403.
        </div>
      )}
      {error && <div className="banner banner-danger">{error}</div>}
      {success && <div className="banner banner-ok">{success}</div>}
      {loading && (
        <div className="banner">
          <span className="spinner" /> Загружаем настройки VK...
        </div>
      )}
      {data && (
        <>
          <div className="inline-actions" style={{ marginTop: 0, marginBottom: 12 }}>
            <span className={data.vk.token_configured ? "badge badge-ok" : "badge"}>
              токен: {data.vk.token_configured ? "задан" : "не задан"}
            </span>
            <span className={data.vk.callback_secret_configured ? "badge badge-ok" : "badge"}>
              callback secret: {data.vk.callback_secret_configured ? "задан" : "не задан"}
            </span>
            <span className={data.vk.confirmation_code_configured ? "badge badge-ok" : "badge"}>
              код подтверждения: {data.vk.confirmation_code_configured ? "задан" : "не задан"}
            </span>
            <span className={data.vk.connected_chat_id ? "badge badge-ok" : "badge"}>
              чат: {data.vk.connected_chat_id ? `#${data.vk.connected_chat_id}` : "не привязан"}
            </span>
          </div>
          <p className="muted" style={{ marginTop: 0 }}>
            Callback URL: <code className="mono">{data.vk.callback_url}</code>. В настройках
            сообщества VK укажите событие Callback API с этим URL, вашим секретом и кодом
            подтверждения. Секреты только на запись и не возвращаются из движка.
          </p>
          <p>
            Добавьте сообщество в беседу, разрешите чтение сообщений и включите событие message_new.
            Отправьте <code>/id</code> в беседе и сравните peer_id из ответа с этим списком. Не
            вводите peer_id вместо ID сообщества.
          </p>
          <p>Привязанные peer_id:</p>
          <ul id="vk-linked-peers">
            {data.vk.linked_peer_ids.length === 0 && <li>Нет привязанных бесед</li>}
            {data.vk.linked_peer_ids.map((peer) => (
              <li key={peer}>{peer}</li>
            ))}
          </ul>
          <div className="form-grid">
            <div>
              <label className="field-label" htmlFor="vk-group-id">
                ID сообщества (число)
              </label>
              <input
                id="vk-group-id"
                type="text"
                inputMode="numeric"
                value={groupId}
                onChange={(event) => setGroupId(event.target.value)}
                placeholder="например, 123456789"
              />
            </div>
            <div>
              <label className="field-label" htmlFor="vk-group-title">
                Название чата в консоли
              </label>
              <input
                id="vk-group-title"
                type="text"
                value={groupTitle}
                onChange={(event) => setGroupTitle(event.target.value)}
                placeholder="VK сообщество"
              />
            </div>
            <div>
              <label className="field-label" htmlFor="vk-group-token">
                Токен сообщества (только запись)
              </label>
              <input
                id="vk-group-token"
                type="password"
                autoComplete="new-password"
                value={token}
                disabled={clearTokenFlag || saving}
                onChange={(event) => setToken(event.target.value)}
                placeholder={data.vk.token_configured ? "задан — пусто означает не менять" : ""}
              />
              {data.vk.token_configured && (
                <div className="checkbox-row">
                  <label>
                    <input
                      type="checkbox"
                      checked={clearTokenFlag}
                      disabled={saving}
                      onChange={(event) => {
                        setToken("");
                        setClearTokenFlag(event.target.checked);
                      }}
                    />
                    очистить токен
                  </label>
                </div>
              )}
            </div>
            <div>
              <label className="field-label" htmlFor="vk-callback-secret">
                Callback secret (только запись)
              </label>
              <input
                id="vk-callback-secret"
                type="password"
                autoComplete="new-password"
                value={callbackSecret}
                disabled={clearSecret || saving}
                onChange={(event) => setCallbackSecret(event.target.value)}
                placeholder={
                  data.vk.callback_secret_configured ? "задан — пусто означает не менять" : ""
                }
              />
              {data.vk.callback_secret_configured && (
                <label className="checkbox-row">
                  <input
                    id="vk-clear-callback-secret"
                    type="checkbox"
                    disabled={saving}
                    checked={clearSecret}
                    onChange={(event) => {
                      setCallbackSecret("");
                      setClearSecret(event.target.checked);
                    }}
                  />
                  Очистить Callback secret
                </label>
              )}
            </div>
            <div>
              <label className="field-label" htmlFor="vk-confirmation-code">
                Код подтверждения Callback (только запись)
              </label>
              <input
                id="vk-confirmation-code"
                type="password"
                autoComplete="new-password"
                value={confirmationCode}
                disabled={clearCode || saving}
                onChange={(event) => setConfirmationCode(event.target.value)}
                placeholder={
                  data.vk.confirmation_code_configured ? "задан — пусто означает не менять" : ""
                }
              />
              {data.vk.confirmation_code_configured && (
                <label className="checkbox-row">
                  <input
                    id="vk-clear-confirmation-code"
                    type="checkbox"
                    disabled={saving}
                    checked={clearCode}
                    onChange={(event) => {
                      setConfirmationCode("");
                      setClearCode(event.target.checked);
                    }}
                  />
                  Очистить код подтверждения
                </label>
              )}
            </div>
          </div>
          {data.notes?.vk && (
            <p className="muted" style={{ marginBottom: 0 }}>
              {data.notes.vk}
            </p>
          )}
          <div className="inline-actions">
            <button
              type="button"
              className="btn btn-primary btn-small"
              disabled={saving || isDemo}
              onClick={() => void save()}
            >
              {saving ? "Сохраняем..." : "Сохранить VK"}
            </button>
            <button type="button" className="btn btn-ghost btn-small" onClick={() => void load()}>
              Обновить
            </button>
          </div>
        </>
      )}
    </div>
  );
}
