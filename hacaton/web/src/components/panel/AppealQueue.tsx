import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, api, clearToken } from "../../api";
import { formatDateTime, prettyJson } from "../../format";
import "./appeals.css";

type Decision = "resolved" | "rejected";
interface Appeal {
  id: number;
  incident_id: number;
  status: "open" | Decision;
  reason: string;
  created_at: string;
  sla_due_at: string | null;
  resolved_at: string | null;
  incident: {
    platform: string;
    chat_id: string | null;
    username: string | null;
    user_id: string | null;
    text: string;
    dry_run: boolean;
    trace: unknown;
  } | null;
}
interface Page {
  items: Appeal[];
  total: number;
  can_resolve: boolean;
}
const pageSize = 10;
const labels = {
  open: "Открытые",
  resolved: "Принятые",
  rejected: "Отклонённые",
  overdue: "Просроченные",
  all: "Все апелляции",
};

export function DryRunBadge() {
  return (
    <span data-testid="incident-dry-run" className="badge badge-sage">
      Dry-run · без санкций
    </span>
  );
}

function SlaBadge({ row, now }: { row: Appeal; now: number }) {
  const due = row.sla_due_at;
  if (!due)
    return (
      <span className="badge" data-testid="appeal-sla">
        SLA не задан
      </span>
    );
  const delta = Date.parse(due) - (row.resolved_at ? Date.parse(row.resolved_at) : now);
  const late = delta <= 0;
  const minutes = Math.ceil(Math.abs(delta) / 60000);
  const duration = `${Math.floor(minutes / 60)} ч ${minutes % 60} мин`;
  const text =
    row.status === "open"
      ? `${late ? "просрочено на" : "осталось"} ${duration}`
      : late
        ? "нарушен"
        : "соблюдён";
  return (
    <span
      data-testid="appeal-sla"
      title={`Срок: ${formatDateTime(due)}`}
      className={`badge ${late ? "badge-danger" : row.status === "open" && minutes <= 60 ? "badge-warn" : "badge-ok"}`}
    >
      SLA · {text}
    </span>
  );
}

export function AppealQueue({
  revision,
  onResolved,
}: {
  revision: number;
  onResolved: () => void;
}) {
  const navigate = useNavigate();
  const [filter, setFilter] = useState("open");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<Page>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [pending, setPending] = useState<number>();
  const [now, setNow] = useState(Date.now);
  const message = useCallback(
    (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
      }
      return err instanceof Error ? err.message : "Ошибка при работе с апелляциями";
    },
    [navigate],
  );

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 15000);
    return () => window.clearInterval(timer);
  }, []);
  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(""), 5000);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    if (pending !== undefined) return;
    const controller = new AbortController();
    const { signal } = controller;
    const params = new URLSearchParams({
      kind: "appeal",
      limit: String(pageSize),
      offset: String(offset),
    });
    if (filter === "overdue") params.set("overdue", "true");
    else if (filter !== "all") params.set("status", filter);
    setLoading(true);
    setError("");
    api<Page>(`/api/panel/appeals?${params}`, { signal, cache: revision ? "no-store" : "default" })
      .then((data) => {
        if (signal.aborted) return;
        if (offset > 0 && !data.items.length) setOffset(0);
        else setPage(data);
      })
      .catch((err) => {
        if (!signal.aborted) setError(message(err));
      })
      .finally(() => {
        if (!signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [filter, offset, message, revision, pending]);

  async function resolve(id: number, status: Decision) {
    if (!page?.can_resolve || pending !== undefined || loading) return;
    setPending(id);
    setToast("");
    const items =
      filter === "all"
        ? page.items.map((row) =>
            row.id === id ? { ...row, status, resolved_at: new Date().toISOString() } : row,
          )
        : page.items.filter((row) => row.id !== id);
    setPage({ ...page, items, total: page.total + items.length - page.items.length });
    try {
      await api(`/api/panel/appeals/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
      setToast(`Апелляция #${id} ${status === "resolved" ? "принята" : "отклонена"}`);
      onResolved();
    } catch (err) {
      setPage(page);
      setToast(`Не удалось сохранить решение: ${message(err)}`);
    } finally {
      setPending(undefined);
    }
  }

  const busy = loading || pending !== undefined;
  return (
    <section className="appeal-queue" data-testid="appeal-queue" aria-label="Апелляции">
      <div className="appeal-bar">
        <h2>Апелляции {page && <span className="badge">{page.total}</span>}</h2>
        <select
          className="inline-select"
          data-testid="appeal-filter"
          aria-label="Статус апелляций"
          value={filter}
          disabled={pending !== undefined}
          onChange={(event) => {
            setPage(undefined);
            setOffset(0);
            setFilter(event.target.value);
          }}
        >
          {Object.entries(labels).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </div>
      {error && (
        <div className="banner banner-danger" role="alert">
          {error}{" "}
          <button type="button" className="btn btn-ghost btn-small" onClick={onResolved}>
            Повторить
          </button>
        </div>
      )}
      {busy && (
        <p className="muted" role="status">
          {loading ? "Обновляем очередь…" : "Сохраняем решение…"}
        </p>
      )}
      {!busy && !error && !page?.items.length && (
        <p className="muted">Нет апелляций по этому фильтру.</p>
      )}
      {page?.items.map((row) => {
        const incident = row.incident;
        return (
          <article
            className="incident-card"
            key={row.id}
            data-testid="appeal-card"
            data-appeal-id={row.id}
            data-incident-id={row.incident_id}
          >
            <div className="appeal-bar">
              <strong>
                #{row.id} · Инцидент #{row.incident_id}
              </strong>
              <SlaBadge row={row} now={now} />
            </div>
            <div className="incident-meta">
              <span>{formatDateTime(row.created_at)}</span>
              {incident && (
                <span>
                  {incident.username ? `@${incident.username}` : incident.user_id} ·{" "}
                  {incident.platform} / {incident.chat_id}
                </span>
              )}
              {incident?.dry_run && <DryRunBadge />}
            </div>
            <p data-testid="appeal-reason">
              <strong>Причина:</strong> {row.reason || "Не указана"}
            </p>
            {incident ? (
              <>
                <div className="incident-text">{incident.text || "—"}</div>
                <details data-testid="appeal-trace">
                  <summary>Полная трассировка · Trace JSON</summary>
                  <pre className="pre-json">{prettyJson(incident.trace)}</pre>
                </details>
              </>
            ) : (
              <p className="muted">Инцидент недоступен</p>
            )}
            {row.status !== "open" ? (
              <p>
                {row.status === "resolved" ? "Принята · ложное срабатывание" : "Отклонена"} ·{" "}
                {formatDateTime(row.resolved_at)}
              </p>
            ) : (
              incident &&
              (page.can_resolve ? (
                <div className="appeal-actions">
                  <button
                    type="button"
                    data-testid="appeal-accept"
                    className="btn btn-primary"
                    disabled={busy || !!error}
                    onClick={() => void resolve(row.id, "resolved")}
                  >
                    Принять (ложное срабатывание)
                  </button>
                  <button
                    type="button"
                    data-testid="appeal-reject"
                    className="btn btn-ghost"
                    disabled={busy || !!error}
                    onClick={() => void resolve(row.id, "rejected")}
                  >
                    Отклонить
                  </button>
                </div>
              ) : (
                <span className="muted">Только просмотр</span>
              ))
            )}
          </article>
        );
      })}
      {page && (offset > 0 || page.total > pageSize) && (
        <div className="appeal-bar">
          <button
            type="button"
            className="btn btn-ghost"
            disabled={busy || !offset}
            onClick={() => setOffset(offset - pageSize)}
          >
            Назад
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={busy || offset + pageSize >= page.total}
            onClick={() => setOffset(offset + pageSize)}
          >
            Далее
          </button>
        </div>
      )}
      {toast && (
        <div className="toast" data-testid="appeal-toast" role="status">
          {toast}
        </div>
      )}
    </section>
  );
}
