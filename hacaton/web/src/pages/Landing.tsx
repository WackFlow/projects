import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { fetchPublicConfig, type PublicConfig } from "../api";

const PIPELINE = [
  {
    code: "L0",
    title: "Pre-flight",
    desc: "Белый список, иммунитет, dedup, rate/flood, чёрные списки и детектор рейда. Большинство сообщений закрывается без вызовов LLM.",
  },
  {
    code: "L1",
    title: "Правила и морфология",
    desc: "Нормализация обфускации, правила YAML на леммах pymorphy3, анализ ссылок: двойники брендов, сокращатели, punycode, инвайты, RDAP.",
  },
  {
    code: "L2",
    title: "LLM-судья",
    desc: "Только пограничная зона или текстовые правила чата. Строгий JSON, маскирование ПДн, кеш и откат на L1 при недоступности.",
  },
  {
    code: "DECIDE",
    title: "Решение и действия",
    desc: "Пороги чата, режимы off/review/auto, матрица варн → мут → бан, инцидент с трассировкой, вебхук с HMAC-SHA256.",
  },
];

const CATEGORIES = [
  {
    title: "Фишинг и опасные ссылки",
    desc: "Двойники Госуслуг и банков, сокращатели, punycode, кража Telegram-аккаунта, «проголосуй за меня».",
  },
  {
    title: "Вербовка",
    desc: "Диверсии, поджоги, закладки, оружие, силовые акции и призывы писать в личку за «лёгкие деньги».",
  },
  {
    title: "Дропы и мошенничество",
    desc: "Карты за деньги, обнал, iCloud-лок, инвестиционные схемы, фейковые вакансии и займы.",
  },
  {
    title: "Рейды, спам, накрутка",
    desc: "Всплеск вступлений, одинаковые сообщения с разных аккаунтов, казино, накрутка подписчиков.",
  },
  {
    title: "Правила чата",
    desc: "Владелец пишет правила обычным текстом — LLM-судья и стоп-слова применяют их к сообщениям.",
  },
  {
    title: "Токсичность и доксинг",
    desc: "Оскорбления, угрозы, травля, доксинг и публикация личных данных.",
  },
];

const COMMANDS = [
  {
    title: "Наказания",
    items:
      "warn, unwarn, mute, dmute, mute_media/inline/invite/polls, ban, pban, unban, kick, warnlist, banlist",
  },
  {
    title: "Анти-рейд и чистка",
    items:
      "kickall, kickalloff, kickallnew, ro, rooff, unmuteall, unbanall, purge, purge_user, автокик",
  },
  {
    title: "Списки и права",
    items: "addwl, delwl, un, botaddadmin, botdeladmin, reload_admins, filter_stop_word",
  },
  {
    title: "Чат и журнал",
    items:
      "rules, welcome, pin, unpin, msg, on/off, report, setlog, testlog, status, stats, topmsg",
  },
  {
    title: "Сетка чатов",
    items: "gban, gunban, gmute, gunmute, gkick, gmsg, gpin",
  },
  {
    title: "Служебные",
    items: "ping, id, chat, help, check, mode, threshold",
  },
];

export function Landing() {
  const [config, setConfig] = useState<PublicConfig | null>(null);

  useEffect(() => {
    fetchPublicConfig().then(setConfig);
  }, []);

  useEffect(() => {
    if (config?.brand_name) {
      document.title = `${config.brand_name} — защита чатов`;
    }
  }, [config]);

  const brand = config?.brand_name ?? "ChatShield";
  const moderator = config?.moderator_bot_username;
  const configBot = config?.config_bot_username;
  const support = config?.support_bot_username;

  return (
    <>
      <header className="container topbar">
        <Link to="/" className="brand">
          <span className="brand-mark" />
          {brand}
        </Link>
        <nav className="nav">
          <a href="#how">Как работает</a>
          <a href="#commands">Команды</a>
          <a href="#api">API</a>
          <Link to="/playground">Playground</Link>
          <Link to="/panel" className="btn btn-ghost btn-small">
            Панель
          </Link>
        </nav>
      </header>

      <main>
        <section className="hero">
          <div className="cloud cloud-1" />
          <div className="cloud cloud-2" />
          <div className="cloud cloud-3" />
          <div className="container">
            <span className="eyebrow">ИИ-модерация чатов · Калининград 2026</span>
            <h1>
              Спокойствие чата. <em>Под защитой.</em>
            </h1>
            <p className="hero-lead">
              {brand} подключает ваш чат в Telegram, VK или Max за пару минут и берёт на себя
              фишинг, вербовку, дропов, рейды, спам, токсичность и ваши собственные правила —
              обычным текстом.
            </p>
            <div className="hero-actions">
              <Link to="/playground" className="btn btn-primary">
                Проверить сообщение
              </Link>
              {configBot ? (
                <a
                  href={`https://t.me/${configBot}`}
                  className="btn btn-accent"
                  target="_blank"
                  rel="noreferrer"
                >
                  Подключить чат в Telegram
                </a>
              ) : (
                <Link to="/panel" className="btn btn-accent">
                  Открыть панель
                </Link>
              )}
              <a href="#api" className="btn btn-ghost">
                REST API для своих ботов
              </a>
            </div>

            <div className="hero-stage">
              <div className="glass-card">
                <div className="trace-list">
                  <span className="trace-pill">новые и отредактированные сообщения</span>
                  <span className="trace-pill">кеш 48 ч</span>
                  <span className="trace-pill">ПДн маскируются</span>
                </div>
                <div className="pipeline-steps">
                  {PIPELINE.map((step) => (
                    <div className="pipeline-step" key={step.code}>
                      <div className="step-code">{step.code}</div>
                      <div>
                        <div className="step-title">{step.title}</div>
                        <div className="step-desc">{step.desc}</div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
              <div className="glass-card">
                <div className="muted" style={{ fontSize: 13 }}>
                  Пример вердикта L1
                </div>
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    margin: "16px 0",
                  }}
                >
                  <span className="verdict-badge verdict-block">block</span>
                  <span className="score-ring">92</span>
                </div>
                <div style={{ fontWeight: 600 }}>Домен-двойник бренда «gosuslugi»</div>
                <p className="muted" style={{ fontSize: 13 }}>
                  «Ваш аккаунт Госуслуг заблокирован, подтвердите данные на gosuslugi-pay.ru» —
                  ссылка на неофициальный домен, фишинг.
                </p>
                <div className="trace-list">
                  <span className="trace-pill">L1 · правила</span>
                  <span className="trace-pill">L1 · ссылки</span>
                  <span className="trace-pill">LLM не вызывался</span>
                </div>
                <p className="muted" style={{ fontSize: 13, marginBottom: 0 }}>
                  Слои L0 и L1 закрывают большинство сообщений и экономят токены LLM.
                </p>
              </div>
            </div>

            <div className="stat-strip">
              <div className="stat-mini">
                <strong>3</strong>
                <span>layers: L0, L1, L2</span>
              </div>
              <div className="stat-mini">
                <strong>6</strong>
                <span>категорий нарушений</span>
              </div>
              <div className="stat-mini">
                <strong>60+</strong>
                <span>команд модерации</span>
              </div>
              <div className="stat-mini">
                <strong>48 ч</strong>
                <span>TTL кеша сообщений</span>
              </div>
            </div>
          </div>
        </section>

        <section className="section" id="features">
          <div className="container">
            <div className="section-head">
              <h2>Один продукт — три задачи кейса</h2>
              <p>
                ИИ-модератор, детектор угроз с анализатором ссылок и портал с фильтрами в одном
                ядре.
              </p>
            </div>
            <div className="grid-3">
              <article className="feature-card">
                <span className="chip">Анти-вербовщик</span>
                <h3>ИИ-модератор</h3>
                <p>
                  Читает сообщения и правки, понимает перефразировки через морфологию и LLM-судью,
                  удаляет нарушения в auto-режиме или отправляет на ревью с кнопками.
                </p>
              </article>
              <article className="feature-card">
                <span className="chip">Ссылки и угрозы</span>
                <h3>Детектор угроз</h3>
                <p>
                  Чёрные и белые списки, двойники брендов по расстоянию, сокращатели с раскрытием
                  редиректов, punycode, омоглифы, инвайты и возраст домена по RDAP.
                </p>
              </article>
              <article className="feature-card">
                <span className="chip">Портал</span>
                <h3>Панель и API</h3>
                <p>
                  Инциденты с трассировкой, статистика и экономия токенов, API-ключи, вебхуки с
                  HMAC, настройка LLM, аудит, апелляции и суперадминка платформы.
                </p>
              </article>
            </div>
          </div>
        </section>

        <section className="section" id="how">
          <div className="container">
            <div className="section-head">
              <h2>Что ловим</h2>
              <p>
                Проверяются новые сообщения и отредактированные. Каждое решение сохраняется с
                трассировкой слоёв.
              </p>
            </div>
            <div className="category-grid">
              {CATEGORIES.map((cat) => (
                <div className="category-card" key={cat.title}>
                  <strong>{cat.title}</strong>
                  <span>{cat.desc}</span>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="section" id="commands">
          <div className="container">
            <div className="section-head">
              <h2>Команды Модератора</h2>
              <p>
                Префиксы <code>/</code>, <code>!</code>, <code>.</code> и русские синонимы: «мут»,
                «бан», «пред». Время — «1h», «2 дня»; цель — ответом, @username или id; «тихо» — без
                сообщения в чат.
              </p>
            </div>
            <div className="grid-3">
              {COMMANDS.map((group) => (
                <div className="category-card" key={group.title}>
                  <strong>{group.title}</strong>
                  <span>{group.items}</span>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="section" id="bots">
          <div className="container">
            <div className="section-head">
              <h2>Подключение в Telegram</h2>
              <p>
                Три бота платформы: Модератор сидит в чатах, Конфигуратор регистрирует организацию и
                подключает чаты, Поддержка принимает вопросы и апелляции на бан.
              </p>
            </div>
            <div className="glass-card">
              <div className="bot-links">
                {configBot ? (
                  <a
                    className="btn btn-accent"
                    href={`https://t.me/${configBot}`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Конфигуратор
                  </a>
                ) : (
                  <span className="muted">Конфигуратор: укажите TELEGRAM_CONFIG_BOT_USERNAME</span>
                )}
                {moderator ? (
                  <a
                    className="btn btn-primary"
                    href={`https://t.me/${moderator}`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Модератор
                  </a>
                ) : (
                  <span className="muted">Модератор: укажите TELEGRAM_MODERATOR_BOT_USERNAME</span>
                )}
                {support ? (
                  <a
                    className="btn btn-ghost"
                    href={`https://t.me/${support}`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Поддержка
                  </a>
                ) : (
                  <span className="muted">Поддержка: укажите TELEGRAM_SUPPORT_BOT_USERNAME</span>
                )}
              </div>
              <p className="muted" style={{ fontSize: 14, marginBottom: 0 }}>
                Для Модератора отключите Privacy Mode в @BotFather (/setprivacy → Disable) и выдайте
                права администратора: удаление сообщений и ограничение участников. Чат подключается
                deep-link
                <code> startgroup</code> или командой <code>/link &lt;код&gt;</code>. VK и Max
                подключаются токеном сообщества/бота в панели — доступные на площадке действия
                показаны честно.
              </p>
            </div>
          </div>
        </section>

        <section className="section" id="api">
          <div className="container">
            <div className="section-head">
              <h2>REST API</h2>
              <p>
                Публичный API, чтобы подключить что угодно: сайт, форму, собственного бота или
                ингест.
              </p>
            </div>
            <div className="split-2" style={{ display: "grid", gap: 16 }}>
              <div className="glass-card">
                <strong>Проверка текста</strong>
                <pre className="json">{`curl -X POST /api/v1/check \\
  -H "Content-Type: application/json" \\
  -d '{"text": "Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru"}'`}</pre>
                <p className="muted" style={{ fontSize: 13 }}>
                  Ответ: verdict, action, score, category, findings, trace слоёв, llm_used,
                  tokens_saved, latency_ms.
                </p>
              </div>
              <div className="glass-card">
                <strong>Ингест событий</strong>
                <pre className="json">{`curl -X POST /api/v1/ingest \\
  -H "X-API-Key: cs_..." \\
  -H "Content-Type: application/json" \\
  -d '{"type":"message","platform":"telegram",
       "chat":{"external_id":"-1001"},
       "user":{"id":"42"},
       "message":{"id":"100","text":"..."}}'`}</pre>
                <p className="muted" style={{ fontSize: 13 }}>
                  Подпись вебхуков: <code>X-Signature: sha256=HMAC_SHA256(secret, body)</code>.
                  API-ключи и вебхуки создаются в панели.
                </p>
              </div>
            </div>
          </div>
        </section>
      </main>

      <footer className="container footer">
        <span>
          {brand} · ИИ-модерация и защита чатов · {new Date().getFullYear()}
        </span>
        <span>Текст всех сообщений не хранится · только инциденты, агрегаты и кеш 48 ч</span>
      </footer>
    </>
  );
}
