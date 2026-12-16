import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ApiError,
  clearToken,
  downloadAnalyticsExport,
  fetchAnalyticsConfig,
  fetchAnalyticsOverview,
  importAnalyticsData,
  saveAnalyticsConfig,
} from "../api";
import { useConsole } from "../layouts/ConsoleLayout";
import type { AnalyticsConfigResponse, AnalyticsOverviewResponse } from "../panel-types";

const CSV_SAMPLE =
  "day,views,reach,subscribers,mentions\n2026-12-14,1200,950,310,4\n2026-12-15,1450,1100,318,6";

function sourceBadgeClass(status: string): string {
  if (status === "ok") return "badge badge-ok";
  if (status === "rate_limited" || status === "timeout") return "badge badge-warn";
  if (status === "not_configured" || status === "disabled") return "badge";
  return "badge badge-danger";
}

export function Analytics() {
  const { me } = useConsole();
  const navigate = useNavigate();
  const isDemo = Boolean(me.org?.is_demo);
  const [days, setDays] = useState(7);
  const [config, setConfig] = useState<AnalyticsConfigResponse | null>(null);
  const [overview, setOverview] = useState<AnalyticsOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [channel, setChannel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [clearKey, setClearKey] = useState(false);
  const [tgstatEnabled, setTgstatEnabled] = useState(true);
  const [vkEnabled, setVkEnabled] = useState(true);
  const [saving, setSaving] = useState(false);
  const [importFormat, setImportFormat] = useState<"csv" | "json">("csv");
  const [importText, setImportText] = useState("");
  const [importing, setImporting] = useState(false);

  const handleError = useCallback(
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

  const loadOverview = useCallback(async () => {
    try {
      const data = await fetchAnalyticsOverview(days);
      setOverview(data);
    } catch (err) {
      const message = handleError(err, "Не удалось загрузить аналитику");
      if (message) setError(message);
    }
  }, [days, handleError]);

  const loadConfig = useCallback(async () => {
    try {
      const data = await fetchAnalyticsConfig();
      setConfig(data);
      setChannel(data.tgstat.channel ?? "");
      setTgstatEnabled(data.tgstat.enabled);
      setVkEnabled(data.vk_stats.enabled);
    } catch (err) {
      const message = handleError(err, "Не удалось загрузить настройки аналитики");
      if (message) setError(message);
    }
  }, [handleError]);

  useEffect(() => {
    let cancelled = false;
    async function run() {
      setLoading(true);
      setError("");
      await Promise.all([loadConfig(), loadOverview()]);
      if (!cancelled) setLoading(false);
    }
    void run();
    return () => {
      cancelled = true;
    };
  }, [loadConfig, loadOverview]);

  async function saveConfig() {
    setError("");
    setSuccess("");
    setSaving(true);
    try {
      const data = await saveAnalyticsConfig({
        tgstat_api_key: apiKey.trim() || undefined,
        clear_tgstat_api_key: clearKey,
        tgstat_channel: channel.trim(),
        tgstat_enabled: tgstatEnabled,
        vk_stats_enabled: vkEnabled,
      });
      setConfig(data);
      setApiKey("");
      setClearKey(false);
      setSuccess("Настройки аналитики сохранены. Ключ хранится только в зашифрованном виде.");
      await loadOverview();
    } catch (err) {
      const message = handleError(err, "Не удалось сохранить настройки аналитики");
      if (message) setError(message);
    } finally {
      setSaving(false);
    }
  }

  async function runImport() {
    setError("");
    setSuccess("");
    if (!importText.trim()) {
      setError("Вставьте CSV или JSON для импорта");
      return;
    }
    setImporting(true);
    try {
      const result = await importAnalyticsData(importFormat, importText);
      setSuccess(`Импортировано строк: ${result.imported} (дни: ${result.days.join(", ")})`);
      setImportText("");
      await loadOverview();
    } catch (err) {
      const message = handleError(err, "Не удалось импортировать данные");
      if (message) setError(message);
    } finally {
      setImporting(false);
    }
  }

  async function exportData(format: "csv" | "json", kind: "analytics" | "events") {
    setError("");
    try {
      const file = await downloadAnalyticsExport({ format, kind, days });
      const url = URL.createObjectURL(file.blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = file.filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      const message = handleError(err, "Не удалось экспортировать данные");
      if (message) setError(message);
    }
  }

  const sources = overview?.sources;
  const fallbackActive = sources?.fallback === "manual_csv";

  return (
    <>
      <div className="panel-header">
        <div>
          <h1>Внешняя аналитика (BYOK)</h1>
          <p>
            TGStat API, статистика VK-сообщества, ручной импорт CSV/JSON и корреляция всплесков
            вступлений с анти-рейдом. <Link to="/app/overview">Аналитика модерации</Link>
          </p>
        </div>
        <div className="inline-actions" style={{ marginTop: 0 }}>
          <select
            aria-label="Период"
            value={days}
            onChange={(event) => setDays(Number(event.target.value))}
          >
            <option value={7}>7 дней</option>
            <option value={14}>14 дней</option>
            <option value={30}>30 дней</option>
          </select>
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={() => void loadOverview()}
          >
            Обновить
          </button>
        </div>
      </div>

      {isDemo && (
        <div className="banner banner-warn">
          Демо-организация: настройка ключей, импорт и внешние запросы ограничены (403).
        </div>
      )}
      {error && <div className="banner banner-danger">{error}</div>}
      {success && <div className="banner banner-ok">{success}</div>}

      <div className="panel-section">
        <h3>Источники и ключи</h3>
        {loading && !config && (
          <div className="banner">
            <span className="spinner" /> Загружаем настройки...
          </div>
        )}
        {config && (
          <>
            <div className="inline-actions" style={{ marginTop: 0, marginBottom: 12 }}>
              <span className={config.tgstat.key_configured ? "badge badge-ok" : "badge"}>
                TGStat ключ: {config.tgstat.key_configured ? config.tgstat.key_masked : "не задан"}
              </span>
              <span className={config.vk_stats.available ? "badge badge-ok" : "badge"}>
                VK stats: {config.vk_stats.available ? "доступны" : "не настроены"}
              </span>
              <span className="badge">hosts: {config.allowed_hosts.join(", ")}</span>
              <span className="badge">кеш {config.cache_ttl_seconds}с</span>
            </div>
            <div className="form-grid">
              <div>
                <label className="field-label" htmlFor="tgstat-channel">
                  Канал TGStat
                </label>
                <input
                  id="tgstat-channel"
                  type="text"
                  value={channel}
                  onChange={(event) => setChannel(event.target.value)}
                  placeholder="@channel или -100..."
                />
              </div>
              <div>
                <label className="field-label" htmlFor="tgstat-key">
                  API-ключ TGStat (только запись)
                </label>
                <input
                  id="tgstat-key"
                  type="password"
                  autoComplete="new-password"
                  value={apiKey}
                  onChange={(event) => setApiKey(event.target.value)}
                  placeholder={config.tgstat.key_configured ? "задан — пусто не менять" : ""}
                />
                {config.tgstat.key_configured && (
                  <div className="checkbox-row">
                    <label>
                      <input
                        type="checkbox"
                        checked={clearKey}
                        onChange={(event) => setClearKey(event.target.checked)}
                      />
                      очистить ключ
                    </label>
                  </div>
                )}
              </div>
              <div className="checkbox-row">
                <label>
                  <input
                    type="checkbox"
                    checked={tgstatEnabled}
                    onChange={(event) => setTgstatEnabled(event.target.checked)}
                  />
                  TGStat включён
                </label>
              </div>
              <div className="checkbox-row">
                <label>
                  <input
                    type="checkbox"
                    checked={vkEnabled}
                    onChange={(event) => setVkEnabled(event.target.checked)}
                  />
                  VK Stats включены
                </label>
              </div>
            </div>
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-primary btn-small"
                disabled={saving || isDemo}
                onClick={() => void saveConfig()}
              >
                {saving ? "Сохраняем..." : "Сохранить источники"}
              </button>
              <span className="muted">
                Запросы идут только на {config.allowed_hosts.join(", ")} с таймаутом{" "}
                {config.timeout_seconds}с; ПДн маскируются, ключи не возвращаются и не логируются.
              </span>
            </div>
          </>
        )}
      </div>

      {sources && (
        <div className="panel-section">
          <h3>Статус источников и корреляция</h3>
          <div className="inline-actions" style={{ marginTop: 0, marginBottom: 12 }}>
            <span className={sourceBadgeClass(sources.tgstat.status)}>
              TGStat: {sources.tgstat.status}
              {sources.tgstat.cached ? " (кеш)" : ""}
            </span>
            <span className={sourceBadgeClass(sources.vk.status)}>
              VK Stats: {sources.vk.status}
              {sources.vk.cached ? " (кеш)" : ""}
            </span>
            <span className="badge">ручных строк: {sources.manual.rows}</span>
            <span className={fallbackActive ? "badge badge-warn" : "badge badge-ok"}>
              {fallbackActive ? "режим: ручной/CSV фолбэк" : "режим: внешние источники"}
            </span>
          </div>
          <p className="muted" style={{ marginTop: 0 }}>
            {overview?.correlation.note}. Всплески вступлений:{" "}
            {overview?.correlation.join_spike_days.join(", ") || "нет"}; дни анти-рейда:{" "}
            {overview?.correlation.antiraid_days.join(", ") || "нет"}; совпали:{" "}
            {overview?.correlation.correlated_days.join(", ") || "нет"}.
          </p>
          <div className="table-wrap">
            <table className="simple">
              <thead>
                <tr>
                  <th>День</th>
                  <th>Вступления</th>
                  <th>Выходы</th>
                  <th>Заявки</th>
                  <th>Блок/рейд</th>
                  <th>Сообщения</th>
                  <th>Инциденты</th>
                  <th>Охват</th>
                  <th>Подписчики</th>
                  <th>Упоминания</th>
                  <th>Источник</th>
                </tr>
              </thead>
              <tbody>
                {(overview?.rows ?? []).map((row) => (
                  <tr key={row.day}>
                    <td className="mono">{row.day}</td>
                    <td>{row.joins}</td>
                    <td>{row.leaves}</td>
                    <td>{row.join_requests}</td>
                    <td>{row.blocked + row.raids}</td>
                    <td>{row.messages}</td>
                    <td>{row.incidents}</td>
                    <td>{row.views ?? "—"}</td>
                    <td>{row.subscribers ?? "—"}</td>
                    <td>{row.mentions ?? "—"}</td>
                    <td>{row.source}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <div className="panel-section">
        <h3>Импорт CSV/JSON и экспорт</h3>
        <p className="muted" style={{ marginTop: 0 }}>
          Ручной фолбэк, если внешний API-ключ не задан. CSV-колонки:{" "}
          <code className="mono">{CSV_SAMPLE.split("\n")[0]}</code>.
        </p>
        <div className="form-grid">
          <div>
            <label className="field-label" htmlFor="analytics-import-format">
              Формат импорта
            </label>
            <select
              id="analytics-import-format"
              value={importFormat}
              onChange={(event) => setImportFormat(event.target.value as "csv" | "json")}
            >
              <option value="csv">CSV</option>
              <option value="json">JSON</option>
            </select>
          </div>
          <div className="full">
            <label className="field-label" htmlFor="analytics-import-text">
              Данные для импорта
            </label>
            <textarea
              id="analytics-import-text"
              rows={5}
              value={importText}
              onChange={(event) => setImportText(event.target.value)}
              placeholder={CSV_SAMPLE}
            />
          </div>
        </div>
        <div className="inline-actions">
          <button
            type="button"
            className="btn btn-primary btn-small"
            disabled={importing || isDemo}
            onClick={() => void runImport()}
          >
            {importing ? "Импортируем..." : "Импортировать"}
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={() => void exportData("csv", "analytics")}
          >
            Экспорт аналитики CSV
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={() => void exportData("json", "analytics")}
          >
            Экспорт аналитики JSON
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={() => void exportData("csv", "events")}
          >
            Экспорт событий CSV
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={() => void exportData("json", "events")}
          >
            Экспорт событий JSON
          </button>
        </div>
      </div>
    </>
  );
}
