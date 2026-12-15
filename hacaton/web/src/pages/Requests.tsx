import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ApiError,
  api,
  approveRequest,
  bulkRequests,
  clearToken,
  fetchRequests,
  previewBulkRequests,
  rejectRequest,
  updatePanelChat,
} from "../api";
import { ConfirmModal } from "../components/panel/ConfirmModal";
import { formatDateTime } from "../format";
import { useConsole } from "../layouts/ConsoleLayout";
import type {
  BulkRequestAction,
  BulkRequestPayload,
  BulkRequestPreviewResponse,
  JoinRequestItem,
  JoinRequestsMode,
  PanelChat,
} from "../panel-types";

const STATUS_OPTIONS: [string, string][] = [
  ["", "Все статусы"],
  ["pending", "pending — ожидают"],
  ["delayed", "delayed — отложены"],
  ["approved", "approved — приняты"],
  ["rejected", "rejected — отклонены"],
  ["expired", "expired — истекли"],
];

const MODE_OPTIONS: { value: JoinRequestsMode; label: string; hint: string }[] = [
  {
    value: "auto",
    label: "auto — чистых сразу, подозрительных держать",
    hint: "Чистые заявки одобряются автоматически, подозрительные остаются в очереди на ручную проверку.",
  },
  {
    value: "delayed",
    label: "delayed — задержка перед решением",
    hint: "Заявка ждёт указанное число минут, затем обрабатывается автоматически по уровню риска.",
  },
  {
    value: "manual",
    label: "manual — все вручную",
    hint: "Все заявки попадают в очередь и ждут решения модератора.",
  },
];

const BULK_ACTION_LABELS: Record<string, string> = {
  approve_clean: "Принять чистые заявки",
  reject_selected: "Отклонить выбранные заявки",
  reject_by_link: "Отклонить заявки по ссылке",
};

function statusBadgeClass(status: string): string {
  if (status === "approved") return "badge badge-ok";
  if (status === "rejected") return "badge badge-danger";
  if (status === "delayed") return "badge badge-clay";
  if (status === "pending") return "badge badge-warn";
  return "badge";
}

function riskBadgeClass(score: number): string {
  if (score >= 70) return "badge badge-danger";
  if (score >= 40) return "badge badge-warn";
  return "badge badge-ok";
}

function isOpenStatus(status: string): boolean {
  return status === "pending" || status === "delayed";
}

function userLabel(item: { username: string | null; user_id: string }): string {
  return item.username ? `@${item.username}` : `id ${item.user_id}`;
}

interface BulkPreviewState {
  payload: BulkRequestPayload;
  preview: BulkRequestPreviewResponse;
}

export function Requests() {
  const navigate = useNavigate();
  const { me } = useConsole();
  const isDemo = Boolean(me.org?.is_demo);

  const [chats, setChats] = useState<PanelChat[]>([]);
  const [selectedChatId, setSelectedChatId] = useState<number | null>(null);
  const [chatsLoading, setChatsLoading] = useState(true);
  const [chatsError, setChatsError] = useState("");

  const [items, setItems] = useState<JoinRequestItem[]>([]);
  const [total, setTotal] = useState(0);
  const [thresholds, setThresholds] = useState<{
    medium?: number;
    high?: number;
  } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [statusFilter, setStatusFilter] = useState("");
  const [riskMin, setRiskMin] = useState("");

  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [actionError, setActionError] = useState("");
  const [actionSuccess, setActionSuccess] = useState("");

  const [joinMode, setJoinMode] = useState<JoinRequestsMode>("manual");
  const [delayMinutes, setDelayMinutes] = useState(30);
  const [savingSettings, setSavingSettings] = useState(false);
  const [settingsError, setSettingsError] = useState("");
  const [settingsSuccess, setSettingsSuccess] = useState("");

  const [inviteLink, setInviteLink] = useState("");
  const [previewingBulk, setPreviewingBulk] = useState(false);
  const [bulkPreview, setBulkPreview] = useState<BulkPreviewState | null>(null);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkError, setBulkError] = useState("");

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
      const data = await api<{ items: PanelChat[] }>("/api/panel/chats");
      setChats(data.items);
      setSelectedChatId((current) => {
        if (current !== null && data.items.some((chat) => chat.id === current)) return current;
        return data.items[0]?.id ?? null;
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

  const selectedChat = chats.find((chat) => chat.id === selectedChatId) ?? null;

  useEffect(() => {
    if (!selectedChat) return;
    const jr = selectedChat.settings.join_requests;
    const mode = jr?.mode;
    setJoinMode(mode === "auto" || mode === "delayed" || mode === "manual" ? mode : "manual");
    setDelayMinutes(typeof jr?.delay_minutes === "number" ? jr.delay_minutes : 30);
  }, [selectedChat]);

  function onChatChange(nextId: number) {
    setSelectedChatId(nextId);
    setSelectedIds([]);
    setInviteLink("");
    setActionError("");
    setActionSuccess("");
    setSettingsError("");
    setSettingsSuccess("");
    setBulkPreview(null);
    setBulkError("");
  }

  const loadRequests = useCallback(async () => {
    if (selectedChatId === null) {
      setItems([]);
      setTotal(0);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const parsedRisk = riskMin.trim() === "" ? null : Number(riskMin);
      const data = await fetchRequests({
        chat_id: selectedChatId,
        status: statusFilter || undefined,
        risk_min: parsedRisk !== null && Number.isFinite(parsedRisk) ? parsedRisk : null,
        limit: 200,
      });
      setItems(data.items);
      setTotal(data.total);
      setThresholds(
        data.settings
          ? {
              medium:
                typeof data.settings.medium_threshold === "number"
                  ? data.settings.medium_threshold
                  : undefined,
              high:
                typeof data.settings.high_threshold === "number"
                  ? data.settings.high_threshold
                  : undefined,
            }
          : null,
      );
      setSelectedIds((prev) =>
        prev.filter((id) => data.items.some((item) => item.id === id && isOpenStatus(item.status))),
      );
    } catch (err) {
      const message = handleAuth(err);
      if (message) setError(message);
    } finally {
      setLoading(false);
    }
  }, [selectedChatId, statusFilter, riskMin, handleAuth]);

  useEffect(() => {
    void loadRequests();
  }, [loadRequests]);

  const inviteLinkOptions = useMemo(() => {
    const set = new Set<string>();
    for (const item of items) {
      if (item.invite_link) set.add(item.invite_link);
    }
    return Array.from(set);
  }, [items]);

  const selectableIds = useMemo(
    () => items.filter((item) => isOpenStatus(item.status)).map((item) => item.id),
    [items],
  );

  function toggleSelected(id: number) {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  function toggleAll() {
    if (selectedIds.length >= selectableIds.length && selectableIds.length > 0) {
      setSelectedIds([]);
    } else {
      setSelectedIds(selectableIds);
    }
  }

  async function saveJoinSettings() {
    if (!selectedChat || isDemo) return;
    setSettingsError("");
    setSettingsSuccess("");
    const delay = Number(delayMinutes);
    if (!Number.isFinite(delay) || !Number.isInteger(delay) || delay < 0 || delay > 1440) {
      setSettingsError("Задержка должна быть целым числом минут от 0 до 1440");
      return;
    }
    setSavingSettings(true);
    try {
      const updated = await updatePanelChat(selectedChat.id, {
        settings: {
          join_requests: { mode: joinMode, delay_minutes: delay },
        },
      });
      setChats((prev) => prev.map((chat) => (chat.id === updated.id ? updated : chat)));
      setSettingsSuccess(`Настройки заявок сохранены · policy_version ${updated.policy_version}`);
    } catch (err) {
      const message = handleAuth(err);
      if (message) setSettingsError(message);
    } finally {
      setSavingSettings(false);
    }
  }

  async function decide(request: JoinRequestItem, action: "approve" | "reject") {
    if (isDemo || busyId !== null) return;
    setBusyId(request.id);
    setActionError("");
    setActionSuccess("");
    try {
      const result =
        action === "approve" ? await approveRequest(request.id) : await rejectRequest(request.id);
      const exec = result.execution_id != null ? `, execution #${result.execution_id}` : "";
      setActionSuccess(
        `Заявка #${request.id} (${userLabel(request)}): статус ${result.status}${exec}. Действие поставлено в очередь боту и будет зафиксировано в журнале.`,
      );
      await loadRequests();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setActionError(message);
    } finally {
      setBusyId(null);
    }
  }

  async function openBulkPreview(action: BulkRequestAction) {
    if (!selectedChatId || isDemo) return;
    setActionError("");
    setActionSuccess("");
    setBulkError("");

    let payload: BulkRequestPayload;
    if (action === "approve_clean") {
      payload = { action, chat_id: selectedChatId };
    } else if (action === "reject_selected") {
      if (selectedIds.length === 0) {
        setActionError("Выберите заявки для отклонения (чекбоксы в таблице)");
        return;
      }
      payload = { action, chat_id: selectedChatId, request_ids: [...selectedIds] };
    } else {
      const link = inviteLink.trim();
      if (!link) {
        setActionError("Укажите инвайт-ссылку или выберите её из списка");
        return;
      }
      payload = { action, chat_id: selectedChatId, invite_link: link };
    }

    setPreviewingBulk(true);
    try {
      const preview = await previewBulkRequests(payload);
      setBulkPreview({ payload, preview });
    } catch (err) {
      const message = handleAuth(err);
      if (message) setActionError(message);
    } finally {
      setPreviewingBulk(false);
    }
  }

  async function confirmBulk() {
    if (!bulkPreview || isDemo) return;
    setBulkBusy(true);
    setBulkError("");
    try {
      const result = await bulkRequests({
        ...bulkPreview.payload,
        confirmation_token: bulkPreview.preview.confirmation_token,
      });
      const execs =
        result.execution_ids.length > 0 ? ` · execution #${result.execution_ids.join(", #")}` : "";
      setBulkPreview(null);
      setSelectedIds([]);
      setActionSuccess(
        `Массовое действие выполнено: обработано ${result.processed}${execs}. Действия переданы боту и фиксируются в журнале.`,
      );
      await loadRequests();
    } catch (err) {
      const message = handleAuth(err);
      if (message) setBulkError(message);
    } finally {
      setBulkBusy(false);
    }
  }

  const writeDisabled = isDemo;

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Очередь заявок</h1>
          <p>
            Заявки на вступление в чат, оценка риска и массовые действия. Все действия уходят боту и
            фиксируются в журнале исполнения.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-small"
          onClick={() => {
            void loadChats();
            void loadRequests();
          }}
        >
          Обновить
        </button>
      </div>

      {isDemo && (
        <div className="banner banner-warn">
          <strong>DEMO:</strong> демо-организация работает только на чтение. Одобрение, отклонение и
          массовые действия заблокированы (сервер вернёт 403).
        </div>
      )}

      <div className="banner">
        Приватность: хранятся только метаданные заявок (user_id, username, инвайт-ссылка, оценка
        риска и факторы) с коротким TTL. Тексты сообщений не сохраняются.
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
          <p>Чтобы обрабатывать заявки на вступление, сначала подключите Telegram-чат.</p>
          <Link to="/app/chats" className="btn btn-primary btn-small">
            Перейти к чатам
          </Link>
        </div>
      )}

      {chats.length > 0 && (
        <>
          <div className="panel-section" style={{ marginTop: 0 }}>
            <div className="form-grid">
              <div className="full">
                <label className="field-label" htmlFor="requests-chat-select">
                  Чат
                </label>
                <select
                  id="requests-chat-select"
                  value={selectedChatId ?? ""}
                  onChange={(event) => onChatChange(Number(event.target.value))}
                >
                  {chats.map((chat) => (
                    <option key={chat.id} value={chat.id}>
                      {chat.title || "Без названия"} · {chat.platform} / {chat.external_id}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          </div>

          {selectedChat && (
            <div className="panel-section">
              <h3>Режим обработки заявок</h3>
              <div className="form-grid">
                <div>
                  <label className="field-label" htmlFor="requests-mode">
                    Режим
                  </label>
                  <select
                    id="requests-mode"
                    value={joinMode}
                    onChange={(event) => setJoinMode(event.target.value as JoinRequestsMode)}
                    disabled={savingSettings}
                  >
                    {MODE_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                  <p className="inline-note">
                    {MODE_OPTIONS.find((option) => option.value === joinMode)?.hint}
                  </p>
                </div>
                <div>
                  <label className="field-label" htmlFor="requests-delay">
                    Задержка, минут (для режима delayed)
                  </label>
                  <input
                    id="requests-delay"
                    type="number"
                    min={0}
                    max={1440}
                    value={delayMinutes}
                    disabled={joinMode !== "delayed" || savingSettings}
                    onChange={(event) => setDelayMinutes(Number(event.target.value))}
                  />
                  <p className="inline-note">
                    Через N минут заявка будет обработана автоматически с учётом риска.
                  </p>
                </div>
              </div>
              {thresholds && (thresholds.medium != null || thresholds.high != null) && (
                <div className="tag-row mt-12">
                  {thresholds.medium != null && (
                    <span className="badge">средний риск от {thresholds.medium}</span>
                  )}
                  {thresholds.high != null && (
                    <span className="badge">высокий риск от {thresholds.high}</span>
                  )}
                </div>
              )}
              {settingsError && <div className="error-text">{settingsError}</div>}
              {settingsSuccess && <div className="success-text">{settingsSuccess}</div>}
              <div className="inline-actions">
                <button
                  type="button"
                  className="btn btn-primary btn-small"
                  onClick={() => void saveJoinSettings()}
                  disabled={savingSettings || writeDisabled}
                  title={writeDisabled ? "DEMO: сохранение недоступно" : undefined}
                >
                  {savingSettings && <span className="spinner" />}
                  {savingSettings ? "Сохраняем..." : "Сохранить режим"}
                  {writeDisabled && " · DEMO"}
                </button>
                <span className="muted" style={{ fontSize: 12 }}>
                  policy_version: {selectedChat.policy_version}
                </span>
              </div>
            </div>
          )}

          {selectedChat && (
            <div className="panel-section">
              <div className="incident-top" style={{ marginBottom: 12 }}>
                <h3 style={{ margin: 0 }}>Заявки</h3>
                <span className="muted" style={{ fontSize: 12 }}>
                  Найдено: {total}
                </span>
              </div>

              <div className="tab-toolbar">
                <select
                  className="inline-select"
                  value={statusFilter}
                  onChange={(event) => setStatusFilter(event.target.value)}
                  aria-label="Фильтр по статусу"
                >
                  {STATUS_OPTIONS.map(([value, label]) => (
                    <option key={value || "all"} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
                <input
                  type="number"
                  className="inline-select"
                  min={0}
                  max={100}
                  placeholder="Мин. риск"
                  aria-label="Минимальный риск"
                  value={riskMin}
                  onChange={(event) => setRiskMin(event.target.value)}
                />
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  onClick={() => void loadRequests()}
                  disabled={loading}
                >
                  {loading && <span className="spinner" />}
                  Применить
                </button>
              </div>

              <div className="tab-toolbar">
                <button
                  type="button"
                  className="btn btn-primary btn-small"
                  onClick={() => void openBulkPreview("approve_clean")}
                  disabled={isDemo || previewingBulk}
                  title={isDemo ? "DEMO: действие недоступно" : undefined}
                >
                  Принять чистых{isDemo ? " · DEMO" : ""}
                </button>
                <button
                  type="button"
                  className="btn btn-danger btn-small"
                  onClick={() => void openBulkPreview("reject_selected")}
                  disabled={isDemo || previewingBulk || selectedIds.length === 0}
                  title={isDemo ? "DEMO: действие недоступно" : undefined}
                >
                  Отклонить выбранных ({selectedIds.length}){isDemo ? " · DEMO" : ""}
                </button>
                <span className="toolbar-sep" aria-hidden="true" />
                <select
                  className="inline-select"
                  value={inviteLinkOptions.includes(inviteLink) ? inviteLink : ""}
                  onChange={(event) => setInviteLink(event.target.value)}
                  aria-label="Инвайт-ссылка из заявок"
                >
                  <option value="">Ссылка из заявок...</option>
                  {inviteLinkOptions.map((link) => (
                    <option key={link} value={link}>
                      {link}
                    </option>
                  ))}
                </select>
                <input
                  type="url"
                  className="inline-input"
                  placeholder="https://t.me/+..."
                  aria-label="Инвайт-ссылка для отклонения"
                  value={inviteLink}
                  onChange={(event) => setInviteLink(event.target.value)}
                />
                <button
                  type="button"
                  className="btn btn-danger btn-small"
                  onClick={() => void openBulkPreview("reject_by_link")}
                  disabled={isDemo || previewingBulk}
                  title={isDemo ? "DEMO: действие недоступно" : undefined}
                >
                  Отклонить по ссылке{isDemo ? " · DEMO" : ""}
                </button>
              </div>

              <p className="inline-note">
                Массовые действия выполняются только после предпросмотра и подтверждения. После
                подтверждения команды попадают в очередь исполнения бота и отражаются в журнале.
              </p>

              {actionError && <div className="banner banner-danger">{actionError}</div>}
              {actionSuccess && <div className="banner banner-success">{actionSuccess}</div>}
              {error && (
                <div className="banner banner-danger">
                  {error}{" "}
                  <button
                    type="button"
                    className="btn btn-ghost btn-small"
                    onClick={() => void loadRequests()}
                  >
                    Повторить
                  </button>
                </div>
              )}
              {loading && items.length === 0 && (
                <div className="banner">
                  <span className="spinner" /> Загружаем заявки...
                </div>
              )}

              {!loading && !error && items.length === 0 && (
                <div className="empty-state">
                  <h3>Заявок нет</h3>
                  <p>
                    Заявки на вступление появятся здесь, когда бот зафиксирует запрос с включённой
                    обработкой заявок в чате.
                  </p>
                </div>
              )}

              {items.length > 0 && (
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th className="col-check">
                          <input
                            type="checkbox"
                            aria-label="Выбрать все открытые заявки"
                            checked={
                              selectableIds.length > 0 &&
                              selectedIds.length === selectableIds.length
                            }
                            onChange={toggleAll}
                            disabled={selectableIds.length === 0}
                          />
                        </th>
                        <th>Пользователь</th>
                        <th>Риск</th>
                        <th>Инвайт-ссылка</th>
                        <th>Статус</th>
                        <th>Время</th>
                        <th>Действия</th>
                      </tr>
                    </thead>
                    <tbody>
                      {items.map((item) => {
                        const open = isOpenStatus(item.status);
                        const busy = busyId === item.id;
                        return (
                          <tr key={item.id}>
                            <td className="col-check">
                              <input
                                type="checkbox"
                                aria-label={`Выбрать заявку #${item.id}`}
                                checked={selectedIds.includes(item.id)}
                                onChange={() => toggleSelected(item.id)}
                                disabled={!open || isDemo}
                              />
                            </td>
                            <td>
                              <strong>{userLabel(item)}</strong>
                              <div className="muted mono">{item.user_id}</div>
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
                              {item.invite_link ? (
                                <span className="link-truncate" title={item.invite_link}>
                                  {item.invite_link}
                                </span>
                              ) : (
                                <span className="muted">—</span>
                              )}
                              {item.mode && <div className="muted">mode: {item.mode}</div>}
                            </td>
                            <td>
                              <span className={statusBadgeClass(item.status)}>{item.status}</span>
                            </td>
                            <td>
                              <div>{formatDateTime(item.created_at)}</div>
                              {item.available_at && (
                                <div className="muted">
                                  доступна: {formatDateTime(item.available_at)}
                                </div>
                              )}
                              {item.expires_at && (
                                <div className="muted">
                                  истекает: {formatDateTime(item.expires_at)}
                                </div>
                              )}
                            </td>
                            <td>
                              <div className="row-actions">
                                <button
                                  type="button"
                                  className="btn btn-primary btn-small"
                                  disabled={!open || busy || isDemo}
                                  title={isDemo ? "DEMO: действие недоступно" : undefined}
                                  onClick={() => void decide(item, "approve")}
                                >
                                  Принять
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-danger btn-small"
                                  disabled={!open || busy || isDemo}
                                  title={isDemo ? "DEMO: действие недоступно" : undefined}
                                  onClick={() => void decide(item, "reject")}
                                >
                                  Отклонить
                                </button>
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
          )}
        </>
      )}

      <ConfirmModal
        open={bulkPreview !== null}
        wide
        eyebrow="Массовое действие"
        title="Подтвердите массовое действие"
        onClose={() => {
          if (!bulkBusy) {
            setBulkPreview(null);
            setBulkError("");
          }
        }}
        closeDisabled={bulkBusy}
        footer={
          <>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => {
                setBulkPreview(null);
                setBulkError("");
              }}
              disabled={bulkBusy}
            >
              Отмена
            </button>
            <button
              type="button"
              className={
                bulkPreview?.payload.action === "approve_clean"
                  ? "btn btn-primary"
                  : "btn btn-danger"
              }
              onClick={() => void confirmBulk()}
              disabled={bulkBusy || isDemo}
            >
              {bulkBusy && <span className="spinner" />}
              {bulkBusy ? "Выполняем..." : "Подтвердить"}
            </button>
          </>
        }
      >
        {bulkPreview && (
          <>
            <p>
              <strong>
                {BULK_ACTION_LABELS[bulkPreview.preview.action] ?? bulkPreview.preview.action}
              </strong>
              : будет обработано заявок — <strong>{bulkPreview.preview.count}</strong>.
            </p>
            <p className="muted">
              Подтверждение действует {bulkPreview.preview.expires_in} сек. Команды будут переданы
              боту и зафиксированы в журнале исполнения.
            </p>
            {bulkPreview.preview.count === 0 && (
              <div className="banner">
                Подходящих заявок не найдено — действие ничего не изменит.
              </div>
            )}
            {bulkPreview.preview.preview.length > 0 && (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Пользователь</th>
                      <th>Риск</th>
                      <th>Ссылка</th>
                      <th>Статус</th>
                    </tr>
                  </thead>
                  <tbody>
                    {bulkPreview.preview.preview.map((row) => (
                      <tr key={row.id}>
                        <td>{row.id}</td>
                        <td>
                          {row.username ? `@${row.username}` : row.user_id}
                          <div className="muted mono">{row.user_id}</div>
                        </td>
                        <td>
                          <span className={riskBadgeClass(row.risk_score)}>{row.risk_score}</span>
                        </td>
                        <td>
                          <span className="link-truncate" title={row.invite_link ?? ""}>
                            {row.invite_link || "—"}
                          </span>
                        </td>
                        <td>
                          <span className={statusBadgeClass(row.status)}>{row.status}</span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {bulkPreview.preview.count > bulkPreview.preview.preview.length && (
              <p className="muted">
                Показаны первые {bulkPreview.preview.preview.length} из {bulkPreview.preview.count}.
              </p>
            )}
            {bulkError && <div className="error-text">{bulkError}</div>}
          </>
        )}
      </ConfirmModal>
    </>
  );
}
