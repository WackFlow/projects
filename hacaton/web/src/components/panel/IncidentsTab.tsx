import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ALL_CATEGORIES, ApiError, api, categoryLabel, clearToken } from "../../api";
import { formatDateTime, prettyJson } from "../../format";
import { useConsole } from "../../layouts/ConsoleLayout";
import { scopedModerator } from "../../panel-access";
import type { ExecutionItem, IncidentItem } from "../../panel-types";
import { VerdictBadge } from "../VerdictBadge";
import { AppealQueue, DryRunBadge } from "./AppealQueue";

interface ExecutionsState {
  loading: boolean;
  loaded: boolean;
  error: string;
  items: ExecutionItem[];
}

const STATUS_OPTIONS: [string, string][] = [
  ["", "Все статусы"],
  ["open", "open — открыт"],
  ["review", "review — на проверке"],
  ["appealed", "appealed — обжалован"],
  ["approved", "approved — подтверждён"],
  ["rejected", "rejected — отклонён"],
  ["auto", "auto — автоматически"],
];

function statusBadgeClass(status: string): string {
  if (status === "approved") return "badge badge-ok";
  if (status === "rejected") return "badge badge-danger";
  if (status === "open" || status === "review") return "badge badge-warn";
  if (status === "auto") return "badge badge-sage";
  return "badge";
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function ExecutionResultCell({ item }: { item: ExecutionItem }) {
  const result = asRecord(item.result);
  const ok = typeof result.ok === "boolean" ? result.ok : item.ok;
  const detail = result.detail ?? result.message ?? null;
  const errorType = result.error_type ?? null;
  const errorCode = result.error_code ?? null;
  if (Object.keys(result).length === 0) {
    return <span className="muted">нет данных</span>;
  }
  return (
    <div>
      <span className={ok ? "badge badge-ok" : "badge badge-danger"}>{ok ? "ok" : "ошибка"}</span>
      {detail !== null && detail !== undefined && (
        <div style={{ marginTop: 4 }}>detail: {String(detail)}</div>
      )}
      {errorType !== null && errorType !== undefined && <div>error_type: {String(errorType)}</div>}
      {errorCode !== null && errorCode !== undefined && <div>error_code: {String(errorCode)}</div>}
      <pre className="exec-cell-pre mt-12">{prettyJson(item.result)}</pre>
    </div>
  );
}

export function IncidentsTab() {
  const readOnly = scopedModerator(useConsole().me);
  const navigate = useNavigate();
  const [statusFilter, setStatusFilter] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [limit, setLimit] = useState(50);
  type Incident = IncidentItem & { dry_run?: boolean };
  const [items, setItems] = useState<Incident[]>([]);
  const [revision, setRevision] = useState(0);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [actionSuccess, setActionSuccess] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [executions, setExecutions] = useState<Record<number, ExecutionsState>>({});

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError("");
      try {
        const params = new URLSearchParams();
        params.set("limit", String(limit));
        if (statusFilter) params.set("status", statusFilter);
        if (categoryFilter) params.set("category", categoryFilter);
        const data = await api<{ items: Incident[]; total: number }>(
          `/api/panel/incidents?${params.toString()}`,
          { signal, cache: revision ? "no-store" : "default" },
        );
        if (signal?.aborted) return;
        setItems(data.items);
        setTotal(data.total);
      } catch (err) {
        if (signal?.aborted) return;
        if (err instanceof ApiError && err.status === 401) {
          clearToken();
          navigate("/login", { replace: true });
          return;
        }
        setError(err instanceof Error ? err.message : "Не удалось загрузить инциденты");
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [limit, statusFilter, categoryFilter, navigate, revision],
  );

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const loadExecutions = useCallback(
    async (incidentId: number) => {
      setExecutions((prev) => ({
        ...prev,
        [incidentId]: { loading: true, loaded: false, error: "", items: [] },
      }));
      try {
        const data = await api<{ incident_id: number; items: ExecutionItem[] }>(
          `/api/panel/incidents/${incidentId}/executions`,
        );
        setExecutions((prev) => ({
          ...prev,
          [incidentId]: { loading: false, loaded: true, error: "", items: data.items },
        }));
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          clearToken();
          navigate("/login", { replace: true });
          return;
        }
        setExecutions((prev) => ({
          ...prev,
          [incidentId]: {
            loading: false,
            loaded: true,
            error: err instanceof Error ? err.message : "Не удалось загрузить журнал исполнения",
            items: [],
          },
        }));
      }
    },
    [navigate],
  );

  function toggleExpanded(incidentId: number) {
    if (expandedId === incidentId) {
      setExpandedId(null);
      return;
    }
    setExpandedId(incidentId);
    const existing = executions[incidentId];
    if (!existing || (!existing.loaded && !existing.loading)) {
      void loadExecutions(incidentId);
    }
  }

  async function patchIncident(incidentId: number, status: string, action?: string) {
    setBusyId(incidentId);
    setActionError("");
    setActionSuccess("");
    try {
      const data = await api<{ ok: boolean; id: number; status: string; action_taken: string }>(
        `/api/panel/incidents/${incidentId}`,
        {
          method: "PATCH",
          body: JSON.stringify(action ? { status, action } : { status }),
        },
      );
      setItems((prev) =>
        prev.map((item) =>
          item.id === incidentId
            ? {
                ...item,
                status: data.status ?? status,
                action_taken: data.action_taken ?? item.action_taken,
              }
            : item,
        ),
      );
      setActionSuccess(
        `Инцидент #${incidentId}: статус ${data.status ?? status}${
          action ? `, действие ${action}` : ""
        }`,
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setActionError(err instanceof Error ? err.message : "Не удалось обновить инцидент");
    } finally {
      setBusyId(null);
    }
  }

  async function deleteIncident(incidentId: number) {
    if (!window.confirm(`Удалить инцидент #${incidentId}? Это действие необратимо.`)) return;
    setBusyId(incidentId);
    setActionError("");
    setActionSuccess("");
    try {
      await api<{ ok: boolean }>(`/api/panel/incidents/${incidentId}`, { method: "DELETE" });
      setItems((prev) => prev.filter((item) => item.id !== incidentId));
      setTotal((prev) => Math.max(0, prev - 1));
      if (expandedId === incidentId) setExpandedId(null);
      setActionSuccess(`Инцидент #${incidentId} удалён`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setActionError(err instanceof Error ? err.message : "Не удалось удалить инцидент");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Инциденты</h1>
          <p>
            Найдено: {total}. В карточке видны вердикт, findings, трассировка и журнал исполнения
            действий ботом.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-small"
          onClick={() => setRevision((v) => v + 1)}
        >
          Обновить
        </button>
      </div>

      <AppealQueue revision={revision} onResolved={() => setRevision((v) => v + 1)} />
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
        <select
          className="inline-select"
          value={categoryFilter}
          onChange={(event) => setCategoryFilter(event.target.value)}
          aria-label="Фильтр по категории"
        >
          <option value="">Все категории</option>
          {ALL_CATEGORIES.map((category) => (
            <option key={category} value={category}>
              {categoryLabel(category)}
            </option>
          ))}
        </select>
        <select
          className="inline-select"
          value={limit}
          onChange={(event) => setLimit(Number(event.target.value))}
          aria-label="Лимит инцидентов"
        >
          <option value={25}>25 на странице</option>
          <option value={50}>50 на странице</option>
          <option value={100}>100 на странице</option>
        </select>
      </div>

      {actionError && <div className="banner banner-danger">{actionError}</div>}
      {actionSuccess && <div className="banner banner-success">{actionSuccess}</div>}
      {error && (
        <div className="banner banner-danger">
          {error}{" "}
          <button type="button" className="btn btn-ghost btn-small" onClick={() => void load()}>
            Повторить
          </button>
        </div>
      )}
      {loading && (
        <div className="banner">
          <span className="spinner" /> Загружаем инциденты...
        </div>
      )}

      {!loading && !error && items.length === 0 && (
        <div className="empty-state">
          <h3>Инцидентов пока нет</h3>
          <p>
            Когда Модератор увидит нарушение или пороговое сообщение, инцидент появится здесь вместе
            с трассировкой и журналом исполнения.
          </p>
        </div>
      )}

      {items.map((incident) => {
        const findings = incident.findings ?? [];
        const execState = executions[incident.id];
        const isExpanded = expandedId === incident.id;
        const isBusy = busyId === incident.id;
        return (
          <article className="incident-card" key={incident.id}>
            <div className="incident-top">
              <div className="tag-row">
                <VerdictBadge verdict={incident.verdict} />
                {incident.dry_run && <DryRunBadge />}
                <span className={statusBadgeClass(incident.status)}>status: {incident.status}</span>
                <span className="badge">{incident.category || "без категории"}</span>
                <span className="badge">score {incident.score}</span>
                {incident.action_taken && (
                  <span className="badge badge-clay">action: {incident.action_taken}</span>
                )}
              </div>
              <span className="muted" style={{ fontSize: 12 }}>
                #{incident.id} · {formatDateTime(incident.created_at)}
              </span>
            </div>

            <div className="incident-text">{incident.text || "—"}</div>

            <div className="incident-meta">
              <span>
                пользователь: {incident.username ? `@${incident.username}` : "—"}
                {incident.user_id ? ` (id ${incident.user_id})` : ""}
              </span>
              <span>
                чат: {incident.platform} / {incident.chat_id ?? "—"}
              </span>
              <span>сообщение: {incident.message_id ?? "—"}</span>
              {incident.message_revision !== null && (
                <span>редакция: {incident.message_revision}</span>
              )}
              {incident.source && <span>источник: {incident.source}</span>}
            </div>

            {findings.length > 0 && (
              <details className="mt-12">
                <summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>
                  Findings ({findings.length})
                </summary>
                <div className="mt-12">
                  {findings.map((finding, index) => {
                    const rec = asRecord(finding);
                    return (
                      <div className="finding-card" key={`${String(rec.rule_id ?? "f")}-${index}`}>
                        <strong>{String(rec.title ?? rec.rule_id ?? "finding")}</strong>
                        <div className="finding-meta">
                          {String(rec.rule_id ?? "—")} ·{" "}
                          {categoryLabel(
                            typeof rec.category === "string" ? rec.category : undefined,
                          )}{" "}
                          · score {String(rec.score ?? "—")} · {String(rec.severity ?? "—")} ·{" "}
                          {String(rec.detector ?? "—")}
                        </div>
                        {typeof rec.explain === "string" && rec.explain && (
                          <div className="finding-explain">{rec.explain}</div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </details>
            )}

            <details className="mt-12">
              <summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>
                Trace JSON
              </summary>
              <pre className="pre-json mt-12">{prettyJson(incident.trace)}</pre>
            </details>

            <div className="incident-actions">
              {!readOnly && (
                <>
                  <button
                    type="button"
                    className="btn btn-primary btn-small"
                    disabled={isBusy}
                    onClick={() => void patchIncident(incident.id, "approved", "warn")}
                  >
                    Подтвердить · warn
                  </button>
                  <button
                    type="button"
                    className="btn btn-accent btn-small"
                    disabled={isBusy}
                    onClick={() => void patchIncident(incident.id, "approved", "ban")}
                  >
                    Подтвердить · ban
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-small"
                    disabled={isBusy}
                    onClick={() => void patchIncident(incident.id, "rejected")}
                  >
                    Отклонить
                  </button>
                </>
              )}
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => toggleExpanded(incident.id)}
              >
                {isExpanded ? "Скрыть журнал исполнения" : "Журнал исполнения"}
              </button>
              {!readOnly && (
                <button
                  type="button"
                  className="btn btn-danger btn-small"
                  disabled={isBusy}
                  onClick={() => void deleteIncident(incident.id)}
                >
                  Удалить
                </button>
              )}
            </div>

            {isExpanded && (
              <div className="mt-16">
                <h4>Журнал исполнения действий</h4>
                {execState?.loading && (
                  <div className="muted" style={{ fontSize: 13 }}>
                    <span className="spinner" /> Загружаем executions...
                  </div>
                )}
                {execState?.error && <div className="error-text">{execState.error}</div>}
                {execState?.loaded && !execState.error && execState.items.length === 0 && (
                  <div className="muted" style={{ fontSize: 13 }}>
                    Действия ещё не отправлены ботом.
                  </div>
                )}
                {execState?.loaded && execState.items.length > 0 && (
                  <div className="table-wrap">
                    <table className="exec-table">
                      <thead>
                        <tr>
                          <th>action_type</th>
                          <th>verdict</th>
                          <th>attempt</th>
                          <th>result (Telegram)</th>
                        </tr>
                      </thead>
                      <tbody>
                        {execState.items.map((exec) => (
                          <tr key={exec.id}>
                            <td>
                              <strong>{exec.action_type}</strong>
                              <div className="muted">{formatDateTime(exec.created_at)}</div>
                            </td>
                            <td>
                              <pre className="exec-cell-pre">{prettyJson(exec.verdict)}</pre>
                            </td>
                            <td>
                              <pre className="exec-cell-pre">{prettyJson(exec.attempt)}</pre>
                            </td>
                            <td>
                              <ExecutionResultCell item={exec} />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </article>
        );
      })}
    </>
  );
}
