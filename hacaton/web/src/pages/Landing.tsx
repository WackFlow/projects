import { useEffect } from "react";
import { Link, useOutletContext } from "react-router-dom";
import { BrandMark } from "../components/BrandMark";
import type { PublicLayoutContext } from "../layouts/PublicLayout";
import { useBrandLinks } from "../useBrand";

const PIPELINE = [
  {
    code: "L0",
    title: "Тихий pre-flight",
    desc: "Нормализация, дедупликация, белые списки и анти-рейд. Простые случаи закрываются сразу, без обращения к модели.",
  },
  {
    code: "L1",
    title: "Правила, морфология и ссылки",
    desc: "Обфускация, defang, гомоглифы, правила на леммах, домены-двойники, punycode и сокращатели. Ссылки проверяются по метаданным, без перехода из внутренней сети.",
  },
  {
    code: "L2",
    title: "LLM-судья в пограничной зоне",
    desc: "Подключается только там, где правил недостаточно, или для текстовых правил чата. Персональные данные маскируются, ответ строгий JSON, при сбое — ручная проверка.",
  },
  {
    code: "DECIDE",
    title: "Вердикт и бережное действие",
    desc: "Пороги чата и режим off / review / auto. В Playground решение не исполняет санкции, а в рабочем контуре передаёт действие адаптеру и фиксирует журнал исполнения.",
  },
];

const CATEGORIES = [
  {
    title: "Фишинг и опасные ссылки",
    desc: "Двойники Госуслуг и банков, defang, punycode, кража кода из СМС, «проголосуй за меня».",
  },
  {
    title: "Вербовка",
    desc: "Тайники, кураторы, закладки, «лёгкая подработка» и требования секретности.",
  },
  {
    title: "Мошенничество и дропы",
    desc: "Карты за вознаграждение, обнал, iCloud-лок, фейковые вакансии и инвестиционные схемы.",
  },
  {
    title: "Спам и рейды",
    desc: "Всплеск вступлений, одинаковые сообщения, накрутка, казино и реклама без меры.",
  },
  {
    title: "Токсичность и доксинг",
    desc: "Оскорбления, угрозы, травля, публикация личных данных и координация давления.",
  },
];

const PLATFORMS = [
  {
    name: "Telegram",
    status: "активно",
    desc: "Бот-модератор в чатах с правами удалять сообщения и ограничивать участников.",
  },
  {
    name: "REST API",
    status: "активно",
    desc: "POST /api/v1/ingest для событий и POST /api/v1/check для проверки текста без санкций.",
  },
  {
    name: "VK",
    status: "контракт готов",
    desc: "Готовый контракт событий и действий для подключения через адаптер.",
  },
  {
    name: "Корпоративные мессенджеры",
    status: "контракт готов",
    desc: "Тот же Event JSON и набор действий для внутренних платформ и чатов.",
  },
];

export function Landing() {
  const links = useBrandLinks();
  const { openDemo, demoLoading } = useOutletContext<PublicLayoutContext>();

  useEffect(() => {
    document.title = `${links.brandName} — модерация чатов и защита от мошенничества`;
  }, [links.brandName]);

  return (
    <main>
      <section className="hero">
        <div className="cloud cloud-1" />
        <div className="cloud cloud-2" />
        <div className="cloud cloud-3" />
        <div className="container hero-grid">
          <div>
            <span className="eyebrow">Модерация чатов · L0–L2 · прозрачно</span>
            <h1>
              Спокойный контур для <em>живых</em> сообществ
            </h1>
            <p className="hero-lead">
              {links.brandName} отделяет шум от реальных угроз: фишинг, вербовку, мошенничество,
              рейды и токсичность. Правила работают быстро, LLM-судья включается только там, где
              действительно нужен, а каждое решение объяснимо.
            </p>
            <div className="hero-actions">
              <Link to="/playground" className="btn btn-accent">
                Открыть Playground
              </Link>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void openDemo()}
                disabled={demoLoading}
              >
                {demoLoading && <span className="spinner" />}
                {demoLoading ? "Открываем демо..." : "Попробовать демо"}
              </button>
              <Link to="/login" className="hero-text-link">
                Войти в консоль
              </Link>
            </div>
            <p className="hero-note">
              Демо-режим изолирован: не подключает реальные чаты и не расходует платные вызовы без
              ограничений.
            </p>
          </div>

          <div className="hero-card">
            <div className="hero-card-head">
              <span className="hero-card-title">Карта контура · Телеметрия проверки</span>
              <BrandMark size="lg" decorative />
            </div>
            <div className="telemetry-grid">
              <div className="telemetry-cell">
                <span className="telemetry-value">579 060</span>
                <span className="telemetry-label">доменов в базе</span>
              </div>
              <div className="telemetry-cell">
                <span className="telemetry-value">0 / 100</span>
                <span className="telemetry-label">ложных срабатываний</span>
              </div>
              <div className="telemetry-cell">
                <span className="telemetry-value">F1 0.949</span>
                <span className="telemetry-label">threat vs safe на holdout</span>
              </div>
            </div>
            <div className="telemetry-cascade">
              <div className="telemetry-cascade-row">
                <span className="cascade-node">L0</span>
                <span className="cascade-arrow">→</span>
                <span className="cascade-node">L1</span>
                <span className="cascade-arrow">→</span>
                <span className="cascade-node">L2</span>
              </div>
              <p>
                Каскад фильтрует сообщения на L0 и L1 до обращения к LLM: модель вызывается только в
                пограничной зоне.
              </p>
            </div>
            <div className="telemetry-foot">
              <Link to="/security" className="hero-text-link">
                Метрики и приватность →
              </Link>
            </div>
          </div>
        </div>
      </section>

      <section className="section" id="how">
        <div className="container">
          <div className="section-head">
            <div>
              <span className="eyebrow">Как это устроено</span>
              <h2>Четыре такта вместо чёрного ящика</h2>
            </div>
            <p>
              Playground показывает каждый такт: что сработало, что было пропущено и почему. Точно
              так же устроено принятие решений в рабочем контуре.
            </p>
          </div>
          <div className="editorial-list">
            {PIPELINE.map((item, index) => (
              <div className="editorial-item" key={item.code}>
                <span className="editorial-index">{String(index + 1).padStart(2, "0")}</span>
                <div>
                  <h3>
                    {item.code} · {item.title}
                  </h3>
                  <p>{item.desc}</p>
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="section" id="categories">
        <div className="container">
          <div className="section-head">
            <div>
              <span className="eyebrow">Фокус контура</span>
              <h2>Пять категорий угроз</h2>
            </div>
            <p>
              Дополнительно владелец может описать правила чата обычным текстом — они применяются
              вместе с основными категориями.
            </p>
          </div>
          <div className="category-grid">
            {CATEGORIES.map((category) => (
              <div className="category-card" key={category.title}>
                <strong>{category.title}</strong>
                <span>{category.desc}</span>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="section" id="platforms">
        <div className="container">
          <div className="section-head">
            <div>
              <span className="eyebrow">Интеграции</span>
              <h2>Один контур — любые площадки</h2>
            </div>
            <p>
              Ядро модерации не зависит от мессенджера: события приходят по единому контракту, а
              решения возвращаются набором действий.
            </p>
          </div>
          <div className="platform-grid">
            {PLATFORMS.map((platform) => (
              <div className="platform-card" key={platform.name}>
                <div className="incident-top">
                  <strong>{platform.name}</strong>
                  <span className="badge badge-sage">{platform.status}</span>
                </div>
                <p>{platform.desc}</p>
              </div>
            ))}
          </div>
          <div className="inline-actions">
            <Link to="/api" className="btn btn-ghost btn-small">
              Документация API
            </Link>
            <Link to="/playground" className="btn btn-primary btn-small">
              Проверить текст в Playground
            </Link>
          </div>
        </div>
      </section>

      <section className="section" id="privacy">
        <div className="container">
          <div className="section-head">
            <div>
              <span className="eyebrow">Приватность по умолчанию</span>
              <h2>Меньше данных — меньше риска</h2>
            </div>
            <p>
              Подробная архитектура приватности, fail-safe и метрики — в разделе{" "}
              <Link to="/security">Безопасность</Link>.
            </p>
          </div>
          <div className="privacy-list privacy-list-wide">
            <div className="privacy-item">
              <span className="mark">01</span>
              <div>
                <strong>Чистые тексты не попадают в базу</strong>
                <p>
                  Сообщения без нарушений увеличивают только агрегированные счётчики. Архив
                  переписки не создаётся.
                </p>
              </div>
            </div>
            <div className="privacy-item">
              <span className="mark">02</span>
              <div>
                <strong>Персональные данные маскируются</strong>
                <p>
                  Перед внешней LLM телефоны, карты, почта и другие чувствительные фрагменты
                  заменяются масками; в запрос к модели уходит минимум контекста.
                </p>
              </div>
            </div>
            <div className="privacy-item">
              <span className="mark">03</span>
              <div>
                <strong>Ссылки не открываются из внутренней сети</strong>
                <p>
                  Контур разбирает домены, punycode, сокращатели и списки по метаданным, не переходя
                  по опасным адресам.
                </p>
              </div>
            </div>
            <div className="privacy-item">
              <span className="mark">04</span>
              <div>
                <strong>Демо изолировано</strong>
                <p>
                  Демо-организация не подключает реальные чаты, не хранит ключи провайдера и не
                  расходует платные вызовы без ограничений.
                </p>
              </div>
            </div>
          </div>
        </div>
      </section>

      <section className="section">
        <div className="container">
          <div className="cta-band">
            <span className="eyebrow">Подключение</span>
            <h2>Начните с Playground или изолированного демо</h2>
            <p>
              Проверьте любой текст на реальном движке без санкций. Затем откройте демо-консоль или
              подключите интеграцию через API.
            </p>
            <div className="hero-actions">
              <Link to="/playground" className="btn btn-primary">
                Попробовать в Playground
              </Link>
              <button
                type="button"
                className="btn btn-accent"
                onClick={() => void openDemo()}
                disabled={demoLoading}
              >
                {demoLoading && <span className="spinner" />}
                {demoLoading ? "Открываем..." : "Открыть демо"}
              </button>
              <Link to="/api" className="btn btn-ghost">
                API для разработчиков
              </Link>
              <Link to="/security" className="btn btn-quiet">
                Безопасность
              </Link>
            </div>
          </div>
        </div>
      </section>
    </main>
  );
}
