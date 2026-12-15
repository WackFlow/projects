import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, api, categoryLabel, clearToken } from "../../api";
import {
  formatCostMicros,
  formatDate,
  formatDateTime,
  formatNumber,
  formatUsd,
} from "../../format";
import type { StatsData } from "../../panel-types";

const PERIODS: { value: number; label: string }[] = [
  { value: 1, label: "1 день" },
  { value: 7, label: "7 дней" },
  { value: 30, label: "30 дней" },
];

interface StatsTabProps {
  compact?: boolean;
}

export function StatsTab({ compact = false }: StatsTabProps) {
  const navigate = useNavigate();
  const [days, setDays] = useState(7);
  const [stats, setStats] = useState<StatsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await api<StatsData>(`/api/panel/stats?days=${days}`);
      setStats(data);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setError(err instanceof Error ? err.message : "Не удалось загрузить статистику");
    } finally {
      setLoading(false);
    }
  }, [days, navigate]);

  useEffect(() => {
    void load();
  }, [load]);

  const dayRows = stats ? Object.entries(stats.by_day).sort(([a], [b]) => (a < b ? 1 : -1)) : [];
  const categoryRows = stats ? Object.entries(stats.categories).sort(([, a], [, b]) => b - a) : [];
  const categoryMax = Math.max(1, ...categoryRows.map(([, value]) => value));

  return (
    <>
      <div className={compact ? "panel-header compact" : "panel-header"}>
        <div>
          {compact ? <h2>Статистика и расход LLM</h2> : <h1>Статистика</h1>}
          <p>
            Фактические вызовы LLM, пропущенные вызовы и оценка экономии показаны раздельно, чтобы
            не смешивать расход с расчётной выгодой.
          </p>
        </div>
        <div className="tag-row">
          {PERIODS.map((period) => (
            <button
              key={period.value}
              type="button"
              className={
                days === period.value ? "btn btn-primary btn-small" : "btn btn-ghost btn-small"
              }
              onClick={() => setDays(period.value)}
            >
              {period.label}
            </button>
          ))}
        </div>
      </div>

      {error && (
        <div className="banner banner-danger">
          {error}{" "}
          <button type="button" className="btn btn-ghost btn-small" onClick={() => void load()}>
            Повторить
          </button>
        </div>
      )}
      {loading && !stats && (
        <div className="banner">
          <span className="spinner" /> Загружаем статистику...
        </div>
      )}

      {stats && (
        <>
          <div className="panel-section" style={{ marginTop: 0 }}>
            <h3>Трафик</h3>
            <div className="cards">
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.messages_total)}</div>
                <div className="metric-label">сообщений за {stats.days} дн.</div>
              </div>
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.incidents_total)}</div>
                <div className="metric-label">инцидентов за {stats.days} дн.</div>
              </div>
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.all_time_incidents)}</div>
                <div className="metric-label">инцидентов за всё время</div>
              </div>
              <div className="metric-card">
                <div className="metric-value">
                  {stats.messages_total > 0
                    ? `${((stats.incidents_total / stats.messages_total) * 100).toFixed(1)}%`
                    : "0%"}
                </div>
                <div className="metric-label">доля инцидентов</div>
              </div>
            </div>
          </div>

          <div className="panel-section">
            <h3>Фактические вызовы LLM и расход</h3>
            <div className="cards">
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.llm_calls)}</div>
                <div className="metric-label">llm_calls — реальные вызовы модели</div>
              </div>
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.llm_prompt_tokens)}</div>
                <div className="metric-label">prompt_tokens</div>
              </div>
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.llm_completion_tokens)}</div>
                <div className="metric-label">completion_tokens</div>
              </div>
              <div className="metric-card accent">
                <div className="metric-value">{formatUsd(stats.llm_cost_micros)}</div>
                <div className="metric-label">расход — оценка по тарифу</div>
                <div className="metric-note">{formatCostMicros(stats.llm_cost_micros)}</div>
              </div>
            </div>
          </div>

          <div className="panel-section">
            <h3>Пропущенные вызовы и кэш</h3>
            <div className="cards">
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.llm_skipped_calls)}</div>
                <div className="metric-label">llm_skipped_calls — вызов пропущен</div>
              </div>
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.llm_cached_calls)}</div>
                <div className="metric-label">llm_cached_calls — ответ из кэша</div>
              </div>
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.llm_limit_skips)}</div>
                <div className="metric-label">llm_limit_skips — превышен лимит</div>
              </div>
              <div className="metric-card">
                <div className="metric-value">{formatNumber(stats.llm_failed_calls)}</div>
                <div className="metric-label">llm_failed_calls — ошибки/таймауты</div>
              </div>
            </div>
          </div>

          <div className="panel-section">
            <h3>Оценка сэкономленных токенов</h3>
            <div className="cards">
              <div className="metric-card accent" style={{ gridColumn: "span 2" }}>
                <div className="metric-value">{formatNumber(stats.tokens_saved)}</div>
                <div className="metric-label">
                  tokens_saved — оценка токенов, которые не пришлось отправить модели
                </div>
                <div className="metric-note">
                  Это расчётная оценка, а не фактический расход. Она не суммируется с llm_calls и
                  cost.
                </div>
              </div>
              <div className="metric-card">
                <div className="metric-value">
                  {formatNumber(stats.llm_cached_calls + stats.llm_skipped_calls)}
                </div>
                <div className="metric-label">всего вызовов не дошло до модели</div>
              </div>
            </div>
          </div>

          <div className="panel-section">
            <h3>По дням</h3>
            {dayRows.length === 0 ? (
              <p className="muted" style={{ fontSize: 13, margin: 0 }}>
                За выбранный период ещё нет агрегированных данных.
              </p>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>День</th>
                      <th>Сообщения</th>
                      <th>Инциденты</th>
                      <th>LLM-вызовы</th>
                      <th>Prompt</th>
                      <th>Completion</th>
                      <th>Расход (оценка)</th>
                      <th>Кэш</th>
                      <th>Пропуски (лимит)</th>
                      <th>Ошибки LLM</th>
                      <th>Сэкономлено (оценка)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dayRows.map(([day, row]) => (
                      <tr key={day}>
                        <td>{formatDate(day)}</td>
                        <td>{formatNumber(row.messages)}</td>
                        <td>{formatNumber(row.incidents)}</td>
                        <td>{formatNumber(row.llm_calls)}</td>
                        <td>{formatNumber(row.llm_prompt_tokens)}</td>
                        <td>{formatNumber(row.llm_completion_tokens)}</td>
                        <td>{formatUsd(row.llm_cost_micros)}</td>
                        <td>{formatNumber(row.llm_cached_calls)}</td>
                        <td>
                          {formatNumber(row.llm_skipped_calls)} ({formatNumber(row.llm_limit_skips)}
                          )
                        </td>
                        <td>{formatNumber(row.llm_failed_calls)}</td>
                        <td>{formatNumber(row.tokens_saved)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="split-2 mt-16">
            <div className="panel-section" style={{ marginTop: 0 }}>
              <h3>Категории</h3>
              {categoryRows.length === 0 ? (
                <p className="muted" style={{ fontSize: 13, margin: 0 }}>
                  Данных по категориям пока нет.
                </p>
              ) : (
                <div className="cat-bars">
                  {categoryRows.map(([category, value]) => (
                    <div className="cat-bar-row" key={category}>
                      <span>{categoryLabel(category)}</span>
                      <div className="cat-bar-track">
                        <div
                          className="cat-bar-fill"
                          style={{ width: `${Math.max(4, (value / categoryMax) * 100)}%` }}
                        />
                      </div>
                      <span>{formatNumber(value)}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="panel-section" style={{ marginTop: 0 }}>
              <h3>Топ нарушителей</h3>
              {stats.top_violators.length === 0 ? (
                <p className="muted" style={{ fontSize: 13, margin: 0 }}>
                  Нарушителей пока нет.
                </p>
              ) : (
                <div className="table-wrap">
                  <table className="simple">
                    <thead>
                      <tr>
                        <th>Пользователь</th>
                        <th>ID</th>
                        <th>Инцидентов</th>
                      </tr>
                    </thead>
                    <tbody>
                      {stats.top_violators.map((item) => (
                        <tr key={item.user_id}>
                          <td>{item.username ? `@${item.username}` : "—"}</td>
                          <td className="mono">{item.user_id}</td>
                          <td>{formatNumber(item.incidents)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>

          <div className="panel-section">
            <h3>Активность участников</h3>
            {stats.top_active.length === 0 ? (
              <p className="muted" style={{ fontSize: 13, margin: 0 }}>
                Данных активности пока нет.
              </p>
            ) : (
              <div className="table-wrap">
                <table className="simple">
                  <thead>
                    <tr>
                      <th>Пользователь</th>
                      <th>ID</th>
                      <th>Сообщений</th>
                      <th>Первое появление</th>
                      <th>Последнее появление</th>
                    </tr>
                  </thead>
                  <tbody>
                    {stats.top_active.map((item) => (
                      <tr key={item.user_id}>
                        <td>{item.username ? `@${item.username}` : "—"}</td>
                        <td className="mono">{item.user_id}</td>
                        <td>{formatNumber(item.messages)}</td>
                        <td>{formatDateTime(item.first_seen)}</td>
                        <td>{formatDateTime(item.last_seen)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
    </>
  );
}
