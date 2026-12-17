import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../../api";

const moods = {
  positive: "Позитивное",
  neutral: "Нейтральное",
  negative: "Негативное",
  mixed: "Смешанное",
  unknown: "Не определено",
};
const risks = { low: "низкий", medium: "средний", high: "высокий", unknown: "не определён" };
const reasons = {
  no_byok: "Модель организации не подключена.",
  empty: "Нет сообщений для анализа.",
  budget: "Достигнут лимит расходов.",
  unavailable: "Модель временно недоступна.",
};

interface Summary {
  mood: keyof typeof moods;
  topics: string[];
  risk: keyof typeof risks;
  sample_size: number;
  flagged: number;
  byok_available: boolean;
}

interface Answer extends Summary {
  answer: string;
  source: "byok" | "fallback";
  reason: keyof typeof reasons | null;
}

export function ChatAnalyst({ chatId }: { chatId: number }) {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [question, setQuestion] = useState("");
  const [reply, setReply] = useState<{ question: string; data: Answer } | null>(null);
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const current = useRef<AbortController | null>(null);
  const request = useCallback(
    async (text?: string) => {
      if (current.current) return;
      const controller = new AbortController();
      current.current = controller;
      const { signal } = controller;
      const path = `/api/panel/chats/${chatId}/analyst`;
      setPending(text ? "Готовим ответ…" : "Загружаем сводку…");
      setError("");
      setReply(null);
      try {
        if (text) {
          const data = await api<Answer>(path, {
            method: "POST",
            body: JSON.stringify({ question: text }),
            signal,
          });
          if (signal.aborted) return;
          setSummary(data);
          setReply({ question: text, data });
          setQuestion("");
        } else {
          const data = await api<Summary>(path, { signal });
          if (!signal.aborted) setSummary(data);
        }
      } catch (err) {
        if (signal.aborted) return;
        const status = err instanceof ApiError ? err.status : 0;
        if ([401, 403, 404].includes(status)) {
          setSummary(null);
          setQuestion("");
          setError("Нет доступа к аналитике этого чата.");
        } else if (status === 429) {
          setError("Слишком много запросов. Попробуйте через минуту.");
        } else {
          setError("Не удалось получить данные. Попробуйте ещё раз.");
        }
      } finally {
        if (!signal.aborted) {
          current.current = null;
          setPending("");
        }
      }
    },
    [chatId],
  );

  useEffect(() => {
    void request();
    return () => {
      current.current?.abort();
      current.current = null;
    };
  }, [request]);

  return (
    <section className="chat-controls chat-analyst" aria-labelledby="chat-mood">
      <div className="chat-control-line">
        <h4 id="chat-mood">Настроение чата</h4>
        <button
          className="btn btn-ghost btn-small"
          type="button"
          disabled={!!pending}
          onClick={() => request()}
        >
          Обновить сводку
        </button>
      </div>
      {summary && (
        <>
          {summary.sample_size ? (
            <>
              <p>
                <strong>{moods[summary.mood]}</strong> · Риск: {risks[summary.risk]}
              </p>
              <p>Темы: {summary.topics.join(", ") || "не определены"}</p>
              <p className="muted">
                Последних сообщений: {summary.sample_size} · С признаками риска: {summary.flagged}
              </p>
            </>
          ) : (
            <p>Пока нет сообщений для анализа.</p>
          )}
          <h4>AI Analyst</h4>
          <p id="analyst-info" className="muted">
            {summary.byok_available
              ? "Вопрос и маскированные сообщения могут быть отправлены модели организации (BYOK). Не вводите личные данные."
              : "Без подключённой модели доступен локальный анализ."}{" "}
            Каждый вопрос рассматривается отдельно.
          </p>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (question.trim()) void request(question.trim());
            }}
          >
            <label htmlFor="analyst-question">Вопрос о чате</label>
            <textarea
              id="analyst-question"
              aria-describedby="analyst-info analyst-limit"
              placeholder="Какие темы вызывают споры?"
              rows={3}
              maxLength={500}
              required
              readOnly={!!pending}
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
            />
            <div className="chat-control-line">
              <span id="analyst-limit">{question.length} из 500 символов</span>
              <button
                type="submit"
                className="btn btn-primary btn-small"
                disabled={!!pending || !question.trim()}
              >
                Задать вопрос
              </button>
            </div>
          </form>
        </>
      )}
      <div role="status" aria-atomic="true">
        {pending}
        {reply && (
          <>
            <p>Вы: {reply.question}</p>
            <p>
              <strong>
                {reply.data.source === "byok" ? "Модель организации (BYOK)" : "Локальный ответ"}
              </strong>{" "}
              {reply.data.reason && reasons[reply.data.reason]}
            </p>
            <p className="analyst-answer">{reply.data.answer}</p>
          </>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
