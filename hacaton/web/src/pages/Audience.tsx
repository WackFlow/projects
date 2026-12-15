import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ApiError,
  api,
  clearToken,
  exportAudienceCsv,
  exportAudienceJson,
  exportIncidentsCsv,
  fetchAudience,
  rollbackAudience,
  rollbackPreview,
} from "../api";
import { ConfirmModal } from "../components/panel/ConfirmModal";
import { formatDateTime } from "../format";
import { useConsole } from "../layouts/ConsoleLayout";
import type {
  AudienceResponse,
  PanelChat,
  RollbackPreviewResponse,
  RollbackResult,
} from "../panel-types";

const AUDIENCE_NOTE =
  "Telegram Bot API не отдаёт исторических подписчиков до подключения бота — в выгрузке только зафиксированные после подключения события.";

const DAYS_OPTIONS = [1, 7, 30];

const WINDOW_OPTIONS: { value: string; label: string }[] = [
  { value: "15", label: "Последние 15 минут" },
  { value: "60", label: "Последний час (60 минут)" },
  { value: "1440", label: "Последние 24 часа" },
  { value: "custom", label: "Своё окно, минут" },
];

type ExportKind = "audience-csv" | "incidents-csv" | "audience-json";

function riskBadgeClass(score: number): string {
  if (score >= 70) return "badge badge-danger";
  if (score >= 40) return "badge badge-warn";
  return "badge badge-ok";
}

function userLabel(item: { username: string | null; user_id: string }): string {
  return item.username ? `@${item.username}` : `id ${item.user_id}`;
}

interface PreviewRequest {
  chat_id: number;
  invite_link: string | null;
  window_minutes: number;
}

export function Audience() {
  const navigate = useNavigate();
  const { me } = useConsole();
  const isDemo = Boolean(me.org?.is_demo);

  const [chats, setChats] = useState<PanelChat[]>([]);
  const [selectedChatId, setSelectedChatId] = useState<number | null>(null);
  const [chatsLoading, setChatsLoading] = useState(true);
  const [chatsError, setChatsError] = useState("");

  const [days, setDays] = useState(7);
  const [data, setData] = useState<AudienceResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [exporting, setExporting] = useState<ExportKind | null>(null);
  const [exportError, setExportError] = useState("");
  const [exportSuccess, setExportSuccess] = useState("");

  const [rollbackOpen, setRollbackOpen] = useState(false);
  const [linkChoice, setLinkChoice] = useState("");
  const [windowChoice, setWindowChoice] = useState("60");
  const [customMinutes, setCustomMinutes] = useState("60");
  const [previewing, setPreviewing] = useState(false);
  const [preview, setPreview] = useState<RollbackPreviewResponse | null>(null);
  const [previewRequest, setPreviewRequest] = useState<PreviewRequest | null>(null);
  const [previewError, setPreviewError] = useState("");
  const [rollingBack, setRollingBack] = useState(false);
  const [rollbackError, setRollbackError] = useState("");
  const [rollbackResult, setRollbackResult] = useState<RollbackResult | null>(null);

  const handleAuth = useCallback(
    (err: unknown): string => {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return "";
      }
      if (err instanceof ApiError && err.status === 403) {
        return err.message || "Действие недоступно для демо-организации (403)";
      }
      return err instanceof Error ? err.message : "Не удалось выполнить запрос";
    },
    [navigate],
  );

  const loadChats = useCallback(async () => {
    setChatsLoading(true);
    setChatsError("");
    try {
      const result = await api<{ items: PanelChat[] }>("/api/panel/chats");
      setChats(result.items);
      setSelectedChatId((current) => {
        if (current !== null && result.items.some((chat) => chat.id === current)) return current;
        return result.items[0]?.id ?? null;
      });
    } catch (err) {
      const message = handleAuth(err);
      if (message) setChatsError(message);
    } finally {
      setChatsLoading(false);
    }
  }, [handleAuth]);

  useEffect(() => {
    void loadChats();
  }, [loadChats]);

  const loadAudience = useCallback(async () => {
    if (selectedChatId === null) {
      setData(null);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const result = await fetchAudience({
        chat_id: selectedChatId,
        days,
        limit: 200,
      });
      setData(result);
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setLoading(false);
    }
  }, [selectedChatId, days, handleAuth]);

  useEffect(() => {
    void loadAudience();
  }, [loadAudience]);

  const antiraid = data?.antiraid ?? null;
  const inviteLinks = useMemo(() => data?.invite_links ?? [], [data]);

  const selectedChat = chats.find((chat) => chat.id === selectedChatId) ?? null;

  function resetRollbackState() {
    setLinkChoice("");
    setWindowChoice("60");
    setCustomMinutes("60");
    setPreview(null);
    setPreviewRequest(null);
    setPreviewError("");
    setRollbackError("");
    setRollbackResult(null);
    setPreviewing(false);
    setRollingBack(false);
  }

  function openRollback() {
    resetRollbackState();
    setRollbackOpen(true);
  }

  function closeRollback() {
    if (rollingBack) return;
    setRollbackOpen(false);
    resetRollbackState();
  }

  function clearPreview() {
    setPreview(null);
    setPreviewRequest(null);
    setPreviewError("");
    setRollbackError("");
    setRollbackResult(null);
  }

  function resolvedWindowMinutes(): number | null {
    const raw = windowChoice === "custom" ? customMinutes : windowChoice;
    const value = Number(raw);
    if (!Number.isFinite(value) || !Number.isInteger(value) || value <= 0) return null;
    if (value > 43200) return null;
    return value;
  }

  async function runRollbackPreview() {
    if (!selectedChatId || isDemo) return;
    const minutes = resolvedWindowMinutes();
    if (minutes === null) {
      setPreviewError("Укажите целое число минут от 1 до 43200");
      return;
    }
    setPreviewError("");
    setRollbackError("");
    setRollbackResult(null);
    setPreviewing(true);
    const request: PreviewRequest = {
      chat_id: selectedChatId,
      invite_link: linkChoice || null,
      window_minutes: minutes,
    };
    try {
      const result = await rollbackPreview(request);
      setPreview(result);
      setPreviewRequest(request);
    } catch (err) {
      const message = handleAuth(err);
      if (message) setPreviewError(message);
      setPreview(null);
      setPreviewRequest(null);
    } finally {
      setPreviewing(false);
    }
  }

  async function confirmRollback() {
    if (!preview || !previewRequest || isDemo) return;
    setRollingBack(true);
    setRollbackError("");
    try {
      const result = await rollbackAudience({
        ...previewRequest,
        confirmation_token: preview.confirmation_token,
      });
      setRollbackResult(result);
      setPreview(null);
      await loadAudience();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setRollbackError(message);
    } finally {
      setRollingBack(false);
    }
  }

  async function handleExport(kind: ExportKind) {
    setExportError("");
    setExportSuccess("");
    setExporting(kind);
    try {
      const file =
        kind === "audience-csv"
          ? await exportAudienceCsv(selectedChatId, days)
          : kind === "incidents-csv"
            ? await exportIncidentsCsv(selectedChatId, days)
            : await exportAudienceJson(selectedChatId, days);
      const url = URL.createObjectURL(file.blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = file.filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setExportSuccess(`Файл ${file.filename} сформирован и скачан.`);
    } catch (err) {
      const message = handleAuth(err);
      if (message) setExportError(message);
    } finally {
      setExporting(null);
    }
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Аудитория и вступления</h1>
          <p>
            Вступления за период, инвайт-ссылки, статус анти-рейда и откат волн. Показаны только
            события, зафиксированные ботом.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-small"
          onClick={() => {
            void loadChats();
            void loadAudience();
          }}
        >
          Обновить
        </button>
      </div>

      {isDemo && (
        <div className="banner banner-warn">
          <strong>DEMO:</strong> демо-организация работает только на чтение. Откат волны
          заблокирован (сервер вернёт 403), выгрузка доступна.
        </div>
      )}

      <div className="banner">
        {AUDIENCE_NOTE}
        {data?.note && data.note.trim() !== AUDIENCE_NOTE && (
          <div className="muted mt-12">{data.note}</div>
        )}
      </div>

      {chatsError && (
        <div className="banner banner-danger">
          {chatsError}{" "}
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={() => void loadChats()}
          >
            Повторить
          </button>
        </div>
      )}
      {chatsLoading && (
        <div className="banner">
          <span className="spinner" /> Загружаем чаты...
        </div>
      )}

      {!chatsLoading && !chatsError && chats.length === 0 && (
        <div className="empty-state">
          <h3>Нет подключённых чатов</h3>
          <p>Аудитория и вступления появятся после подключения Telegram-чата.</p>
          <Link to="/app/chats" className="btn btn-primary btn-small">
            Перейти к чатам
          </Link>
        </div>
      )}

      {chats.length > 0 && (
        <>
          <div className="panel-section" style={{ marginTop: 0 }}>
            <div className="tab-toolbar" style={{ marginBottom: 0 }}>
              <select
                className="inline-select"
                value={selectedChatId ?? ""}
                onChange={(event) => setSelectedChatId(Number(event.target.value))}
                aria-label="Чат"
              >
                {chats.map((chat) => (
                  <option key={chat.id} value={chat.id}>
                    {chat.title || "Без названия"} · {chat.platform} / {chat.external_id}
                  </option>
                ))}
              </select>
              <select
                className="inline-select"
                value={days}
                onChange={(event) => setDays(Number(event.target.value))}
                aria-label="Период в днях"
              >
                {DAYS_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    За {option} {option === 1 ? "день" : option === 7 ? "дней" : "дней"}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => void loadAudience()}
                disabled={loading}
              >
                {loading && <span className="spinner" />}
                Обновить данные
              </button>
            </div>
          </div>

          {error && (
            <div className="banner banner-danger mt-16">
              {error}{" "}
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => void loadAudience()}
              >
                Повторить
              </button>
            </div>
          )}

          {loading && !data && (
            <div className="banner mt-16">
              <span className="spinner" /> Загружаем аудиторию...
            </div>
          )}

          {data && (
            <>
              <div className="panel-section">
                <div className="incident-top" style={{ marginBottom: 12 }}>
                  <h3 style={{ margin: 0 }}>Статус анти-рейда</h3>
                  <div className="tag-row">
                    <span className={antiraid?.active ? "badge badge-danger" : "badge badge-ok"}>
                      {antiraid?.active ? "анти-рейд активен" : "анти-рейд не активен"}
                    </span>
                    {antiraid?.lockdown && <span className="badge badge-danger">lockdown</span>}
                    {antiraid?.ro_until && (
                      <span className="badge badge-warn">
                        RO до {formatDateTime(antiraid.ro_until)}
                      </span>
                    )}
                  </div>
                </div>

                {(antiraid?.active || antiraid?.lockdown) && (
                  <div className="banner banner-warn">
                    Зафиксирована подозрительная волна вступлений. Новые вступления могут быть
                    ограничены автоматически; проверьте инвайт-ссылки и при необходимости выполните
                    откат.
                  </div>
                )}

                <div className="cards">
                  <div className="metric-card">
                    <div className="metric-label">Вступления за последнюю минуту</div>
                    <div className="metric-value">{antiraid?.joins_last_minute ?? 0}</div>
                    <div className="metric-note">порог: {antiraid?.threshold ?? "—"}</div>
                  </div>
                  <div className="metric-card">
                    <div className="metric-label">Lockdown</div>
                    <div className="metric-value">{antiraid?.lockdown ? "да" : "нет"}</div>
                    <div className="metric-note">ограничение вступлений</div>
                  </div>
                  <div className="metric-card">
                    <div className="metric-label">RO до</div>
                    <div className="metric-value" style={{ fontSize: 20 }}>
                      {antiraid?.ro_until ? formatDateTime(antiraid.ro_until) : "—"}
                    </div>
                    <div className="metric-note">read-only период</div>
                  </div>
                  <div className="metric-card">
                    <div className="metric-label">Всего событий за период</div>
                    <div className="metric-value">{data.total}</div>
                    <div className="metric-note">
                      чат: {selectedChat?.title || selectedChat?.external_id || "—"}
                    </div>
                  </div>
                </div>

                <div className="inline-actions">
                  <button
                    type="button"
                    className="btn btn-danger btn-small"
                    onClick={openRollback}
                    disabled={isDemo || rollingBack}
                    title={isDemo ? "DEMO: действие недоступно" : undefined}
                  >
                    Откат волны{isDemo ? " · DEMO" : ""}
                  </button>
                  <span className="muted" style={{ fontSize: 12 }}>
                    Откат выполняется через предпросмотр и подтверждение.
                  </span>
                </div>
              </div>

              <div className="panel-section">
                <h3>Агрегация по инвайт-ссылкам</h3>
                {inviteLinks.length === 0 ? (
                  <p className="muted" style={{ margin: 0 }}>
                    Инвайт-ссылки за выбранный период не зафиксированы.
                  </p>
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Инвайт-ссылка</th>
                          <th>Вступлений</th>
                          <th>Подозрительных</th>
                          <th>Последний вход</th>
                        </tr>
                      </thead>
                      <tbody>
                        {inviteLinks.map((link) => (
                          <tr key={link.invite_link}>
                            <td>
                              <span className="link-truncate" title={link.invite_link}>
                                {link.invite_link}
                              </span>
                            </td>
                            <td>{link.joins}</td>
                            <td>
                              <span
                                className={
                                  link.suspicious > 0 ? "badge badge-danger" : "badge badge-ok"
                                }
                              >
                                {link.suspicious}
                              </span>
                            </td>
                            <td>{formatDateTime(link.last_join_at)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              <div className="panel-section">
                <div className="incident-top" style={{ marginBottom: 12 }}>
                  <h3 style={{ margin: 0 }}>Поток вступлений</h3>
                  <span className="muted" style={{ fontSize: 12 }}>
                    Событий: {data.items.length} из {data.total}
                  </span>
                </div>
                {data.items.length === 0 ? (
                  <div className="empty-state">
                    <h3>Вступлений за период нет</h3>
                    <p>
                      Бот фиксирует вступления только после подключения к чату. Исторические
                      подписчики через Telegram Bot API недоступны.
                    </p>
                  </div>
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Время</th>
                          <th>Пользователь</th>
                          <th>Инвайт-ссылка</th>
                          <th>Риск</th>
                          <th>Тип / статус</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.items.map((item) => {
                          const suspicious =
                            item.risk_score >= 70 || item.via_chat_folder_invite_link;
                          return (
                            <tr key={item.id} className={suspicious ? "row-suspicious" : ""}>
                              <td>
                                <div>{formatDateTime(item.joined_at)}</div>
                                {item.rolled_back_at && (
                                  <div className="muted">
                                    откат: {formatDateTime(item.rolled_back_at)}
                                  </div>
                                )}
                              </td>
                              <td>
                                <strong>{userLabel(item)}</strong>
                                <div className="muted mono">{item.user_id}</div>
                              </td>
                              <td>
                                {item.invite_link ? (
                                  <span className="link-truncate" title={item.invite_link}>
                                    {item.invite_link}
                                  </span>
                                ) : (
                                  <span className="muted">—</span>
                                )}
                                {item.via_chat_folder_invite_link && (
                                  <div className="tag-row mt-12">
                                    <span className="badge badge-danger">chat folder invite</span>
                                  </div>
                                )}
                              </td>
                              <td>
                                <span className={riskBadgeClass(item.risk_score)}>
                                  {item.risk_score}
                                </span>
                                {item.risk_factors.length > 0 && (
                                  <div className="factor-list">
                                    {item.risk_factors.map((factor) => (
                                      <span className="factor-chip" key={factor}>
                                        {factor}
                                      </span>
                                    ))}
                                  </div>
                                )}
                              </td>
                              <td>
                                <div className="tag-row">
                                  <span className="badge badge-clay">{item.event_type}</span>
                                  <span
                                    className={
                                      item.rolled_back_at
                                        ? "badge badge-warn"
                                        : item.status === "joined"
                                          ? "badge badge-ok"
                                          : "badge"
                                    }
                                  >
                                    {item.status}
                                  </span>
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              <div className="panel-section">
                <h3>Экспорт</h3>
                <p className="inline-note">
                  Файл скачивается через авторизованный запрос. Для CSV сервер возвращает текст с
                  Content-Disposition; имя файла берётся из ответа.
                </p>
                <div className="inline-actions">
                  <button
                    type="button"
                    className="btn btn-ghost btn-small"
                    onClick={() => void handleExport("audience-csv")}
                    disabled={exporting !== null}
                  >
                    {exporting === "audience-csv" && <span className="spinner" />}
                    Экспорт вступлений CSV
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-small"
                    onClick={() => void handleExport("incidents-csv")}
                    disabled={exporting !== null}
                  >
                    {exporting === "incidents-csv" && <span className="spinner" />}
                    Экспорт инцидентов CSV
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-small"
                    onClick={() => void handleExport("audience-json")}
                    disabled={exporting !== null}
                  >
                    {exporting === "audience-json" && <span className="spinner" />}
                    Экспорт JSON
                  </button>
                </div>
                {exportError && <div className="error-text">{exportError}</div>}
                {exportSuccess && <div className="success-text">{exportSuccess}</div>}
              </div>
            </>
          )}
        </>
      )}

      <ConfirmModal
        open={rollbackOpen}
        wide
        eyebrow="Анти-рейд"
        title="Откат волны вступлений"
        onClose={closeRollback}
        closeDisabled={rollingBack}
        footer={
          rollbackResult ? (
            <button type="button" className="btn btn-primary" onClick={closeRollback}>
              Готово
            </button>
          ) : (
            <>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={closeRollback}
                disabled={rollingBack}
              >
                Отмена
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => void runRollbackPreview()}
                disabled={previewing || rollingBack || isDemo}
                title={isDemo ? "DEMO: действие недоступно" : undefined}
              >
                {previewing && <span className="spinner" />}
                {previewing ? "Предпросмотр..." : "Предпросмотр"}
              </button>
              <button
                type="button"
                className="btn btn-danger"
                onClick={() => void confirmRollback()}
                disabled={!preview || !previewRequest || rollingBack || isDemo}
                title={
                  isDemo
                    ? "DEMO: действие недоступно"
                    : !preview
                      ? "Сначала выполните предпросмотр"
                      : undefined
                }
              >
                {rollingBack && <span className="spinner" />}
                {rollingBack ? "Откатываем..." : "Подтвердить откат"}
              </button>
            </>
          )
        }
      >
        {rollbackResult ? (
          <>
            <div className="banner banner-success">
              Откат выполнен: удалено вступлений — <strong>{rollbackResult.rolled_back}</strong>,
              исполнений — <strong>{rollbackResult.executions}</strong>.
            </div>
            {rollbackResult.execution_ids.length > 0 && (
              <p className="muted">
                execution ids: {rollbackResult.execution_ids.map((id) => `#${id}`).join(", ")}
              </p>
            )}
            <p className="muted">
              Команды переданы боту и зафиксированы в журнале исполнения. Список аудитории обновлён.
            </p>
          </>
        ) : (
          <>
            <p className="muted">
              Выберите скомпрометированную инвайт-ссылку или откат для всех ссылок, а также окно
              времени. Без предпросмотра и подтверждения откат не выполняется.
            </p>
            <div className="form-grid">
              <div>
                <label className="field-label" htmlFor="rollback-link">
                  Инвайт-ссылка
                </label>
                <select
                  id="rollback-link"
                  value={linkChoice}
                  onChange={(event) => {
                    setLinkChoice(event.target.value);
                    clearPreview();
                  }}
                  disabled={previewing || rollingBack}
                >
                  <option value="">Все ссылки</option>
                  {inviteLinks.map((link) => (
                    <option key={link.invite_link} value={link.invite_link}>
                      {link.invite_link} · входов {link.joins} · подозрительных {link.suspicious}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="field-label" htmlFor="rollback-window">
                  Временное окно
                </label>
                <select
                  id="rollback-window"
                  value={windowChoice}
                  onChange={(event) => {
                    setWindowChoice(event.target.value);
                    clearPreview();
                  }}
                  disabled={previewing || rollingBack}
                >
                  {WINDOW_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
                {windowChoice === "custom" && (
                  <input
                    type="number"
                    min={1}
                    max={43200}
                    className="mt-12"
                    aria-label="Окно в минутах"
                    value={customMinutes}
                    onChange={(event) => {
                      setCustomMinutes(event.target.value);
                      clearPreview();
                    }}
                    disabled={previewing || rollingBack}
                  />
                )}
              </div>
            </div>

            {previewError && <div className="error-text">{previewError}</div>}
            {rollbackError && <div className="error-text">{rollbackError}</div>}

            {preview && previewRequest && (
              <div className="stack mt-12">
                <div className="banner">
                  Будет откачено вступлений: <strong>{preview.count}</strong> · окно{" "}
                  {preview.window_minutes} мин. · ссылка:{" "}
                  <code>{preview.invite_link || "все ссылки"}</code>
                  <div className="muted mt-12">
                    Подтверждение действует {preview.expires_in} сек. Команды уходят боту.
                  </div>
                </div>
                {preview.note && <p className="inline-note">{preview.note}</p>}
                {preview.preview.length > 0 ? (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Пользователь</th>
                          <th>Ссылка</th>
                          <th>Вступление</th>
                          <th>Риск</th>
                          <th>Тип</th>
                        </tr>
                      </thead>
                      <tbody>
                        {preview.preview.map((row) => (
                          <tr key={row.id}>
                            <td>
                              {userLabel(row)}
                              <div className="muted mono">{row.user_id}</div>
                            </td>
                            <td>
                              <span className="link-truncate" title={row.invite_link ?? ""}>
                                {row.invite_link || "—"}
                              </span>
                            </td>
                            <td>{formatDateTime(row.joined_at)}</td>
                            <td>
                              <span className={riskBadgeClass(row.risk_score)}>
                                {row.risk_score}
                              </span>
                            </td>
                            <td>{row.event_type}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="muted" style={{ margin: 0 }}>
                    В выбранном окне нет вступлений для отката.
                  </p>
                )}
                {preview.count > preview.preview.length && (
                  <p className="muted">
                    Показаны первые {preview.preview.length} из {preview.count}.
                  </p>
                )}
              </div>
            )}
          </>
        )}
      </ConfirmModal>
    </>
  );
}
