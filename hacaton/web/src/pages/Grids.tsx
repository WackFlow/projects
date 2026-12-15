import type { FormEvent } from "react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  ALL_CATEGORIES,
  ApiError,
  api,
  applyGridPolicy,
  categoryLabel,
  clearToken,
  createGrid,
  deleteGrid,
  fetchGrids,
  gridGban,
  gridGunban,
  updateGrid,
} from "../api";
import { useConsole } from "../layouts/ConsoleLayout";
import type { ChatGrid, GridApplyPolicyPayload, PanelChat } from "../panel-types";

const MODE_LABELS: Record<string, string> = {
  off: "off — выключено",
  review: "review — ручная проверка",
  auto: "auto — автомодерация",
};

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return err.message || `Ошибка ${err.status}`;
  }
  return err instanceof Error ? err.message : "Не удалось выполнить запрос";
}

export function Grids() {
  const navigate = useNavigate();
  const { me } = useConsole();
  const isDemo = Boolean(me.org?.is_demo);

  const [chats, setChats] = useState<PanelChat[]>([]);
  const [grids, setGrids] = useState<ChatGrid[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [selectedChatIds, setSelectedChatIds] = useState<number[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [busy, setBusy] = useState(false);

  const [newName, setNewName] = useState("");
  const [newDescription, setNewDescription] = useState("");
  const [newChatIds, setNewChatIds] = useState<number[]>([]);

  const [mode, setMode] = useState("review");
  const [reviewThreshold, setReviewThreshold] = useState(40);
  const [blockThreshold, setBlockThreshold] = useState(70);
  const [categories, setCategories] = useState<string[]>([...ALL_CATEGORIES]);
  const [customRules, setCustomRules] = useState("");
  const [rulesText, setRulesText] = useState("");

  const [gbanUserId, setGbanUserId] = useState("");
  const [gbanUsername, setGbanUsername] = useState("");
  const [gbanReason, setGbanReason] = useState("Глобальный бан сетки");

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
      const [chatsData, gridsData] = await Promise.all([
        api<{ items: PanelChat[] }>("/api/panel/chats"),
        fetchGrids(),
      ]);
      setChats(chatsData.items);
      setGrids(gridsData);
      setSelectedId((current) => {
        if (current !== null && gridsData.some((grid) => grid.id === current)) return current;
        return gridsData[0]?.id ?? null;
      });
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

  const selectedGrid = useMemo(
    () => grids.find((grid) => grid.id === selectedId) ?? null,
    [grids, selectedId],
  );

  useEffect(() => {
    const grid = grids.find((item) => item.id === selectedId) ?? null;
    if (!grid) {
      setSelectedChatIds([]);
      return;
    }
    setSelectedChatIds(grid.chats.map((item) => item.id));
    const sample = grid.chats[0];
    if (sample) {
      setMode(sample.mode);
      setReviewThreshold(sample.review_threshold);
      setBlockThreshold(sample.block_threshold);
      setCategories(
        sample.enabled_categories.length > 0 ? [...sample.enabled_categories] : [...ALL_CATEGORIES],
      );
    }
    setCustomRules("");
    setRulesText("");
    setSuccess("");
  }, [grids, selectedId]);

  function toggleId(list: number[], id: number): number[] {
    return list.includes(id) ? list.filter((item) => item !== id) : [...list, id];
  }

  async function onCreate(event: FormEvent) {
    event.preventDefault();
    setError("");
    setSuccess("");
    if (!newName.trim()) {
      setError("Укажите название сетки");
      return;
    }
    setBusy(true);
    try {
      const created = await createGrid({
        name: newName.trim(),
        description: newDescription.trim(),
        chat_ids: newChatIds,
      });
      setNewName("");
      setNewDescription("");
      setNewChatIds([]);
      setSelectedId(created.id);
      setSuccess(`Сетка «${created.name}» создана · чатов: ${created.chats_count}`);
      await load();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function onSaveMembership() {
    if (!selectedGrid) return;
    setError("");
    setSuccess("");
    setBusy(true);
    try {
      const updated = await updateGrid(selectedGrid.id, { chat_ids: selectedChatIds });
      setSuccess(`Состав сетки обновлён · чатов: ${updated.chats_count}`);
      await load();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function onApplyPolicy() {
    if (!selectedGrid) return;
    setError("");
    setSuccess("");
    const payload: GridApplyPolicyPayload = {
      mode,
      review_threshold: Number(reviewThreshold),
      block_threshold: Number(blockThreshold),
      enabled_categories: categories,
      custom_rules_text: customRules,
      rules_text: rulesText,
    };
    setBusy(true);
    try {
      const result = await applyGridPolicy(selectedGrid.id, payload);
      setSuccess(
        `Политика применена к ${result.applied} чатам · версии ${Object.values(result.policy_versions).join(", ")}`,
      );
      await load();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function onGban() {
    if (!selectedGrid) return;
    setError("");
    setSuccess("");
    if (!gbanUserId.trim()) {
      setError("Укажите user_id или @username нарушителя");
      return;
    }
    setBusy(true);
    try {
      const result = await gridGban(selectedGrid.id, {
        user_id: gbanUserId.trim(),
        username: gbanUsername.trim() || undefined,
        reason: gbanReason.trim() || undefined,
      });
      setSuccess(
        `gban для ${result.user_id}: создано ${result.executions} заданий ActionExecution в сетке`,
      );
      setGbanUserId("");
      setGbanUsername("");
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function onGunban() {
    if (!selectedGrid) return;
    setError("");
    setSuccess("");
    if (!gbanUserId.trim()) {
      setError("Укажите user_id для снятия gban");
      return;
    }
    setBusy(true);
    try {
      const result = await gridGunban(selectedGrid.id, { user_id: gbanUserId.trim() });
      setSuccess(
        `gban снят для ${result.user_id}: удалено записей ${result.removed_entries}, заданий ${result.executions}`,
      );
      setGbanUserId("");
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function onDeleteGrid() {
    if (!selectedGrid) return;
    if (!window.confirm(`Удалить сетку «${selectedGrid.name}»? Чаты будут отвязаны.`)) return;
    setError("");
    setSuccess("");
    setBusy(true);
    try {
      const result = await deleteGrid(selectedGrid.id);
      setSuccess(`Сетка удалена · отвязано чатов: ${result.detached_chat_ids?.length ?? 0}`);
      setSelectedId(null);
      await load();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setBusy(false);
    }
  }

  function toggleCategory(category: string) {
    setCategories((current) =>
      current.includes(category)
        ? current.filter((item) => item !== category)
        : [...current, category],
    );
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Сетки чатов</h1>
          <p>
            Объединяйте Telegram-чаты и VK-сообщества в папки площадок, применяйте политику массово
            и блокируйте нарушителей через gban в рамках сетки.
          </p>
        </div>
        <button type="button" className="btn btn-ghost btn-small" onClick={() => void load()}>
          Обновить
        </button>
      </div>

      {isDemo && (
        <div className="banner banner-warn">
          Демо-организация: просмотр сеток доступен, но создание и изменения вернут 403.
        </div>
      )}
      {error && <div className="banner banner-danger">{error}</div>}
      {success && <div className="banner banner-success">{success}</div>}
      {loading && (
        <div className="banner">
          <span className="spinner" /> Загружаем сетки чатов...
        </div>
      )}

      <div className="profile-grid">
        <div className="glass-card">
          <h2>Новая сетка</h2>
          <form onSubmit={(event) => void onCreate(event)}>
            <div className="form-row">
              <label className="field-label" htmlFor="grid-new-name">
                Название
              </label>
              <input
                id="grid-new-name"
                value={newName}
                onChange={(event) => setNewName(event.target.value)}
                placeholder="Например, Сетка продаж"
                maxLength={200}
              />
            </div>
            <div className="form-row">
              <label className="field-label" htmlFor="grid-new-description">
                Описание
              </label>
              <input
                id="grid-new-description"
                value={newDescription}
                onChange={(event) => setNewDescription(event.target.value)}
                placeholder="Telegram и VK сообщества проекта"
                maxLength={500}
              />
            </div>
            <div className="form-row">
              <span className="field-label">Чаты в сетке</span>
              {chats.length === 0 ? (
                <p className="muted">Сначала подключите хотя бы один чат.</p>
              ) : (
                <div className="cat-check-grid" style={{ gridTemplateColumns: "1fr" }}>
                  {chats.map((chat) => (
                    <label key={chat.id} className="checkbox-row">
                      <input
                        type="checkbox"
                        checked={newChatIds.includes(chat.id)}
                        onChange={() => setNewChatIds((current) => toggleId(current, chat.id))}
                      />
                      <span>
                        [{chat.platform}] {chat.title || chat.external_id}
                        {chat.network_id ? (
                          <span className="muted"> · уже в сетке #{chat.network_id}</span>
                        ) : null}
                      </span>
                    </label>
                  ))}
                </div>
              )}
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy || isDemo}>
              Создать сетку
            </button>
          </form>

          <h2 className="mt-20">Список сеток</h2>
          {grids.length === 0 ? (
            <p className="muted">Сеток пока нет.</p>
          ) : (
            <div className="inline-actions" style={{ justifyContent: "flex-start" }}>
              {grids.map((grid) => (
                <button
                  key={grid.id}
                  type="button"
                  className={
                    grid.id === selectedId ? "btn btn-primary btn-small" : "btn btn-ghost btn-small"
                  }
                  onClick={() => setSelectedId(grid.id)}
                >
                  {grid.name} · {grid.chats_count}
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="glass-card">
          {!selectedGrid ? (
            <p className="muted">Выберите сетку слева или создайте новую.</p>
          ) : (
            <>
              <div className="incident-top" style={{ marginBottom: 14 }}>
                <div>
                  <h2 style={{ margin: 0 }}>{selectedGrid.name}</h2>
                  <p className="muted" style={{ margin: "4px 0 0" }}>
                    {selectedGrid.description || "Без описания"} · чатов: {selectedGrid.chats_count}
                  </p>
                </div>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  onClick={() => void onDeleteGrid()}
                  disabled={busy || isDemo}
                >
                  Удалить сетку
                </button>
              </div>

              <h3>Состав сетки</h3>
              {grids.length > 0 && (
                <div className="cat-check-grid" style={{ gridTemplateColumns: "1fr" }}>
                  {chats.map((chat) => (
                    <label key={chat.id} className="checkbox-row">
                      <input
                        type="checkbox"
                        checked={selectedChatIds.includes(chat.id)}
                        onChange={() => setSelectedChatIds((current) => toggleId(current, chat.id))}
                      />
                      <span>
                        [{chat.platform}] {chat.title || chat.external_id}
                        <span className="muted"> · {chat.mode}</span>
                      </span>
                    </label>
                  ))}
                </div>
              )}
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => void onSaveMembership()}
                disabled={busy || isDemo}
              >
                Сохранить состав
              </button>

              <h3 className="mt-20">Массовая политика</h3>
              <div className="form-grid">
                <div className="form-row">
                  <label className="field-label" htmlFor="grid-mode">
                    Режим
                  </label>
                  <select
                    id="grid-mode"
                    value={mode}
                    onChange={(event) => setMode(event.target.value)}
                  >
                    {Object.entries(MODE_LABELS).map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="form-row">
                  <label className="field-label" htmlFor="grid-review">
                    Порог review
                  </label>
                  <input
                    id="grid-review"
                    type="number"
                    min={0}
                    max={100}
                    value={reviewThreshold}
                    onChange={(event) => setReviewThreshold(Number(event.target.value))}
                  />
                </div>
                <div className="form-row">
                  <label className="field-label" htmlFor="grid-block">
                    Порог block
                  </label>
                  <input
                    id="grid-block"
                    type="number"
                    min={0}
                    max={100}
                    value={blockThreshold}
                    onChange={(event) => setBlockThreshold(Number(event.target.value))}
                  />
                </div>
              </div>
              <div className="form-row">
                <span className="field-label">Категории</span>
                <div className="cat-check-grid" style={{ gridTemplateColumns: "1fr" }}>
                  {ALL_CATEGORIES.map((category) => (
                    <label key={category} className="checkbox-row">
                      <input
                        type="checkbox"
                        checked={categories.includes(category)}
                        onChange={() => toggleCategory(category)}
                      />
                      <span>{categoryLabel(category)}</span>
                    </label>
                  ))}
                </div>
              </div>
              <div className="form-row">
                <label className="field-label" htmlFor="grid-custom-rules">
                  Правила чата (custom rules)
                </label>
                <textarea
                  id="grid-custom-rules"
                  rows={3}
                  value={customRules}
                  onChange={(event) => setCustomRules(event.target.value)}
                  placeholder="Единые правила для всех чатов сетки"
                />
              </div>
              <div className="form-row">
                <label className="field-label" htmlFor="grid-rules-text">
                  Текст для LLM-судьи
                </label>
                <textarea
                  id="grid-rules-text"
                  rows={4}
                  value={rulesText}
                  onChange={(event) => setRulesText(event.target.value)}
                  placeholder="Дополнительные инструкции для всех чатов сетки"
                />
              </div>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void onApplyPolicy()}
                disabled={busy || isDemo}
              >
                Применить политику к сетке
              </button>

              <h3 className="mt-20">Глобальная блокировка (gban)</h3>
              <div className="form-grid">
                <div className="form-row">
                  <label className="field-label" htmlFor="grid-gban-user">
                    User ID или @username
                  </label>
                  <input
                    id="grid-gban-user"
                    value={gbanUserId}
                    onChange={(event) => setGbanUserId(event.target.value)}
                    placeholder="777 или @troll"
                  />
                </div>
                <div className="form-row">
                  <label className="field-label" htmlFor="grid-gban-username">
                    Username (необязательно)
                  </label>
                  <input
                    id="grid-gban-username"
                    value={gbanUsername}
                    onChange={(event) => setGbanUsername(event.target.value)}
                    placeholder="troll"
                  />
                </div>
                <div className="form-row">
                  <label className="field-label" htmlFor="grid-gban-reason">
                    Причина
                  </label>
                  <input
                    id="grid-gban-reason"
                    value={gbanReason}
                    onChange={(event) => setGbanReason(event.target.value)}
                  />
                </div>
              </div>
              <div className="inline-actions" style={{ justifyContent: "flex-start" }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => void onGban()}
                  disabled={busy || isDemo}
                >
                  Забанить во всей сетке
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => void onGunban()}
                  disabled={busy || isDemo}
                >
                  Снять gban
                </button>
              </div>
              <p className="muted">
                gban создаёт записи ActionExecution для каждого чата сетки и сохраняет правило
                блокировки в рамках сетки/организации. Каждое действие фиксируется в журнале.
              </p>
            </>
          )}
        </div>
      </div>
    </>
  );
}
