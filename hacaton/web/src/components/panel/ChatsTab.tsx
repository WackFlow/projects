import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ALL_CATEGORIES, ApiError, api, categoryLabel, clearToken } from "../../api";
import type { LinkCodeResponse, MeData, PanelChat } from "../../panel-types";
import { useBrandLinks } from "../../useBrand";

interface ChatsTabProps {
  me: MeData;
}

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
  const navigate = useNavigate();
  const links = useBrandLinks();
  const [chats, setChats] = useState<PanelChat[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [form, setForm] = useState<ChatForm | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saveLoading, setSaveLoading] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saveSuccess, setSaveSuccess] = useState("");
  const [linkCode, setLinkCode] = useState<LinkCodeResponse | null>(null);
  const [linkLoading, setLinkLoading] = useState(false);
  const [linkError, setLinkError] = useState("");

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
      const data = await api<{ items: PanelChat[] }>("/api/panel/chats");
      setChats(data.items);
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

  useEffect(() => {
    const chat = chats.find((item) => item.id === selectedId);
    if (chat) {
      setForm(formFromChat(chat));
      setLinkCode(null);
      setLinkError("");
      setSaveError("");
      setSaveSuccess("");
    } else {
      setForm(null);
    }
  }, [chats, selectedId]);

  const selectedChat = chats.find((item) => item.id === selectedId) ?? null;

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
    if (!selectedId || !form) return;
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
      const updated = await api<PanelChat>(`/api/panel/chats/${selectedId}`, {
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
      setForm(formFromChat(updated));
      setSaveSuccess(`Сохранено · policy_version ${updated.policy_version}`);
    } catch (err) {
      const message = handleApiError(err, "Не удалось сохранить настройки чата");
      if (message) setSaveError(message);
    } finally {
      setSaveLoading(false);
    }
  }

  async function createLinkCode() {
    if (!selectedId) return;
    setLinkError("");
    setLinkCode(null);
    setLinkLoading(true);
    try {
      const data = await api<LinkCodeResponse>(`/api/panel/chats/${selectedId}/link-code`, {
        method: "POST",
      });
      setLinkCode(data);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      if (err instanceof ApiError && err.status === 403) {
        setLinkError(err.message || "Демо-организация не может подключать реальные чаты (403)");
        return;
      }
      setLinkError(err instanceof Error ? err.message : "Не удалось выдать код подключения");
    } finally {
      setLinkLoading(false);
    }
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Чаты и правила</h1>
          <p>Подключайте чаты через Модератора и настраивайте пороги, категории и правила.</p>
        </div>
        <button type="button" className="btn btn-ghost btn-small" onClick={() => void loadChats()}>
          Обновить
        </button>
      </div>

      {me.org?.is_demo && (
        <div className="banner banner-warn">
          Демо-организация: просмотр чатов доступен, но выдача кода подключения вернёт 403.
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
            Откройте Конфигуратора @{links.configBot.username}, свяжите организацию с чатом и
            добавьте Модератора @{links.moderatorBot.username} администратором с правами удалять
            сообщения и ограничивать участников. Затем администратор чата отправит команду
            подключения.
          </p>
          <div className="inline-actions" style={{ justifyContent: "center" }}>
            <a
              href={links.configBot.url}
              target="_blank"
              rel="noreferrer"
              className="btn btn-primary btn-small"
            >
              Открыть @{links.configBot.username}
            </a>
            <a
              href={links.moderatorBot.url}
              target="_blank"
              rel="noreferrer"
              className="btn btn-ghost btn-small"
            >
              Модератор @{links.moderatorBot.username}
            </a>
            <button
              type="button"
              className="btn btn-quiet btn-small"
              onClick={() => void loadChats()}
            >
              Проверить снова
            </button>
          </div>
        </div>
      )}

      {chats.length > 0 && (
        <div className="chat-grid">
          <div className="panel-section" style={{ marginTop: 0 }}>
            <h3>Чаты организации</h3>
            <div className="chat-list">
              {chats.map((chat) => (
                <button
                  key={chat.id}
                  type="button"
                  className={chat.id === selectedId ? "active" : ""}
                  onClick={() => setSelectedId(chat.id)}
                >
                  <strong>{chat.title || "Без названия"}</strong>
                  <small>
                    {chat.platform} · {chat.external_id}
                  </small>
                  <small>
                    режим: {chat.mode} · policy v{chat.policy_version}
                  </small>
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
                    onChange={(event) => setForm({ ...form, customRulesText: event.target.value })}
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
                  disabled={saveLoading}
                >
                  {saveLoading && <span className="spinner" />}
                  {saveLoading ? "Сохраняем..." : "Сохранить настройки"}
                </button>
                <button
                  type="button"
                  className="btn btn-sage"
                  onClick={() => void createLinkCode()}
                  disabled={linkLoading}
                >
                  {linkLoading && <span className="spinner" />}
                  {linkLoading ? "Создаём код..." : "Выдать код подключения"}
                </button>
              </div>

              {linkError && <div className="error-text">{linkError}</div>}
              {linkCode && (
                <div className="link-code-box">
                  <div className="field-label" style={{ marginBottom: 4 }}>
                    Код подключения чата (одноразовый)
                  </div>
                  <div className="code">{linkCode.code}</div>
                  <div className="mt-12" style={{ fontSize: 13 }}>
                    Команда для администратора чата: <code>{linkCode.command_hint}</code>
                  </div>
                  <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                    Действует{" "}
                    {linkCode.expires_in >= 3600
                      ? `${Math.round(linkCode.expires_in / 3600)} ч.`
                      : `${Math.round(linkCode.expires_in / 60)} мин.`}
                    . Добавьте Модератора @{links.moderatorBot.username} администратором и отправьте
                    команду в чат. Код одноразовый.
                  </div>
                  <div className="inline-actions">
                    {linkCode.deep_link && (
                      <a
                        href={linkCode.deep_link}
                        target="_blank"
                        rel="noreferrer"
                        className="btn btn-accent btn-small"
                      >
                        Добавить @{links.moderatorBot.username} в чат
                      </a>
                    )}
                    <a
                      href={links.moderatorBot.url}
                      target="_blank"
                      rel="noreferrer"
                      className="btn btn-ghost btn-small"
                    >
                      Открыть @{links.moderatorBot.username}
                    </a>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </>
  );
}
