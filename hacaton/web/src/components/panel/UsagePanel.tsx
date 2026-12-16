import { useCallback, useEffect, useState } from "react";
import {
  answerTrainer,
  type BotDiagnosticsData,
  fetchBotDiagnostics,
  fetchOnboarding,
  fetchTrainerScenarios,
  fetchUsage,
  generateDigest,
  type OnboardingData,
  type TrainerAnswer,
  type TrainerScenario,
  type UsageData,
} from "../../api";

function formatUsd(micros: number): string {
  return `$${(micros / 1_000_000).toFixed(2)}`;
}

export function UsageAndOnboardingPanels() {
  const [onboarding, setOnboarding] = useState<OnboardingData | null>(null);
  const [usage, setUsage] = useState<UsageData | null>(null);
  const [diagnostics, setDiagnostics] = useState<BotDiagnosticsData | null>(null);
  const [digestMessage, setDigestMessage] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const [onboardingData, usageData, diagnosticsData] = await Promise.all([
        fetchOnboarding(),
        fetchUsage(),
        fetchBotDiagnostics(),
      ]);
      setOnboarding(onboardingData);
      setUsage(usageData);
      setDiagnostics(diagnosticsData);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить использование");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function onGenerateDigest() {
    try {
      const digest = await generateDigest();
      const payload = digest.payload as { incidents_total?: number };
      setDigestMessage(
        `Дайджест #${digest.id} сформирован: инцидентов ${payload.incidents_total ?? 0}`,
      );
    } catch (err) {
      setDigestMessage(err instanceof Error ? err.message : "Не удалось сформировать дайджест");
    }
  }

  return (
    <section className="split-2 mt-16" aria-label="Онбординг, квоты и диагностика">
      <section
        className="panel-section"
        style={{ marginTop: 0 }}
        aria-labelledby="onboarding-title"
      >
        <div className="incident-top">
          <h3 id="onboarding-title" style={{ margin: 0 }}>
            Онбординг организации
          </h3>
          <span className="badge">{onboarding ? `${onboarding.percent}%` : "…"}</span>
        </div>
        {error && <div className="error-text">{error}</div>}
        {onboarding && (
          <>
            <div
              role="progressbar"
              aria-valuenow={onboarding.percent}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-label="Прогресс онбординга"
              style={{ height: 8, background: "rgba(255,255,255,0.1)", borderRadius: 6 }}
            >
              <div
                style={{
                  width: `${onboarding.percent}%`,
                  height: "100%",
                  background: "var(--accent, #5b8cff)",
                  borderRadius: 6,
                }}
              />
            </div>
            <ul style={{ listStyle: "none", padding: 0, marginTop: 12 }}>
              {onboarding.steps.map((step) => (
                <li key={step.key} style={{ marginBottom: 6 }}>
                  <span aria-hidden="true">{step.done ? "✓" : "○"}</span> {step.title}
                </li>
              ))}
            </ul>
            {onboarding.next_step && (
              <p className="muted" style={{ fontSize: 13 }}>
                Следующий шаг: {onboarding.next_step.title}
              </p>
            )}
          </>
        )}
      </section>

      <section className="panel-section" style={{ marginTop: 0 }} aria-labelledby="usage-title">
        <div className="incident-top">
          <h3 id="usage-title" style={{ margin: 0 }}>
            Использование и квоты
          </h3>
          <span className="badge">{usage ? `план ${usage.plan}` : "…"}</span>
        </div>
        {usage && (
          <>
            <dl className="kv-list">
              <dt>Чаты</dt>
              <dd>
                {usage.usage.chats} / {usage.limits.chats > 0 ? usage.limits.chats : "∞"}
              </dd>
              <dt>Сообщения сегодня</dt>
              <dd>
                {usage.usage.messages_today} /{" "}
                {usage.limits.messages_today > 0 ? usage.limits.messages_today : "∞"}
              </dd>
              <dt>Токены LLM сегодня</dt>
              <dd>
                {usage.usage.llm_tokens_today} /{" "}
                {usage.limits.llm_tokens_today > 0 ? usage.limits.llm_tokens_today : "∞"}
              </dd>
              <dt>Расход LLM сегодня</dt>
              <dd>
                {formatUsd(usage.usage.llm_cost_micros_today)} /{" "}
                {usage.limits.llm_cost_micros_today > 0
                  ? formatUsd(usage.limits.llm_cost_micros_today)
                  : "∞"}
              </dd>
              <dt>Вебхуки</dt>
              <dd>
                {usage.usage.webhooks} / {usage.limits.webhooks > 0 ? usage.limits.webhooks : "∞"}
              </dd>
            </dl>
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => void onGenerateDigest()}
              >
                Сформировать дайджест инцидентов
              </button>
              <button type="button" className="btn btn-quiet btn-small" onClick={() => void load()}>
                Обновить
              </button>
            </div>
            {digestMessage && <p className="muted">{digestMessage}</p>}
          </>
        )}
        {diagnostics && (
          <div className="mt-12">
            <h4>Диагностика бота и приватность</h4>
            <p className="muted" style={{ fontSize: 13 }}>
              Чатов: {diagnostics.summary.chats_total}, здоровых: {diagnostics.summary.healthy}, с
              нехваткой прав: {diagnostics.summary.with_missing_permissions}. Сырой текст сообщений
              не хранится, контекст маскируется и живёт{" "}
              {String(diagnostics.privacy.context_ttl_seconds ?? "")} сек.
            </p>
            {diagnostics.chats.some((chat) => chat.missing_permissions.length > 0) && (
              <ul>
                {diagnostics.chats
                  .filter((chat) => chat.missing_permissions.length > 0)
                  .map((chat) => (
                    <li key={chat.chat_id}>
                      Чат #{chat.chat_id}: не хватает {chat.missing_permissions.join(", ")}
                    </li>
                  ))}
              </ul>
            )}
          </div>
        )}
      </section>
    </section>
  );
}

export function PolicyTools({
  chatId,
  onApplied,
}: {
  chatId: number;
  onApplied: () => Promise<void>;
}) {
  const [documentText, setDocumentText] = useState("");
  const [rollbackVersion, setRollbackVersion] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  async function onExport() {
    setBusy(true);
    try {
      const { exportPolicy } = await import("../../api");
      const document = await exportPolicy(chatId);
      setDocumentText(JSON.stringify(document, null, 2));
      setMessage("Политика экспортирована в поле JSON.");
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Не удалось экспортировать политику");
    } finally {
      setBusy(false);
    }
  }

  async function onImport() {
    setBusy(true);
    try {
      const parsed = JSON.parse(documentText) as Record<string, unknown>;
      const { importPolicy } = await import("../../api");
      const result = await importPolicy(chatId, parsed);
      await onApplied();
      setMessage(`Политика импортирована, версия ${String(result.policy_version ?? "?")}`);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Некорректный JSON или ошибка импорта");
    } finally {
      setBusy(false);
    }
  }

  async function onRollback() {
    const version = Number(rollbackVersion);
    if (!Number.isInteger(version) || version < 1) {
      setMessage("Укажите номер версии для отката");
      return;
    }
    setBusy(true);
    try {
      const { rollbackPolicy } = await import("../../api");
      const result = await rollbackPolicy(chatId, version);
      await onApplied();
      setMessage(
        `Выполнен откат к версии ${version}, новая версия ${String(result.policy_version ?? "?")}`,
      );
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Не удалось выполнить откат");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="mt-16" aria-labelledby="policy-tools-title">
      <h2 id="policy-tools-title">Импорт, экспорт и откат политики</h2>
      <div className="inline-actions">
        <button
          type="button"
          className="btn btn-ghost btn-small"
          disabled={busy}
          onClick={() => void onExport()}
        >
          Экспорт JSON
        </button>
        <button
          type="button"
          className="btn btn-ghost btn-small"
          disabled={busy}
          onClick={() => void onImport()}
        >
          Импорт JSON
        </button>
        <input
          type="number"
          min={1}
          value={rollbackVersion}
          onChange={(event) => setRollbackVersion(event.target.value)}
          aria-label="Номер версии политики для отката"
          placeholder="версия"
          style={{ maxWidth: 110 }}
        />
        <button
          type="button"
          className="btn btn-ghost btn-small"
          disabled={busy}
          onClick={() => void onRollback()}
        >
          Откатить
        </button>
      </div>
      <label className="field-label" htmlFor="policy-json">
        JSON политики (schema_version 1.0)
      </label>
      <textarea
        id="policy-json"
        rows={8}
        value={documentText}
        onChange={(event) => setDocumentText(event.target.value)}
        placeholder='{"schema_version":"1.0","config":{...}}'
      />
      {message && <p className="muted">{message}</p>}
    </section>
  );
}

export function TrainerPanel() {
  const [scenarios, setScenarios] = useState<TrainerScenario[]>([]);
  const [answers, setAnswers] = useState<Record<string, TrainerAnswer>>({});
  const [error, setError] = useState("");

  useEffect(() => {
    fetchTrainerScenarios()
      .then(setScenarios)
      .catch((err) =>
        setError(err instanceof Error ? err.message : "Не удалось загрузить тренажёр"),
      );
  }, []);

  async function onAnswer(scenarioId: string, answer: "safe" | "malicious") {
    try {
      const result = await answerTrainer(scenarioId, answer);
      setAnswers((current) => ({ ...current, [scenarioId]: result }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка проверки ответа");
    }
  }

  return (
    <section className="panel-section" aria-labelledby="trainer-title">
      <h2 id="trainer-title">Тренажёр анти-фишинга</h2>
      <p className="muted">
        Определите, является ли сообщение безопасным или вредоносным. Ответы сопровождаются
        объяснением и признаками риска.
      </p>
      {error && <div className="error-text">{error}</div>}
      <div className="cards">
        {scenarios.map((scenario) => {
          const result = answers[scenario.id];
          return (
            <article key={scenario.id} className="metric-card" aria-label={scenario.title}>
              <h3>{scenario.title}</h3>
              <p>{scenario.text}</p>
              <div className="inline-actions">
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  onClick={() => void onAnswer(scenario.id, "safe")}
                >
                  Безопасно
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  onClick={() => void onAnswer(scenario.id, "malicious")}
                >
                  Вредоносно
                </button>
              </div>
              {result && (
                <div role="status">
                  <strong>
                    {result.correct ? "Верно" : `Неверно, правильный ответ: ${result.expected}`}
                  </strong>
                  <p>{result.explanation}</p>
                  {result.red_flags.length > 0 && (
                    <p className="muted">Признаки: {result.red_flags.join(", ")}</p>
                  )}
                </div>
              )}
            </article>
          );
        })}
      </div>
    </section>
  );
}
