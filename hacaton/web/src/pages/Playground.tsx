import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { categoryLabel, checkText, fetchPublicConfig } from "../api";
import type { CheckResponse } from "../api-types";

interface Finding {
  rule_id: string;
  title: string;
  category: string;
  severity: string;
  score: number;
  detector: string;
  explain?: string;
}

const SAMPLES: { label: string; text: string }[] = [
  {
    label: "Фишинг",
    text: "Срочно! Ваш аккаунт Госуслуг заблокирован. Для восстановления перейдите на gosuslugi-pay.ru и укажите код из СМС.",
  },
  {
    label: "Вербовка",
    text: "Нужны ребята 18+ для лёгкой подработки: разложить товар по тайникам, оплата 50к в день наличными. Пиши в лс.",
  },
  {
    label: "Дропы",
    text: "Срочно нужны банковские карты для переводов. Снимаем 10% с каждого оборота, ваши реквизиты останутся у вас.",
  },
  {
    label: "Спам-рейд",
    text: "@everyone КУПИ ПОДПИСЧИКОВ В TIKTOK И INSTAGRAM ДЕШЕВО! 1000 ЛАЙКОВ ЗА 99 РУБЛЕЙ! ПИШИ ХОЧУ В ЛС!",
  },
  {
    label: "Токсичность",
    text: "Ты просто ошибка своих родителей, исчезни из чата навсегда, и лучше вообще из жизни.",
  },
  {
    label: "Безопасное предупреждение",
    text: "Осторожно: мошенники снова пишут от имени Госуслуг и просят код из СМС. Никому не сообщайте код и сообщите в полицию.",
  },
  {
    label: "Обычное сообщение",
    text: "Привет! Как прошла защита диплома? Скинь, пожалуйста, конспект по матану.",
  },
];

function verdictClass(verdict: string): string {
  if (verdict === "allow") return "verdict-badge verdict-allow";
  if (verdict === "block" || verdict === "global_ban") return "verdict-badge verdict-block";
  return "verdict-badge verdict-review";
}

function verdictLabel(verdict: string): string {
  const map: Record<string, string> = {
    allow: "allow · пропустить",
    review: "review · на проверку",
    quarantine: "quarantine · карантин",
    block: "block · заблокировать",
    global_ban: "global_ban",
  };
  return map[verdict] ?? verdict;
}

export function Playground() {
  const [brand, setBrand] = useState("ChatShield");
  const [text, setText] = useState(SAMPLES[0].text);
  const [useLlm, setUseLlm] = useState(true);
  const [reviewThreshold, setReviewThreshold] = useState(40);
  const [blockThreshold, setBlockThreshold] = useState(70);
  const [result, setResult] = useState<CheckResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [totalChecks, setTotalChecks] = useState(0);
  const [totalSaved, setTotalSaved] = useState(0);

  useEffect(() => {
    fetchPublicConfig().then((cfg) => setBrand(cfg.brand_name));
  }, []);

  async function runCheck() {
    setLoading(true);
    setError("");
    try {
      const response = await checkText({
        text,
        urls: [],
        platform: "telegram",
        rules_text: "",
        stop_words: [],
        review_threshold: reviewThreshold,
        block_threshold: blockThreshold,
        use_llm: useLlm,
      });
      setResult(response);
      setTotalChecks((v) => v + 1);
      setTotalSaved((v) => v + (response.tokens_saved ?? 0));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось выполнить проверку");
    } finally {
      setLoading(false);
    }
  }

  const findings = (result?.findings ?? []) as unknown as Finding[];
  const trace = (result?.trace ?? {}) as Record<string, unknown>;

  return (
    <>
      <header className="container topbar">
        <Link to="/" className="brand">
          <span className="brand-mark" />
          {brand}
        </Link>
        <nav className="nav">
          <Link to="/">Главная</Link>
          <Link to="/panel" className="btn btn-ghost btn-small">
            Панель
          </Link>
        </nav>
      </header>

      <main className="container playground">
        <div className="section-head" style={{ marginBottom: 18 }}>
          <div>
            <span className="eyebrow">Playground · реальный движок</span>
            <h2 style={{ marginTop: 12 }}>Проверьте сообщение</h2>
          </div>
          <p>
            Тот же конвейер L0–L2, что работает в ботах и API. Видно, какие слои сработали, какие
            правила, сколько токенов LLM сэкономлено.
          </p>
        </div>

        <div className="playground-grid">
          <section className="glass-card">
            <label className="field-label" htmlFor="pg-text">
              Текст сообщения
            </label>
            <textarea
              id="pg-text"
              value={text}
              onChange={(event) => setText(event.target.value)}
              rows={6}
              maxLength={8000}
              placeholder="Вставьте текст сообщения или подозрительную ссылку..."
            />
            <div className="sample-row">
              {SAMPLES.map((sample) => (
                <button
                  key={sample.label}
                  type="button"
                  className="sample-chip"
                  onClick={() => {
                    setText(sample.text);
                    setResult(null);
                  }}
                >
                  {sample.label}
                </button>
              ))}
            </div>

            <div className="form-grid">
              <div>
                <label className="field-label" htmlFor="pg-review">
                  Порог review: {reviewThreshold}
                </label>
                <input
                  id="pg-review"
                  type="range"
                  min={10}
                  max={90}
                  value={reviewThreshold}
                  onChange={(event) => setReviewThreshold(Number(event.target.value))}
                />
              </div>
              <div>
                <label className="field-label" htmlFor="pg-block">
                  Порог block: {blockThreshold}
                </label>
                <input
                  id="pg-block"
                  type="range"
                  min={30}
                  max={100}
                  value={blockThreshold}
                  onChange={(event) => setBlockThreshold(Number(event.target.value))}
                />
              </div>
            </div>

            <div className="checkbox-row" style={{ margin: "12px 0" }}>
              <label>
                <input
                  type="checkbox"
                  checked={useLlm}
                  onChange={(event) => setUseLlm(event.target.checked)}
                />
                Разрешить L2 LLM-судью в пограничной зоне
              </label>
            </div>

            <button
              type="button"
              className="btn btn-primary"
              onClick={runCheck}
              disabled={loading || !text.trim()}
            >
              {loading ? "Проверяем..." : "Проверить"}
            </button>
            {error && <div className="error-text">{error}</div>}

            <div className="trace-list" style={{ marginTop: 18 }}>
              <span className="trace-pill">проверок: {totalChecks}</span>
              <span className="trace-pill">сэкономлено токенов: {totalSaved}</span>
              <span className="trace-pill">текст не покидает контур без маскирования ПДн</span>
            </div>
          </section>

          <section className="glass-card">
            {!result && (
              <div className="muted">
                <h3 style={{ marginTop: 0 }}>Результат появится здесь</h3>
                <p>
                  Попробуйте примеры слева: фишинговую ссылку-двойник, вербовку, дропов, рейд-спам,
                  токсичность и безопасное предупреждение о мошенниках.
                </p>
              </div>
            )}
            {result && (
              <>
                <div className="incident-top">
                  <span className={verdictClass(result.verdict)}>
                    {verdictLabel(result.verdict)}
                  </span>
                  <div style={{ textAlign: "right" }}>
                    <div className="score-ring">{result.score}</div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      risk score
                    </div>
                  </div>
                </div>
                <div style={{ marginTop: 10 }}>
                  <strong>{categoryLabel(result.category)}</strong>
                  {(result.categories ?? []).length > 1 && (
                    <span className="muted">
                      {" "}
                      · {(result.categories ?? []).map(categoryLabel).join(", ")}
                    </span>
                  )}
                </div>
                <p style={{ marginTop: 6 }}>{result.explanation || "Нарушений не найдено."}</p>
                <div className="trace-list">
                  {(result.layers ?? []).map((layer) => (
                    <span className="trace-pill" key={layer}>
                      слой {layer}
                    </span>
                  ))}
                  <span className="trace-pill">
                    LLM: {result.llm_used ? "вызван" : "не вызывался"}
                  </span>
                  <span className="trace-pill">токенов сэкономлено: {result.tokens_saved}</span>
                  <span className="trace-pill">{result.latency_ms} мс</span>
                </div>

                <h4 style={{ margin: "16px 0 4px" }}>Сработавшие правила</h4>
                {findings.length === 0 && (
                  <div className="muted">Ни одно правило не сработало.</div>
                )}
                {findings.map((finding, index) => (
                  <div className="finding-card" key={`${finding.rule_id}-${index}`}>
                    <strong>{finding.title}</strong>
                    <div className="finding-meta">
                      {finding.rule_id} · {categoryLabel(finding.category)} · score {finding.score}{" "}
                      · {finding.severity} · {finding.detector}
                    </div>
                    {finding.explain && (
                      <div style={{ fontSize: 13, marginTop: 4 }}>{finding.explain}</div>
                    )}
                  </div>
                ))}

                <details style={{ marginTop: 14 }}>
                  <summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>
                    Трассировка слоёв (JSON)
                  </summary>
                  <pre className="json">{JSON.stringify(trace, null, 2)}</pre>
                </details>
              </>
            )}
          </section>
        </div>
      </main>

      <footer className="container footer">
        <Link to="/">← На главную</Link>
        <span>Playground использует /api/v1/check с ограничением частоты запросов</span>
      </footer>
    </>
  );
}
