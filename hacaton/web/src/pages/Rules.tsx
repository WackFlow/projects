import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api, clearToken } from "../api";
import type { PanelChat } from "../panel-types";

function parseStopWords(raw: string): string[] {
  return raw
    .split(/[,\n]/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

export function Rules() {
  const navigate = useNavigate();
  const [chats, setChats] = useState<PanelChat[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [customRules, setCustomRules] = useState("");
  const [rulesText, setRulesText] = useState("");
  const [welcomeText, setWelcomeText] = useState("");
  const [stopWords, setStopWords] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saveSuccess, setSaveSuccess] = useState("");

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
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setError(err instanceof Error ? err.message : "Не удалось загрузить чаты");
    } finally {
      setLoading(false);
    }
  }, [navigate]);

  useEffect(() => {
    void loadChats();
  }, [loadChats]);

  const selectedChat = chats.find((chat) => chat.id === selectedId) ?? null;

  useEffect(() => {
    if (!selectedChat) return;
    const st = selectedChat.settings;
    setCustomRules(st.custom_rules_text ?? "");
    setRulesText(st.rules_text ?? "");
    setWelcomeText(st.welcome_text ?? "");
    setStopWords((st.stop_words ?? []).join(", "));
    setSaveError("");
    setSaveSuccess("");
  }, [selectedChat]);

  async function save() {
    if (!selectedChat) return;
    setSaving(true);
    setSaveError("");
    setSaveSuccess("");
    try {
      const updated = await api<PanelChat>(`/api/panel/chats/${selectedChat.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          settings: {
            custom_rules_text: customRules,
            rules_text: rulesText,
            welcome_text: welcomeText,
            stop_words: parseStopWords(stopWords),
          },
        }),
      });
      setChats((prev) => prev.map((chat) => (chat.id === updated.id ? updated : chat)));
      setSaveSuccess(`Правила сохранены · policy_version ${updated.policy_version}`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setSaveError(err instanceof Error ? err.message : "Не удалось сохранить правила");
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Правила чатов</h1>
          <p>Текстовые правила, приветствие и стоп-слова для выбранного чата.</p>
        </div>
        <button type="button" className="btn btn-ghost btn-small" onClick={() => void loadChats()}>
          Обновить
        </button>
      </div>

      {error && <div className="banner banner-danger">{error}</div>}
      {loading && (
        <div className="banner">
          <span className="spinner" /> Загружаем чаты...
        </div>
      )}

      {!loading && !error && chats.length === 0 && (
        <div className="empty-state">
          <h3>Нет подключённых чатов</h3>
          <p>Чтобы задать текстовые правила, сначала подключите Telegram-чат в разделе «Чаты».</p>
          <Link to="/app/chats" className="btn btn-primary btn-small">
            Перейти к чатам
          </Link>
        </div>
      )}

      {chats.length > 0 && (
        <div className="panel-section" style={{ marginTop: 0 }}>
          <div className="form-grid">
            <div className="full">
              <label className="field-label" htmlFor="rules-chat-select">
                Чат
              </label>
              <select
                id="rules-chat-select"
                value={selectedId ?? ""}
                onChange={(event) => setSelectedId(Number(event.target.value))}
              >
                {chats.map((chat) => (
                  <option key={chat.id} value={chat.id}>
                    {chat.title || "Без названия"} · {chat.platform} / {chat.external_id}
                  </option>
                ))}
              </select>
            </div>

            {selectedChat && (
              <>
                <div className="full">
                  <div className="tag-row" style={{ marginBottom: 10 }}>
                    <span className="badge">policy_version: {selectedChat.policy_version}</span>
                    <span className="badge">режим: {selectedChat.mode}</span>
                  </div>
                </div>

                <div className="full">
                  <label className="field-label" htmlFor="rules-custom">
                    custom_rules_text — текстовые правила для LLM-судьи
                  </label>
                  <textarea
                    id="rules-custom"
                    rows={5}
                    maxLength={4000}
                    value={customRules}
                    onChange={(event) => setCustomRules(event.target.value)}
                    placeholder="Запрещено публиковать реферальные ссылки и рекламу без согласования администрации."
                  />
                </div>

                <div className="full">
                  <label className="field-label" htmlFor="rules-text">
                    rules_text — правила для участников
                  </label>
                  <textarea
                    id="rules-text"
                    rows={5}
                    value={rulesText}
                    onChange={(event) => setRulesText(event.target.value)}
                    placeholder="Текст правил, который бот показывает участникам."
                  />
                </div>

                <div className="full">
                  <label className="field-label" htmlFor="rules-welcome">
                    welcome_text — приветствие новых участников
                  </label>
                  <textarea
                    id="rules-welcome"
                    rows={3}
                    value={welcomeText}
                    onChange={(event) => setWelcomeText(event.target.value)}
                  />
                </div>

                <div className="full">
                  <label className="field-label" htmlFor="rules-stop-words">
                    stop_words — через запятую или с новой строки
                  </label>
                  <textarea
                    id="rules-stop-words"
                    rows={3}
                    value={stopWords}
                    onChange={(event) => setStopWords(event.target.value)}
                    placeholder="казино, ставки, промокод"
                  />
                </div>
              </>
            )}
          </div>

          {saveError && <div className="error-text">{saveError}</div>}
          {saveSuccess && <div className="success-text">{saveSuccess}</div>}
          {selectedChat && (
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void save()}
                disabled={saving}
              >
                {saving && <span className="spinner" />}
                {saving ? "Сохраняем..." : "Сохранить правила"}
              </button>
            </div>
          )}
        </div>
      )}
    </>
  );
}
