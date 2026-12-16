import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { loginDemo, setToken } from "../api";
import { BrandMark } from "../components/BrandMark";
import { useBrandLinks } from "../useBrand";

const examples = [
  {
    label: "Фишинг",
    message: "Ваш аккаунт заблокирован. Срочно пришлите код из СМС, чтобы вернуть доступ.",
    verdict: "На проверку",
    reason: "Отправитель торопит собеседника и просит сообщить одноразовый код.",
    safe: false,
  },
  {
    label: "Спам",
    message: "Подпишись на мой канал! Реклама со скидкой, пишите в личку!",
    verdict: "На проверку",
    reason: "Несколько участников одновременно опубликовали одинаковую рекламу.",
    safe: false,
  },
  {
    label: "Общение",
    message: "Кто идёт на встречу в субботу? Я могу забронировать столик.",
    verdict: "Пропустить",
    reason: "Обычное обсуждение планов. Модератору не нужно вмешиваться.",
    safe: true,
  },
];

const steps = [
  [
    "L0",
    "Проверяем контекст",
    "Сверяем белые списки, замечаем повторы сообщений и резкие всплески активности.",
  ],
  [
    "L1",
    "Применяем правила",
    "Находим замаскированные слова, подозрительные ссылки и признаки мошенничества.",
  ],
  [
    "L2",
    "Разбираем спорные случаи",
    "Если правил недостаточно, подключаем языковую модель. Перед отправкой маскируем персональные данные.",
  ],
  [
    "Итог",
    "Объясняем решение",
    "В зависимости от настроек чата бот только фиксирует событие, передаёт его модератору или действует автоматически.",
  ],
];

export function Landing() {
  const { brandName } = useBrandLinks();
  const navigate = useNavigate();
  const [example, setExample] = useState(examples[0]);
  const [demoLoading, setDemoLoading] = useState(false);
  const [demoError, setDemoError] = useState("");

  useEffect(() => {
    document.title = `${brandName} — модерация чатов и защита от мошенничества`;
  }, [brandName]);

  async function openDemo() {
    setDemoLoading(true);
    setDemoError("");
    try {
      const response = await loginDemo();
      setToken(response.token);
      navigate("/app/overview");
    } catch (error) {
      setDemoError(
        error instanceof Error ? error.message : "Не удалось открыть демо. Попробуйте ещё раз.",
      );
    } finally {
      setDemoLoading(false);
    }
  }

  return (
    <main className="landing">
      <section className="hero">
        <div className="cloud cloud-1" />
        <div className="cloud cloud-2" />
        <div className="container hero-grid">
          <div>
            <span className="eyebrow">Модерация чатов · Telegram и API</span>
            <h1>
              Меньше шума.
              <br />
              <em>Больше общения.</em>
            </h1>
            <p className="hero-lead">
              {brandName} замечает спам, травлю и мошенничество в переписке. Вы задаёте правила чата
              и решаете, когда нужен модератор.
            </p>
            <div className="hero-actions">
              <Link to="/login" className="btn btn-primary">
                Войти <span aria-hidden="true">→</span>
              </Link>
              <button
                type="button"
                className="btn btn-ghost"
                disabled={demoLoading}
                onClick={openDemo}
              >
                {demoLoading && <span className="spinner" />}
                {demoLoading ? "Открываем демо…" : "Попробовать демо"}
              </button>
            </div>
            <p className="hero-note">Демо работает без регистрации и не затрагивает ваши чаты.</p>
            {demoError && (
              <p role="alert" className="error-text">
                {demoError}
              </p>
            )}
          </div>
          <section className="hero-card" aria-label="Примеры проверки">
            <div className="hero-card-head">
              <h2 className="hero-card-title">Пример проверки</h2>
              <BrandMark size="md" decorative />
            </div>
            <div className="example-options">
              {examples.map((item) => (
                <button
                  type="button"
                  key={item.label}
                  aria-pressed={example === item}
                  onClick={() => setExample(item)}
                >
                  {item.label}
                </button>
              ))}
            </div>
            <div aria-live="polite" aria-atomic="true">
              <blockquote>{example.message}</blockquote>
              <span className={`badge ${example.safe ? "badge-sage" : "badge-clay"}`}>
                {example.verdict}
              </span>
              <p>{example.reason}</p>
            </div>
            <Link to="/playground" className="hero-text-link">
              Открыть Playground <span aria-hidden="true">↗</span>
            </Link>
          </section>
        </div>
      </section>
      <section className="container section" id="how">
        <div className="section-head">
          <div>
            <span className="eyebrow">Как это работает</span>
            <h2>От сообщения до решения</h2>
          </div>
          <p>
            Проверьте свой текст в Playground без санкций для участников. В разборе видно, какие
            этапы сработали, а какие не понадобились.
          </p>
        </div>
        <ol className="landing-steps">
          {steps.map(([code, title, description]) => (
            <li key={code}>
              <span className="eyebrow">{code}</span>
              <h3>{title}</h3>
              <p>{description}</p>
            </li>
          ))}
        </ol>
      </section>
      <div className="container landing-guides">
        <section id="platforms">
          <h2>Подключение</h2>
          <p>
            Добавьте бота в Telegram или передавайте события из своего сервиса через REST API. Для
            проверки одного текста подключать чат не нужно.
          </p>
          <Link to="/api">Документация API →</Link>
        </section>
        <section id="privacy">
          <h2>Приватность</h2>
          <p>
            Сообщения без нарушений учитываются в статистике, но их текст не сохраняется в базе.
            Ссылки проверяются без перехода по ним из внутренней сети.
          </p>
          <Link to="/security">Безопасность и метрики →</Link>
        </section>
      </div>
    </main>
  );
}
