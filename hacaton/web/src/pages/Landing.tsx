import { useEffect } from "react";
import { Link } from "react-router-dom";
import { BrandMark } from "../components/BrandMark";
import { Shell } from "../components/Shell";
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
    desc: "Обфускация, defang, гомоглифы, правила YAML на леммах, домены-двойники, punycode и сокращатели. Ссылки проверяются по метаданным, без перехода из внутренней сети.",
  },
  {
    code: "L2",
    title: "LLM-судья в пограничной зоне",
    desc: "Подключается только там, где правил недостаточно, или для текстовых правил чата. Персональные данные маскируются, ответ строгий JSON, при сбое — ручная проверка.",
  },
  {
    code: "DECIDE",
    title: "Вердикт и бережное действие",
    desc: "Пороги чата и режим off / review / auto. В Playground решение не исполняет санкции, а в ботах — передаёт действие Модератору и фиксирует журнал исполнения.",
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

const COMMANDS = [
  ["/link", "привязать чат по одноразовому коду"],
  ["/check", "проверить текст без санкций"],
  ["/mode", "переключить режим off / review / auto"],
  ["/threshold", "задать пороги review и block"],
  ["/warn", "предупредить участника"],
  ["/mute", "ограничить отправку сообщений"],
  ["/ban", "заблокировать участника"],
  ["/kick", "исключить участника из чата"],
  ["/stats", "посмотреть статистику чата"],
  ["/rules", "показать или изменить правила"],
];

export function Landing() {
  const links = useBrandLinks();

  useEffect(() => {
    document.title = `${links.brandName} — модерация чатов и защита от мошенничества`;
  }, [links.brandName]);

  return (
    <Shell>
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
                <Link to="/panel" className="btn btn-ghost">
                  Войти в панель
                </Link>
                <a
                  href={links.moderatorBot.url}
                  target="_blank"
                  rel="noreferrer"
                  className="btn btn-quiet"
                >
                  Подключить @{links.moderatorBot.username}
                </a>
              </div>
              <p className="hero-note">
                Telegram-вход через @{links.configBot.username}, без встроенного Login Widget.
                Демо-режим изолирован и не трогает реальные чаты.
              </p>
            </div>

            <div className="hero-card">
              <div className="hero-card-head">
                <span className="hero-card-title">Путь одного сообщения</span>
                <BrandMark size="lg" decorative />
              </div>
              <div className="hero-pipeline">
                {PIPELINE.map((item) => (
                  <div className="hero-step" key={item.code}>
                    <span className="hero-step-code">{item.code}</span>
                    <div>
                      <strong>{item.title}</strong>
                      <span>{item.desc}</span>
                    </div>
                  </div>
                ))}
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
                так же решения принимает Модератор в чатах.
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

        <section className="section" id="commands">
          <div className="container split-two">
            <div>
              <span className="eyebrow">Модератор в Telegram</span>
              <h2>Ровно 10 команд — без лишнего шума</h2>
              <p className="muted">
                Модератор работает как тонкий адаптер: права проверяются в самом Telegram, логика и
                журнал живут в контуре. Опасные команды доступны только администраторам чата.
              </p>
              <div className="commands-list">
                {COMMANDS.map(([command, description]) => (
                  <div className="command-row" key={command}>
                    <span className="command-code">{command}</span>
                    <span>{description}</span>
                  </div>
                ))}
              </div>
            </div>
            <div id="privacy">
              <span className="eyebrow">Приватность по умолчанию</span>
              <h2>Меньше данных — меньше риска</h2>
              <div className="privacy-list">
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
                      заменяются масками; в промпт уходит минимум контекста.
                    </p>
                  </div>
                </div>
                <div className="privacy-item">
                  <span className="mark">03</span>
                  <div>
                    <strong>Ссылки не открываются из внутренней сети</strong>
                    <p>
                      Контур разбирает домены, punycode, сокращатели и списки по метаданным, не
                      переходя по опасным адресам.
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
          </div>
        </section>

        <section className="section">
          <div className="container">
            <div className="cta-band">
              <span className="eyebrow">Подключение</span>
              <h2>Начните с Playground, подключите ботов, когда будете готовы</h2>
              <p>
                Проверьте любой текст на реальном движке без санкций. Затем добавьте Модератора в
                чат, а Конфигуратор поможет связать чат с организацией и войти в панель.
              </p>
              <div className="bot-links">
                <a
                  href={links.moderatorBot.url}
                  target="_blank"
                  rel="noreferrer"
                  className="bot-card"
                >
                  <span className="bot-dot" />
                  <span>
                    Модератор
                    <small>@{links.moderatorBot.username}</small>
                  </span>
                </a>
                <a href={links.configBot.url} target="_blank" rel="noreferrer" className="bot-card">
                  <span className="bot-dot sage" />
                  <span>
                    Конфигуратор
                    <small>@{links.configBot.username}</small>
                  </span>
                </a>
                <a
                  href={links.supportBot.url}
                  target="_blank"
                  rel="noreferrer"
                  className="bot-card"
                >
                  <span className="bot-dot sage" />
                  <span>
                    Поддержка
                    <small>@{links.supportBot.username}</small>
                  </span>
                </a>
              </div>
              <div className="hero-actions">
                <Link to="/playground" className="btn btn-primary">
                  Попробовать в Playground
                </Link>
                <Link to="/login" className="btn btn-ghost">
                  Войти или открыть демо
                </Link>
              </div>
            </div>
          </div>
        </section>
      </main>
    </Shell>
  );
}
