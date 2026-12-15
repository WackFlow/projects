import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api, clearToken } from "../../api";
import { formatDateTime, formatNumber, formatUsd } from "../../format";
import type { IncidentItem, MeData, PanelTab, StatsData } from "../../panel-types";
import { VerdictBadge } from "../VerdictBadge";

interface OverviewTabProps {
  me: MeData;
  onSelectTab: (tab: PanelTab) => void;
}

export function OverviewTab({ me, onSelectTab }: OverviewTabProps) {
  const navigate = useNavigate();
  const [stats, setStats] = useState<StatsData | null>(null);
  const [incidents, setIncidents] = useState<IncidentItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [statsData, incidentsData] = await Promise.all([
        api<StatsData>("/api/panel/stats?days=7"),
        api<{ items: IncidentItem[]; total: number }>("/api/panel/incidents?limit=5"),
      ]);
      setStats(statsData);
      setIncidents(incidentsData.items);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearToken();
        navigate("/login", { replace: true });
        return;
      }
      setError(err instanceof Error ? err.message : "Не удалось загрузить обзор");
    } finally {
      setLoading(false);
    }
  }, [navigate]);

  useEffect(() => {
    void load();
  }, [load]);

  const orgName = me.org?.name ?? "Без организации";

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Обзор</h1>
          <p>
            Здравствуйте, {me.user.name || me.user.email || "пользователь"}. Организация: {orgName}
            {me.org?.is_demo ? " · демо-режим" : ""}.
          </p>
        </div>
        <div className="inline-actions" style={{ marginTop: 0 }}>
          <Link to="/playground" className="btn btn-ghost btn-small">
            Playground
          </Link>
          <Link to="/profile" className="btn btn-ghost btn-small">
            Профиль
          </Link>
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
          <span className="spinner" /> Загружаем обзор...
        </div>
      )}

      {stats && (
        <>
          <div className="cards">
            <div className="metric-card">
              <div className="metric-value">{formatNumber(stats.messages_total)}</div>
              <div className="metric-label">сообщений за 7 дней</div>
            </div>
            <div className="metric-card">
              <div className="metric-value">{formatNumber(stats.incidents_total)}</div>
              <div className="metric-label">инцидентов за 7 дней</div>
              <div className="metric-note">
                всего за всё время: {formatNumber(stats.all_time_incidents)}
              </div>
            </div>
            <div className="metric-card">
              <div className="metric-value">{formatNumber(stats.llm_calls)}</div>
              <div className="metric-label">фактических вызовов LLM</div>
              <div className="metric-note">расход (оценка): {formatUsd(stats.llm_cost_micros)}</div>
            </div>
            <div className="metric-card accent">
              <div className="metric-value">{formatNumber(stats.tokens_saved)}</div>
              <div className="metric-label">сэкономлено токенов (оценка)</div>
              <div className="metric-note">
                пропущено вызовов: {formatNumber(stats.llm_skipped_calls + stats.llm_cached_calls)}
              </div>
            </div>
          </div>

          <div className="split-2 mt-16">
            <div className="panel-section" style={{ marginTop: 0 }}>
              <div className="incident-top" style={{ marginBottom: 10 }}>
                <h3 style={{ margin: 0 }}>Последние инциденты</h3>
                <button
                  type="button"
                  className="btn btn-quiet btn-small"
                  onClick={() => onSelectTab("incidents")}
                >
                  Все инциденты
                </button>
              </div>
              {incidents.length === 0 && (
                <p className="muted" style={{ fontSize: 13, margin: 0 }}>
                  Инцидентов пока нет. Подключите чат и проверьте сообщения в Playground.
                </p>
              )}
              {incidents.map((incident) => (
                <div
                  key={incident.id}
                  style={{
                    padding: "10px 0",
                    borderBottom: "1px solid var(--color-line)",
                  }}
                >
                  <div className="incident-top">
                    <VerdictBadge verdict={incident.verdict} />
                    <span className="muted" style={{ fontSize: 12 }}>
                      {formatDateTime(incident.created_at)}
                    </span>
                  </div>
                  <div className="finding-meta">
                    #{incident.id} · {incident.category || "без категории"} · score {incident.score}
                  </div>
                  <div className="incident-text" style={{ margin: "6px 0 0" }}>
                    {incident.text
                      ? incident.text.length > 220
                        ? `${incident.text.slice(0, 220)}…`
                        : incident.text
                      : "—"}
                  </div>
                </div>
              ))}
            </div>

            <div className="panel-section" style={{ marginTop: 0 }}>
              <h3>Быстрые переходы</h3>
              <div className="stack">
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => onSelectTab("chats")}
                >
                  Чаты и правила
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => onSelectTab("incidents")}
                >
                  Лента инцидентов и журнал исполнения
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => onSelectTab("stats")}
                >
                  Статистика и расход LLM
                </button>
                <button type="button" className="btn btn-ghost" onClick={() => onSelectTab("llm")}>
                  Настройки LLM-судьи
                </button>
                <Link to="/playground" className="btn btn-accent">
                  Проверить текст в Playground
                </Link>
              </div>
            </div>
          </div>
        </>
      )}
    </>
  );
}
