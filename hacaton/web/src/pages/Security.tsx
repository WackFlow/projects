import { useEffect } from "react";
import { Link } from "react-router-dom";
import { useBrandLinks } from "../useBrand";

const METRICS: { category: string; recall: string; precision: string; f1: string }[] = [
  { category: "PHISHING", recall: "0.9833", precision: "0.7284", f1: "0.837" },
  { category: "RECRUITMENT", recall: "0.8667", precision: "0.5361", f1: "0.662" },
  { category: "SCAM", recall: "0.7667", precision: "0.4742", f1: "0.586" },
  { category: "SPAM", recall: "0.9500", precision: "0.6333", f1: "0.760" },
  { category: "TOXICITY", recall: "0.8000", precision: "0.8421", f1: "0.821" },
];

const LICENSES: [string, string][] = [
  ["PhishDestroy", "MIT"],
  ["Phishing.Database", "MIT"],
  ["PeterDaveHello shorteners", "CC-BY-SA-4.0"],
  ["safetext", "MIT"],
  ["LEv145/mat-words", "Unlicense"],
  ["kudep insult classifier", "Apache-2.0"],
  ["OOPSpam", "MIT"],
  ["LDNOOBW", "CC-BY-4.0"],
  ["google-profanity-words", "MIT"],
];

export function Security() {
  const links = useBrandLinks();

  useEffect(() => {
    document.title = `Безопасность и приватность — ${links.brandName}`;
  }, [links.brandName]);

  return (
    <main>
      <section className="container page-head">
        <span className="eyebrow">Безопасность · приватность · ИБ</span>
        <h1>Как устроена защита данных</h1>
        <p>
          Контур обрабатывает сообщения по принципу минимума данных: чистые тексты не сохраняются,
          персональные данные маскируются до LLM, внешние ссылки не открываются, а при сбое модели
          решение уходит на ручную проверку.
        </p>
      </section>

      <section className="container section-tight">
        <div className="security-grid">
          <article className="security-card">
            <span className="security-index">01</span>
            <h2>Нет архива переписки</h2>
            <p>
              Чистые сообщения не записываются в базу — увеличиваются только агрегированные
              счётчики. Краткий контекст хранится в кеше с TTL, инциденты — с ограниченным
              retention.
            </p>
          </article>
          <article className="security-card">
            <span className="security-index">02</span>
            <h2>Маскирование ПДн до LLM</h2>
            <p>
              Телефоны, банковские карты, почта и другие чувствительные фрагменты заменяются масками
              до отправки во внешнюю модель. В запрос к модели уходит минимум необходимого
              контекста.
            </p>
          </article>
          <article className="security-card">
            <span className="security-index">03</span>
            <h2>Защита от SSRF</h2>
            <p>
              Ссылки разбираются по метаданным и не открываются из внутренней сети. Адреса private и
              localhost блокируются, переходы по подозрительным ссылкам не выполняются.
            </p>
          </article>
          <article className="security-card">
            <span className="security-index">04</span>
            <h2>Fail-safe при недоступности LLM</h2>
            <p>
              Таймаут, превышение лимита или битый JSON переводят сообщение в ручную проверку.
              Автоматический бан при ошибке модели не выполняется.
            </p>
          </article>
        </div>
      </section>

      <section className="container section-tight">
        <div className="section-head">
          <div>
            <span className="eyebrow">Честные метрики</span>
            <h2>Слепой holdout на 400 сообщениях (L1, без LLM)</h2>
          </div>
          <p>
            Качество оценено на отложенной выборке без участия LLM-судьи. Кросс-категорийное
            смешение и спорные случаи — зона ответственности L2.
          </p>
        </div>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Категория</th>
                <th>Recall</th>
                <th>Precision</th>
                <th>F1</th>
              </tr>
            </thead>
            <tbody>
              {METRICS.map((row) => (
                <tr key={row.category}>
                  <td>{row.category}</td>
                  <td className="mono">{row.recall}</td>
                  <td className="mono">{row.precision}</td>
                  <td className="mono">{row.f1}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="cards mt-16">
          <div className="metric-card">
            <div className="metric-value">0 / 100</div>
            <div className="metric-label">ложных срабатываний на safe-сообщениях</div>
          </div>
          <div className="metric-card">
            <div className="metric-value">1.000</div>
            <div className="metric-label">precision · бинарно threat vs safe</div>
          </div>
          <div className="metric-card">
            <div className="metric-value">0.903</div>
            <div className="metric-label">recall · бинарно threat vs safe</div>
          </div>
          <div className="metric-card accent">
            <div className="metric-value">0.949</div>
            <div className="metric-label">F1 · бинарно threat vs safe</div>
          </div>
        </div>
        <p className="muted mt-12" style={{ fontSize: 13 }}>
          Примечание: кросс-категорийность (например, спам с признаками мошенничества) — зона L2,
          которая подключается только в пограничной зоне.
        </p>
      </section>

      <section className="container section-tight" style={{ paddingBottom: 48 }}>
        <div className="section-head">
          <div>
            <span className="eyebrow">Открытые данные</span>
            <h2>Лицензии баз и классификаторов</h2>
          </div>
          <p>
            Контур использует открытые базы доменов, сокращателей и словарей. Полный API описан в{" "}
            <Link to="/api">документации</Link>.
          </p>
        </div>
        <div className="table-wrap">
          <table className="simple">
            <thead>
              <tr>
                <th>Источник</th>
                <th>Лицензия</th>
              </tr>
            </thead>
            <tbody>
              {LICENSES.map(([name, license]) => (
                <tr key={name}>
                  <td>{name}</td>
                  <td className="mono">{license}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </main>
  );
}
