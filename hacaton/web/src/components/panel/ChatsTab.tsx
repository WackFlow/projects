import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api, clearToken, fetchIntegrations, saveIntegrations } from "../../api";
import { useConsole } from "../../layouts/ConsoleLayout";
import { chatRank, fullAccess, scopedModerator } from "../../panel-access";
import type { IntegrationsResponse, MeData, OrganizationItem, PanelChat } from "../../panel-types";
import { TelegramLinkModal } from "../TelegramLinkModal";
import { ChatAnalyst } from "./ChatAnalyst";
import { ChatStaff } from "./ChatStaff";
import { ConfirmModal } from "./ConfirmModal";
import { VkConnectPanel } from "./VkConnectPanel";
import "./ChatControls.css";

const platforms = ["Telegram", "VK", "Max"] as const;
type Platform = (typeof platforms)[number];

function MaxPanel({ onConnected }: { onConnected: () => void }) {
  const [data, setData] = useState<IntegrationsResponse | null>(null);
  const [token, setToken] = useState("");
  const [clearMaxToken, setClearMaxToken] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    void fetchIntegrations().then(setData, () => setError("Не удалось загрузить настройки Max"));
  }, []);

  async function save() {
    if ((!clearMaxToken && !token.trim()) || saving) return;
    setSaving(true);
    setSaved(false);
    setError("");
    try {
      const result = await saveIntegrations(
        clearMaxToken ? { clear_max_token: true } : { max_bot_token: token.trim() },
      );
      if (!result.ok || result.max.token_configured !== !clearMaxToken) throw new Error();
      setData((current) => ({ ...current, ...result }));
      setSaved(true);
      setToken("");
      setClearMaxToken(false);
      onConnected();
    } catch {
      setError("Не удалось сохранить настройки Max. Проверьте права и повторите попытку.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="panel-section">
      <h3>Max · Bot API</h3>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      {saved && <p role="status">Настройки Max сохранены</p>}
      {!data && !error && <p>Загружаем настройки Max…</p>}
      {data && (
        <>
          <span className="badge">Токен: {data.max.token_configured ? "задан" : "не задан"}</span>
          <span className="badge">
            Секрет вебхука: {data.max.webhook_secret_configured ? "задан" : "не задан"}
          </span>
          <p style={{ overflowWrap: "anywhere" }}>
            Bot API: <code>{data.max.api_base_url}</code> · Профиль: {data.max.profile}
          </p>
          <ol style={{ overflowWrap: "anywhere" }}>
            <li>Сохраните токен бота Max для этой организации.</li>
            <li>
              Попросите администратора настроить секрет и зарегистрировать вебхук для событий
              message_created: <code id="max-webhook-url">{data.max.webhook_url}</code>. Сохранение
              токена не регистрирует вебхук.
            </li>
            <li>Добавьте бота в чат, выдайте нужные права и отправьте тестовое сообщение.</li>
          </ol>
          <label className="field-label" htmlFor="max-token">
            Токен бота Max (только для записи)
          </label>
          <input
            id="max-token"
            type="password"
            autoComplete="new-password"
            maxLength={1000}
            disabled={saving || clearMaxToken}
            value={token}
            onChange={(event) => {
              setSaved(false);
              setToken(event.target.value);
            }}
          />
          {data.max.token_configured && (
            <label className="checkbox-row">
              <input
                id="max-clear-token"
                type="checkbox"
                disabled={saving}
                checked={clearMaxToken}
                onChange={(event) => {
                  setSaved(false);
                  setToken("");
                  setClearMaxToken(event.target.checked);
                }}
              />
              Очистить токен Max при сохранении
            </label>
          )}
          <div className="inline-actions">
            <button
              type="button"
              className="btn btn-primary btn-small"
              disabled={saving || (!clearMaxToken && !token.trim())}
              onClick={() => void save()}
            >
              Сохранить Max
            </button>
          </div>
        </>
      )}
    </section>
  );
}

export function ChatsTab({ me }: { me: MeData }) {
  const { organizations, activeOrgId } = useConsole();
  const org = organizations.find((item) => item.id === activeOrgId && item.id === me.org?.id);
  if (!org) return <div className="banner">Нет активной организации</div>;
  return <OrganizationChats key={org.id} me={me} org={org} />;
}

function OrganizationChats({ me, org }: { me: MeData; org: OrganizationItem }) {
  const navigate = useNavigate();
  const [chats, setChats] = useState<PanelChat[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [platform, setPlatform] = useState<Platform | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [staffSaving, setStaffSaving] = useState(false);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [confirmId, setConfirmId] = useState<number | null>(null);
  const [actionError, setActionError] = useState("");
  const request = useRef(0);
  const busy = loading || saving || staffSaving;
  const selected = chats.find((chat) => chat.id === selectedId);
  const admin = fullAccess(me) || me.role === "admin";
  const canAnalyze =
    (admin || me.user.is_superadmin) &&
    (org.status === "approved" || (org.is_demo && org.status === "demo"));
  const rank = selected ? chatRank(me, selected) : 0;
  const canConnect = admin && org.status === "approved" && !org.is_demo;
  const canManage =
    (canConnect || rank >= 3 || (admin && org.is_demo && org.status === "demo")) &&
    selected?.status === "active";
  const canUnlink =
    canManage &&
    canConnect &&
    org.role === "owner" &&
    selected?.platform === "telegram" &&
    /^-\d+$/.test(selected.external_id);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(""), 3500);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const handleError = useCallback(
    (err: unknown, fallback: string) => {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return "";
      }
      return err instanceof Error ? err.message : fallback;
    },
    [navigate],
  );

  const loadChats = useCallback(async () => {
    const currentRequest = ++request.current;
    setLoading(true);
    setError("");
    try {
      const data = await api<{ items: PanelChat[] }>("/api/panel/chats");
      if (currentRequest !== request.current) return;
      const items = scopedModerator(me)
        ? data.items.filter((chat) => chatRank(me, chat) > 0)
        : data.items;
      setChats(items);
      setSelectedId((current) =>
        items.some((item) => item.id === current) ? current : (items[0]?.id ?? null),
      );
    } catch (err) {
      if (currentRequest === request.current)
        setError(handleError(err, "Не удалось загрузить чаты"));
    } finally {
      if (currentRequest === request.current) setLoading(false);
    }
  }, [handleError, me]);

  useEffect(() => {
    void loadChats();
  }, [loadChats]);

  async function change(patch: { shadow_mode: boolean } | { title: string } | "unlink") {
    if (!selected || !canManage || busy) return;
    const path = `/api/panel/chats/${selected.id}`;
    setSaving(true);
    setActionError("");
    try {
      if (patch === "unlink") {
        if (!canUnlink || confirmId !== selected.id) return;
        await api(`${path}/unlink`, { method: "POST" });
        setConfirmId(null);
        setChats((items) => items.filter((item) => item.id !== selected.id));
        setToast("Чат отвязан. Для повторной привязки получите новый код.");
        await loadChats();
      } else {
        const updated = await api<PanelChat>(path, {
          method: "PATCH",
          body: JSON.stringify(patch),
        });
        setChats((items) => items.map((item) => (item.id === updated.id ? updated : item)));
        setToast("Настройки чата сохранены");
      }
    } catch (err) {
      setActionError(handleError(err, "Не удалось изменить настройки чата"));
    } finally {
      setSaving(false);
    }
  }

  const close = () => setPlatform(null);
  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Чаты и правила</h1>
          <p>
            Организация: {org.name} #{org.id}
          </p>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-small"
          disabled={busy}
          onClick={() => void loadChats()}
        >
          Обновить
        </button>
      </div>
      {canConnect ? (
        <>
          <div className="inline-actions" role="tablist" aria-label="Подключить платформу">
            {platforms.map((name) => (
              <button
                key={name}
                type="button"
                role="tab"
                id={`connect-${name}`}
                aria-selected={platform === name}
                aria-controls="connect-panel"
                className={`btn btn-small ${platform === name ? "btn-primary" : "btn-ghost"}`}
                onClick={() => setPlatform(name)}
                onKeyDown={(event) => {
                  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
                  event.preventDefault();
                  const index = platforms.indexOf(name);
                  const next =
                    event.key === "Home"
                      ? 0
                      : event.key === "End"
                        ? platforms.length - 1
                        : (index + (event.key === "ArrowLeft" ? -1 : 1) + platforms.length) %
                          platforms.length;
                  document.getElementById(`connect-${platforms[next]}`)?.focus();
                  setPlatform(platforms[next]);
                }}
              >
                {name === "Telegram"
                  ? "Подключить Telegram-чат"
                  : name === "VK"
                    ? "Подключить VK-сообщество"
                    : "Подключить Max"}
              </button>
            ))}
          </div>
          <div
            id="connect-panel"
            role="tabpanel"
            hidden={!platform}
            aria-labelledby={platform ? `connect-${platform}` : undefined}
          >
            {platform === "Telegram" && (
              <TelegramLinkModal isDemo={false} onClose={close} onConnected={loadChats} />
            )}
            {platform === "VK" && (
              <VkConnectPanel me={me} open onClose={close} onConnected={loadChats} />
            )}
            {platform === "Max" && <MaxPanel onConnected={loadChats} />}
          </div>
        </>
      ) : (
        <div className="banner banner-warn">
          {org.is_demo
            ? "Демо: изменения рангов и теневого режима остаются в песочнице. Подключение чатов недоступно."
            : scopedModerator(me)
              ? "Показаны назначенные вам чаты. Права зависят от ранга в каждом чате."
              : "Для подключения чатов нужны права администратора одобренной организации."}
        </div>
      )}
      {error && <div className="banner banner-danger">{error}</div>}
      {loading && <div className="banner">Загружаем чаты...</div>}
      {!loading && !error && !chats.length && (
        <div className="empty-state">
          <h3>Пока нет подключённых чатов</h3>
        </div>
      )}
      {!loading && !error && selected && (
        <div className="chat-grid">
          <div className="panel-section">
            <h3>Чаты организации</h3>
            <div className="chat-list">
              {chats.map((chat) => (
                <button
                  type="button"
                  key={chat.id}
                  disabled={busy}
                  aria-pressed={chat.id === selected.id}
                  className={chat.id === selected.id ? "active" : ""}
                  onClick={() => {
                    setSelectedId(chat.id);
                    setActionError("");
                    setToast("");
                    setConfirmId(null);
                  }}
                >
                  <strong>{chat.title || "Без названия"}</strong>
                  {scopedModerator(me) && <small>Ранг {chat.panel_rank}</small>}
                  <small>
                    {chat.platform} · {chat.external_id}
                  </small>
                  <small>
                    режим: {chat.mode} · v{chat.policy_version}
                  </small>
                  {(org.shadow_mode || chat.shadow_mode) && (
                    <span className="badge badge-warn">
                      Теневой · {org.shadow_mode ? "организация" : "чат"}
                    </span>
                  )}
                </button>
              ))}
            </div>
          </div>
          <div className="panel-section" key={selected.id}>
            <h3>Настройки чата #{selected.id}</h3>
            <div className="inline-actions" style={{ marginBottom: 16 }}>
              {canManage && (
                <Link className="btn btn-primary btn-small" to={`/app/rules?chat=${selected.id}`}>
                  Правила и санкции
                </Link>
              )}
              {canUnlink && (
                <button
                  type="button"
                  disabled={busy}
                  className="btn btn-ghost btn-small"
                  onClick={() => {
                    setActionError("");
                    setConfirmId(selected.id);
                  }}
                >
                  Отвязать чат
                </button>
              )}
            </div>
            {canAnalyze && <ChatAnalyst chatId={selected.id} />}
            {actionError && !confirmId && (
              <p role="alert" className="error-text">
                {actionError}
              </p>
            )}
            {canManage && (
              <section className="chat-controls" aria-label="Теневой режим">
                <div className="chat-control-line">
                  <label>
                    <input
                      id="chat-shadow"
                      type="checkbox"
                      disabled={!canManage || busy}
                      checked={!!selected.shadow_mode}
                      onChange={(event) => void change({ shadow_mode: event.target.checked })}
                    />
                    Теневой режим чата
                  </label>
                </div>
                <p className="muted">
                  Бот записывает решения без применения санкций.{" "}
                  {org.shadow_mode
                    ? "Включён для всей организации независимо от флажка чата."
                    : "Изменения применяются сразу."}
                </p>
              </section>
            )}
            {canManage ? (
              <ChatStaff
                ceiling={me.role === "owner" ? 6 : me.role === "admin" ? 4 : rank}
                canGrant={me.role === "owner" && canConnect && selected.platform === "telegram"}
                self={selected.platform === "telegram" ? String(me.user.telegram_id) : ""}
                chatId={selected.id}
                onError={handleError}
                notify={setToast}
                setSaving={setStaffSaving}
              />
            ) : (
              <p className="banner">
                Только просмотр. <Link to="/app/incidents">Инциденты и апелляции</Link>
              </p>
            )}
            {canManage && canConnect && (
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  void change({ title: String(new FormData(event.currentTarget).get("title")) });
                }}
              >
                <label htmlFor="chat-title" className="field-label">
                  Название чата
                </label>
                <input
                  id="chat-title"
                  name="title"
                  defaultValue={selected.title ?? ""}
                  maxLength={300}
                />
                <button type="submit" className="btn btn-ghost btn-small mt-12" disabled={busy}>
                  Сохранить название
                </button>
              </form>
            )}
            <ConfirmModal
              open={canUnlink && confirmId === selected.id}
              title="Отвязать Telegram-чат?"
              closeDisabled={saving}
              onClose={() => {
                setConfirmId(null);
                setActionError("");
              }}
            >
              <p>
                {selected.title} ({selected.external_id}) будет отключён от «{org.name} #{org.id}».
                Для повторного подключения понадобится новый код /link.
              </p>
              <p className="banner banner-danger">
                Настройки чата, назначения модераторов и ожидающие действия будут удалены. При
                повторной привязке история может быть недоступна: инциденты и обращения останутся в
                исходной организации.
              </p>
              {actionError && (
                <p role="alert" className="error-text">
                  {actionError}
                </p>
              )}
              <div className="inline-actions">
                <button
                  type="button"
                  className="btn btn-ghost"
                  disabled={saving}
                  onClick={() => {
                    setConfirmId(null);
                    setActionError("");
                  }}
                >
                  Отмена
                </button>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busy}
                  onClick={() => void change("unlink")}
                >
                  Подтвердить отвязку
                </button>
              </div>
            </ConfirmModal>
          </div>
        </div>
      )}
      <div role="status" className="chat-toast">
        {toast}
      </div>
    </>
  );
}
