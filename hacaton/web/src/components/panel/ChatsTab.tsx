import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ALL_CATEGORIES, ApiError, api, categoryLabel, clearToken } from "../../api";
import { useConsole } from "../../layouts/ConsoleLayout";
import type { MeData, OrganizationItem, PanelChat } from "../../panel-types";
import { ChatStaff } from "./ChatStaff";
import "./ChatControls.css";
import { TelegramLinkModal } from "../TelegramLinkModal";
import { VkConnectPanel } from "./VkConnectPanel";

interface ChatsTabProps {
  me: MeData;
}

type Chat = PanelChat & { shadow_mode: boolean };

interface ChatForm {
  title: string;
  mode: string;
  reviewThreshold: number;
  blockThreshold: number;
  enabledCategories: string[];
  customRulesText: string;
  rulesText: string;
  welcomeText: string;
  stopWords: string;
  punishmentMatrix: string;
  linkPolicy: string;
  antiraid: string;
}

function formFromChat(chat: PanelChat): ChatForm {
  const st = chat.settings;
  return {
    title: chat.title ?? "",
    mode: chat.mode || "review",
    reviewThreshold: st.review_threshold ?? 40,
    blockThreshold: st.block_threshold ?? 70,
    enabledCategories: st.enabled_categories ?? [...ALL_CATEGORIES],
    customRulesText: st.custom_rules_text ?? "",
    rulesText: st.rules_text ?? "",
    welcomeText: st.welcome_text ?? "",
    stopWords: (st.stop_words ?? []).join(", "),
    punishmentMatrix: JSON.stringify(st.punishment_matrix ?? {}, null, 2),
    linkPolicy: JSON.stringify(st.link_policy ?? {}, null, 2),
    antiraid: JSON.stringify(st.antiraid ?? {}, null, 2),
  };
}

function parseObjectJson(label: string, raw: string): Record<string, unknown> | string | null {
  if (!raw.trim()) return {};
  try {
    const parsed = JSON.parse(raw);
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
      return `${label}: ожидается JSON-объект`;
    }
    return parsed as Record<string, unknown>;
  } catch {
    return `${label}: некорректный JSON`;
  }
}

function parseStopWords(raw: string): string[] {
  return raw
    .split(/[,\n]/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

export function ChatsTab({ me }: ChatsTabProps) {
  const { organizations, activeOrgId } = useConsole();
  const org = organizations.find((item) => item.id === activeOrgId && item.id === me.org?.id);
  if (!org) return <div className="banner">Нет активной организации</div>;
  return <OrganizationChats key={org.id} me={me} org={org} />;
}

function OrganizationChats({
  me,
  org,
}: ChatsTabProps & { org: OrganizationItem & { shadow_mode?: boolean } }) {
  const navigate = useNavigate();
  const [chats, setChats] = useState<Chat[]>([]);
  const [shadowChanges, setShadowChanges] = useState<Record<number, boolean>>({});
  const [shadowSaving, setShadowSaving] = useState(false);
  const [staffSaving, setStaffSaving] = useState(false);
  const [shadowError, setShadowError] = useState("");
  const [toast, setToast] = useState("");
  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(""), 3500);
    return () => window.clearTimeout(timer);
  }, [toast]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [form, setForm] = useState<ChatForm | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saveLoading, setSaveLoading] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saveSuccess, setSaveSuccess] = useState("");
  const [linkModalOpen, setLinkModalOpen] = useState(false);
  const [vkPanelOpen, setVkPanelOpen] = useState(false);

  const handleApiError = useCallback(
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
    setLoading(true);
    setError("");
    try {
      const data = await api<{ items: Chat[] }>("/api/panel/chats");
      setChats(data.items);
      setShadowChanges({});
      setSaveSuccess("");
      setSelectedId((current) => {
        if (current !== null && data.items.some((chat) => chat.id === current)) return current;
        return data.items[0]?.id ?? null;
      });
    } catch (err) {
      const message = handleApiError(err, "Не удалось загрузить чаты");
      if (message) setError(message);
    } finally {
      setLoading(false);
    }
  }, [handleApiError]);

  useEffect(() => {
    void loadChats();
  }, [loadChats]);

  const selectedChat = chats.find((item) => item.id === selectedId) ?? null;
  const shadow = (chat: Chat) => shadowChanges[chat.id] ?? chat.shadow_mode;
  const canManage =
    (org.role === "owner" || org.role === "admin") &&
    (org.status === "approved" || (org.is_demo && org.status === "demo")) &&
    selectedChat?.status === "active";
  const canEdit = canManage && !org.is_demo;
  const busy = loading || saveLoading || shadowSaving || staffSaving;

  useEffect(() => {
    const chat = selectedChat;
    setShadowError("");
    if (chat) {
      setForm(formFromChat(chat));
      setSaveError("");
    } else {
      setForm(null);
    }
  }, [selectedChat]);

  async function toggleShadow() {
    if (!selectedChat || !canManage || busy) return;
    setShadowSaving(true);
    setShadowError("");
    try {
      const updated = await api<Chat>(`/api/panel/chats/${selectedChat.id}`, {
        method: "PATCH",
        body: JSON.stringify({ shadow_mode: !shadow(selectedChat) }),
      });
      setShadowChanges((prev) => ({ ...prev, [updated.id]: updated.shadow_mode }));
      setToast(
        updated.shadow_mode
          ? "Теневой режим чата включён"
          : org.shadow_mode
            ? "Настройка чата отключена. Действует режим организации"
            : "Теневой режим чата выключен",
      );
    } catch (err) {
      setShadowError(handleApiError(err, "Не удалось изменить теневой режим. Повторите попытку."));
    } finally {
      setShadowSaving(false);
    }
  }

  function toggleCategory(category: string) {
    if (!form) return;
    const exists = form.enabledCategories.includes(category);
    setForm({
      ...form,
      enabledCategories: exists
        ? form.enabledCategories.filter((item) => item !== category)
        : [...form.enabledCategories, category],
    });
  }

  async function saveChat() {
    if (!selectedId || !form || !canEdit || busy) return;
    setSaveError("");
    setSaveSuccess("");
    const review = Number(form.reviewThreshold);
    const block = Number(form.blockThreshold);
    if (!Number.isInteger(review) || !Number.isInteger(block) || review < 0 || block > 100) {
      setSaveError("Пороги должны быть целыми числами в диапазоне 0..100");
      return;
    }
    if (review > block) {
      setSaveError("Порог review не может быть больше порога block");
      return;
    }
    const punishment = parseObjectJson("punishment_matrix", form.punishmentMatrix);
    if (typeof punishment === "string") {
      setSaveError(punishment);
      return;
    }
    const linkPolicy = parseObjectJson("link_policy", form.linkPolicy);
    if (typeof linkPolicy === "string") {
      setSaveError(linkPolicy);
      return;
    }
    const antiraid = parseObjectJson("antiraid", form.antiraid);
    if (typeof antiraid === "string") {
      setSaveError(antiraid);
      return;
    }
    setSaveLoading(true);
    try {
      const updated = await api<Chat>(`/api/panel/chats/${selectedId}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: form.title,
          mode: form.mode,
          settings: {
            review_threshold: review,
            block_threshold: block,
            enabled_categories: form.enabledCategories,
            custom_rules_text: form.customRulesText,
            rules_text: form.rulesText,
            welcome_text: form.welcomeText,
            stop_words: parseStopWords(form.stopWords),
            punishment_matrix: punishment,
            link_policy: linkPolicy,
            antiraid,
          },
        }),
      });
      setChats((prev) => prev.map((chat) => (chat.id === updated.id ? updated : chat)));
      setShadowChanges((prev) => ({ ...prev, [updated.id]: updated.shadow_mode }));
      setSaveSuccess(`Сохранено · policy_version ${updated.policy_version}`);
    } catch (err) {
      const message = handleApiError(err, "Не удалось сохранить настройки чата");
      if (message) setSaveError(message);
    } finally {
      setSaveLoading(false);
    }
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Чаты и правила</h1>
          <p>Подключайте чаты через Модератора и настраивайте пороги, категории и правила.</p>
        </div>
        <div className="inline-actions" style={{ marginTop: 0 }}>
          <button
            type="button"
            className="btn btn-primary btn-small"
            onClick={() => setLinkModalOpen(true)}
          >
            Подключить Telegram-чат
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={() => setVkPanelOpen((value) => !value)}
          >
            Подключить VK-сообщество
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-small"
            disabled={busy}
            onClick={() => void loadChats()}
          >
            Обновить
          </button>
        </div>
      </div>

      <VkConnectPanel
        me={me}
        open={vkPanelOpen}
        onClose={() => setVkPanelOpen(false)}
        onConnected={() => void loadChats()}
      />

      {me.org?.is_demo && (
        <div className="banner banner-warn">
          Демо: изменения рангов и теневого режима остаются в песочнице. Подключение чатов
          недоступно.
        </div>
      )}
      {error && <div className="banner banner-danger">{error}</div>}
      {loading && (
        <div className="banner">
          <span className="spinner" /> Загружаем чаты...
        </div>
      )}

      {!loading && !error && chats.length === 0 && (
        <div className="empty-state">
          <h3>Пока нет подключённых чатов</h3>
          <p>
            Подключение выполняется в три шага: добавить бота-модератора администратором в группу,
            сгенерировать одноразовый код и подтвердить подключение. Конфигуратор не обязателен.
          </p>
          <div className="inline-actions" style={{ justifyContent: "center" }}>
            <button
              type="button"
              className="btn btn-primary btn-small"
              onClick={() => setLinkModalOpen(true)}
            >
              Подключить Telegram-чат
            </button>
            <button
              type="button"
              className="btn btn-ghost btn-small"
              onClick={() => void loadChats()}
            >
              Проверить снова
            </button>
          </div>
        </div>
      )}

      {!loading && !error && chats.length > 0 && (
        <div className="chat-grid">
          <div className="panel-section" style={{ marginTop: 0 }}>
            <h3>Чаты организации</h3>
            <div className="chat-list">
              {chats.map((chat) => (
                <button
                  key={chat.id}
                  type="button"
                  className={chat.id === selectedId ? "active" : ""}
                  disabled={busy}
                  aria-pressed={chat.id === selectedId}
                  onClick={() => {
                    setSelectedId(chat.id);
                    setSaveSuccess("");
                    setToast("");
                  }}
                >
                  <strong>{chat.title || "Без названия"}</strong>
                  <small>
                    {chat.platform} · {chat.external_id}
                  </small>
                  <small>
                    режим: {chat.mode} · v{chat.policy_version}
                  </small>
                  {(org.shadow_mode || shadow(chat)) && (
                    <span className="badge badge-warn">
                      Теневой · {org.shadow_mode ? "организация" : "чат"}
                    </span>
                  )}
                </button>
              ))}
            </div>
          </div>

          {selectedChat && form && (
            <div className="panel-section" style={{ marginTop: 0 }}>
              <div className="incident-top" style={{ marginBottom: 12 }}>
                <h3 style={{ margin: 0 }}>Настройки чата #{selectedChat.id}</h3>
                <span className="badge">policy_version: {selectedChat.policy_version}</span>
              </div>

              <section className="chat-controls" aria-label="Теневой режим">
                <div className="chat-control-line">
                  <label htmlFor="chat-shadow">
                    <input
                      id="chat-shadow"
                      type="checkbox"
                      checked={shadow(selectedChat)}
                      disabled={!canManage || busy}
                      onChange={() => void toggleShadow()}
                      aria-describedby="chat-shadow-help chat-shadow-status"
                    />{" "}
                    Теневой режим чата
                  </label>
                  <span
                    id="chat-shadow-status"
                    className={`badge ${org.shadow_mode || shadow(selectedChat) ? "badge-warn" : ""}`}
                    aria-live="polite"
                  >
                    {shadowSaving
                      ? "Сохраняем…"
                      : org.shadow_mode
                        ? "Включён для всей организации"
                        : shadow(selectedChat)
                          ? "Включён для чата"
                          : "Выключен"}
                  </span>
                </div>
                <p id="chat-shadow-help" className="muted">
                  В теневом режиме бот записывает решения без применения санкций.{" "}
                  {org.shadow_mode
                    ? "Режим организации действует даже при выключенном флажке чата."
                    : "Изменения применяются сразу."}
                </p>
                {shadowError && (
                  <p role="alert" className="error-text">
                    {shadowError}
                  </p>
                )}
              </section>
              {canManage ? (
                <ChatStaff
                  key={selectedChat.id}
                  chatId={selectedChat.id}
                  onError={handleApiError}
                  notify={setToast}
                  setSaving={setStaffSaving}
                />
              ) : (
                <p className="banner">
                  {selectedChat.status !== "active"
                    ? "Ранги и настройки доступны только для активных чатов."
                    : "Управлять рангами и настройками могут владелец и администраторы одобренной организации."}
                </p>
              )}
              <fieldset className="chat-policy" disabled={!canEdit || saveLoading}>
                <legend>Правила чата</legend>
                <div className="form-grid">
                  <div className="full">
                    <label className="field-label" htmlFor="chat-title">
                      Название чата
                    </label>
                    <input
                      id="chat-title"
                      type="text"
                      value={form.title}
                      onChange={(event) => setForm({ ...form, title: event.target.value })}
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor="chat-mode">
                      Режим
                    </label>
                    <select
                      id="chat-mode"
                      value={form.mode}
                      onChange={(event) => setForm({ ...form, mode: event.target.value })}
                    >
                      <option value="off">off — только наблюдение</option>
                      <option value="review">review — отправлять на проверку</option>
                      <option value="auto">auto — автоматические действия</option>
                    </select>
                  </div>
                  <div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}>
                    <div>
                      <label className="field-label" htmlFor="chat-review">
                        review_threshold
                      </label>
                      <input
                        id="chat-review"
                        type="number"
                        min={0}
                        max={100}
                        value={form.reviewThreshold}
                        onChange={(event) =>
                          setForm({ ...form, reviewThreshold: Number(event.target.value) })
                        }
                      />
                    </div>
                    <div>
                      <label className="field-label" htmlFor="chat-block">
                        block_threshold
                      </label>
                      <input
                        id="chat-block"
                        type="number"
                        min={0}
                        max={100}
                        value={form.blockThreshold}
                        onChange={(event) =>
                          setForm({ ...form, blockThreshold: Number(event.target.value) })
                        }
                      />
                    </div>
                  </div>

                  <div className="full">
                    <span className="field-label">enabled_categories</span>
                    <div className="cat-check-grid">
                      {ALL_CATEGORIES.map((category) => (
                        <label key={category}>
                          <input
                            type="checkbox"
                            checked={form.enabledCategories.includes(category)}
                            onChange={() => toggleCategory(category)}
                          />
                          {categoryLabel(category)}
                        </label>
                      ))}
                    </div>
                  </div>

                  <div className="full">
                    <label className="field-label" htmlFor="chat-custom-rules">
                      custom_rules_text — текстовые правила чата
                    </label>
                    <textarea
                      id="chat-custom-rules"
                      rows={4}
                      maxLength={4000}
                      value={form.customRulesText}
                      onChange={(event) =>
                        setForm({ ...form, customRulesText: event.target.value })
                      }
                      placeholder="Например: запрещено публиковать реферальные ссылки и рекламу без согласования."
                    />
                  </div>

                  <div className="full">
                    <label className="field-label" htmlFor="chat-rules">
                      rules_text — текст правил для участников
                    </label>
                    <textarea
                      id="chat-rules"
                      rows={4}
                      value={form.rulesText}
                      onChange={(event) => setForm({ ...form, rulesText: event.target.value })}
                      placeholder="Правила, которые бот показывает по команде /rules"
                    />
                  </div>

                  <div className="full">
                    <label className="field-label" htmlFor="chat-welcome">
                      welcome_text
                    </label>
                    <textarea
                      id="chat-welcome"
                      rows={3}
                      value={form.welcomeText}
                      onChange={(event) => setForm({ ...form, welcomeText: event.target.value })}
                      placeholder="Приветственное сообщение для новых участников"
                    />
                  </div>

                  <div className="full">
                    <label className="field-label" htmlFor="chat-stop-words">
                      stop_words — через запятую или с новой строки
                    </label>
                    <textarea
                      id="chat-stop-words"
                      rows={3}
                      value={form.stopWords}
                      onChange={(event) => setForm({ ...form, stopWords: event.target.value })}
                      placeholder="казино, ставки, промокод"
                    />
                  </div>
                </div>

                <details className="mt-16">
                  <summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>
                    Расширенные JSON-настройки: punishment_matrix, link_policy, antiraid
                  </summary>
                  <div className="stack mt-12">
                    <div>
                      <label className="field-label" htmlFor="chat-matrix">
                        punishment_matrix
                      </label>
                      <textarea
                        id="chat-matrix"
                        rows={4}
                        value={form.punishmentMatrix}
                        onChange={(event) =>
                          setForm({ ...form, punishmentMatrix: event.target.value })
                        }
                      />
                    </div>
                    <div>
                      <label className="field-label" htmlFor="chat-link-policy">
                        link_policy
                      </label>
                      <textarea
                        id="chat-link-policy"
                        rows={4}
                        value={form.linkPolicy}
                        onChange={(event) => setForm({ ...form, linkPolicy: event.target.value })}
                      />
                    </div>
                    <div>
                      <label className="field-label" htmlFor="chat-antiraid">
                        antiraid
                      </label>
                      <textarea
                        id="chat-antiraid"
                        rows={4}
                        value={form.antiraid}
                        onChange={(event) => setForm({ ...form, antiraid: event.target.value })}
                      />
                    </div>
                  </div>
                </details>

                {saveError && <div className="error-text">{saveError}</div>}
                {saveSuccess && <div className="success-text">{saveSuccess}</div>}
                <div className="inline-actions">
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => void saveChat()}
                    disabled={!canEdit || busy}
                  >
                    {saveLoading && <span className="spinner" />}
                    {saveLoading ? "Сохраняем..." : "Сохранить настройки"}
                  </button>
                  <button
                    type="button"
                    className="btn btn-sage"
                    onClick={() => setLinkModalOpen(true)}
                  >
                    Подключить Telegram-чат
                  </button>
                </div>
              </fieldset>
            </div>
          )}
        </div>
      )}

      <div role="status" className="chat-toast">
        {toast}
      </div>
      <TelegramLinkModal
        open={linkModalOpen}
        isDemo={Boolean(me.org?.is_demo)}
        onClose={() => setLinkModalOpen(false)}
        onConnected={() => void loadChats()}
      />
    </>
  );
}
