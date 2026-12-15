import { useCallback, useEffect, useState } from "react";
import { api } from "../../api";
import { formatDateTime } from "../../format";
import type { OutboxDeadItem, OutboxSummary, SuperadminOutboxResponse } from "../../panel-types";

interface OutboxPanelProps {
  mode: "org" | "superadmin";
}

function formatAge(seconds: number | null): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${Math.round(seconds)} с`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} мин ${Math.round(seconds % 60)} с`;
  return `${Math.floor(seconds / 3600)} ч ${Math.floor((seconds % 3600) / 60)} мин`;
}

function errorDetail(item: OutboxDeadItem): string {
  const last = item.diagnostics?.last_failure;
  if (last && typeof last === "object") {
    const detail = String((last as Record<string, unknown>).detail ?? "");
    const errorType = String((last as Record<string, unknown>).error_type ?? "");
    if (detail || errorType) return [errorType, detail].filter(Boolean).join(": ");
  }
  const result = item.result ?? {};
  return String(result.detail ?? result.error_type ?? "");
}

export function OutboxPanel({ mode }: OutboxPanelProps) {
  const [summary, setSummary] = useState<OutboxSummary | null>(null);
  const [dead, setDead] = useState<OutboxDeadItem[]>([]);
  const [deadTotal, setDeadTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      if (mode === "superadmin") {
        const data = await api<SuperadminOutboxResponse>("/api/panel/superadmin/outbox");
        setSummary(data.summary);
        setDead(data.dead);
        setDeadTotal(data.dead_total);
      } else {
        const [summaryData, deadData] = await Promise.all([
          api<OutboxSummary>("/api/panel/outbox/summary"),
          api<{ items: OutboxDeadItem[]; total: number }>("/api/panel/outbox/dead"),
        ]);
        setSummary(summaryData);
        setDead(deadData.items);
        setDeadTotal(deadData.total);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить очередь действий");
    } finally {
      setLoading(false);
    }
  }, [mode]);

  useEffect(() => {
    void load();
  }, [load]);

  async function requeue(id: number) {
    if (busyId !== null) return;
    setBusyId(id);
    setError("");
    try {
      const path =
        mode === "superadmin"
          ? `/api/panel/superadmin/outbox/${id}/requeue`
          : `/api/panel/outbox/${id}/requeue`;
      await api(path, { method: "POST" });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось вернуть действие в очередь");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="panel-section" style={{ marginTop: 0 }}>
      <div className="incident-top" style={{ marginBottom: 10 }}>
        <h3 style={{ margin: 0 }}>Очередь действий (outbox)</h3>
        <button type="button" className="btn btn-ghost btn-small" onClick={() => void load()}>
          {loading ? "Обновление..." : "Обновить"}
        </button>
      </div>
      {error && <div className="banner banner-danger">{error}</div>}
      <div className="cards">
        <div className="metric-card">
          <div className="metric-value">{summary?.queue_depth ?? "—"}</div>
          <div className="metric-label">глубина очереди</div>
          <div className="metric-note">
            pending: {summary?.pending ?? 0} · in_progress: {summary?.in_progress ?? 0}
          </div>
        </div>
        <div className="metric-card">
          <div className="metric-value">{formatAge(summary?.oldest_age_seconds ?? null)}</div>
          <div className="metric-label">возраст старейшего действия</div>
          <div className="metric-note">
            {summary?.oldest_created_at
              ? formatDateTime(summary.oldest_created_at)
              : "очередь пуста"}
          </div>
        </div>
        <div className="metric-card">
          <div className="metric-value">{summary?.dead ?? 0}</div>
          <div className="metric-label">terminal dead</div>
          <div className="metric-note">dead-записей для разбора: {deadTotal}</div>
        </div>
        <div className="metric-card">
          <div className="metric-value">{summary?.completed ?? 0}</div>
          <div className="metric-label">завершено</div>
          <div className="metric-note">лимиты: 20/мин на чат · 30/с глобально</div>
        </div>
      </div>

      {summary && Object.keys(summary.platforms).length > 0 && (
        <div className="table-wrap mt-16">
          <table className="simple">
            <thead>
              <tr>
                <th>Платформа</th>
                <th>Очередь</th>
                <th>Pending</th>
                <th>In progress</th>
                <th>Dead</th>
                <th>Старейшее</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(summary.platforms).map(([platform, row]) => (
                <tr key={platform}>
                  <td>{platform}</td>
                  <td>{row.queue_depth}</td>
                  <td>{row.pending}</td>
                  <td>{row.in_progress}</td>
                  <td>{row.dead}</td>
                  <td>{formatAge(row.oldest_age_seconds)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h4 className="mt-16" style={{ marginBottom: 8 }}>
        Dead-действия
      </h4>
      {dead.length === 0 ? (
        <p className="muted" style={{ marginTop: 0 }}>
          Dead-действий нет.
        </p>
      ) : (
        <div className="table-wrap">
          <table className="simple">
            <thead>
              <tr>
                <th>ID</th>
                {mode === "superadmin" && <th>Org</th>}
                <th>Чат</th>
                <th>Действие</th>
                <th>Попытки</th>
                <th>Причина</th>
                <th>Диагностика</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {dead.map((item) => (
                <tr key={item.id}>
                  <td>#{item.id}</td>
                  {mode === "superadmin" && <td>#{item.org_id}</td>}
                  <td>
                    {item.platform}:{item.chat_id}
                  </td>
                  <td>{item.action_type}</td>
                  <td>
                    {item.attempts}/{item.max_attempts}
                  </td>
                  <td>{String(item.diagnostics?.dead_reason ?? "dead")}</td>
                  <td style={{ maxWidth: 320, wordBreak: "break-word" }}>
                    {errorDetail(item) || "—"}
                    <div className="muted" style={{ fontSize: 11 }}>
                      key: {item.idempotency_key}
                    </div>
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn btn-ghost btn-small"
                      disabled={busyId !== null}
                      onClick={() => void requeue(item.id)}
                    >
                      Вернуть в очередь
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
